"""结果缓存命名空间核心实现。"""
import json
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

from result_cache.events import InvalidationEvent
from result_cache.exceptions import CrossTenantLeakError
from result_cache.models import (
    CacheEntry,
    CacheKey,
    CacheReport,
    CleanupScope,
    QueryRequest,
    QueryResponse,
    normalize_function_versions,
    normalize_search_path,
)

TEMP_SCHEMA_PREFIX = "pg_temp"


def detect_temp_schemas(request):
    # type: (QueryRequest) -> Tuple[str, ...]
    """识别请求涉及的临时 schema。

    优先使用请求显式声明的 ``temp_schemas``，否则从归一化 search_path
    中匹配 ``pg_temp`` 前缀的 schema（如 ``pg_temp_3``）。
    """
    if request.temp_schemas:
        return tuple(sorted({str(item).strip().lower() for item in request.temp_schemas}))
    return tuple(
        schema
        for schema in normalize_search_path(request.search_path)
        if schema.startswith(TEMP_SCHEMA_PREFIX)
    )


class ResultCacheNamespace:
    """带租户/角色/schema/函数/权限命名空间的查询结果缓存。

    缓存完全驻留内存，不连接任何数据库；“执行查询”的结果由调用方
    在 :class:`QueryRequest` 中直接提供。

    :param max_entries: 最大条目数，超过后按 LRU 回收；``None`` 表示不限制。
    :param strict: 严格模式下检测到跨租户泄露会抛出
        :class:`CrossTenantLeakError`，默认仅统计不中断。
    """

    def __init__(self, max_entries=None, strict=False):
        # type: (Optional[int], bool) -> None
        self.max_entries = max_entries
        self.strict = strict
        self._entries = OrderedDict()  # type: OrderedDict[CacheKey, CacheEntry]
        # SQL 指纹 -> 已持有该指纹条目的租户集合，用于跨租户泄露检测
        self._fingerprint_tenants = {}  # type: Dict[str, set]
        self._clock = 0
        self.report = CacheReport()

    # ------------------------------------------------------------------
    # 键构建
    # ------------------------------------------------------------------
    def build_key(self, request):
        # type: (QueryRequest) -> CacheKey
        """根据请求计算完整缓存键。

        临时 schema 是会话私有的：一旦请求涉及临时 schema，键中额外
        绑定 ``session_id``，避免不同会话的同名临时对象互相命中。
        """
        temp_schemas = detect_temp_schemas(request)
        session_id = request.session_id
        if temp_schemas and session_id is None:
            raise ValueError(
                "请求涉及临时 schema %s 时必须提供 session_id" % (temp_schemas,)
            )
        effective_session = session_id if temp_schemas else None
        return CacheKey(
            fingerprint=request.fingerprint,
            tenant_id=request.tenant_id,
            role=request.role.strip().lower(),
            schema_path=normalize_search_path(request.search_path),
            function_versions=normalize_function_versions(request.function_versions),
            permission_version=int(request.permission_version),
            session_id=effective_session,
        )

    # ------------------------------------------------------------------
    # 查询入口
    # ------------------------------------------------------------------
    def execute(self, request):
        # type: (QueryRequest) -> QueryResponse
        """处理一次请求，返回可见结果，并更新统计与 LRU 顺序。"""
        self._clock += 1
        now = self._clock
        self.report.total_requests += 1
        key = self.build_key(request)

        self._record_cross_tenant_risk(request.fingerprint, request.tenant_id)

        entry = self._entries.get(key)
        if entry is not None:
            entry.touch(now)
            self._entries.move_to_end(key)
            self.report.hits += 1
            return QueryResponse(
                request_id=request.request_id,
                cache_key=key,
                hit=True,
                result=entry.result,
                owner_tenant=entry.key.tenant_id,
                owner_role=entry.key.role,
                stored=False,
            )

        self.report.misses += 1
        self._store(request, key, now)
        return QueryResponse(
            request_id=request.request_id,
            cache_key=key,
            hit=False,
            result=request.result,
            owner_tenant=request.tenant_id,
            owner_role=request.role.strip().lower(),
            stored=True,
        )

    def _store(self, request, key, now):
        # type: (QueryRequest, CacheKey, int) -> None
        entry = CacheEntry(
            key=key,
            result=request.result,
            tables=request.normalized_tables(),
            row_security=bool(request.row_security),
            created_at=now,
            last_hit_at=now,
        )
        self._entries[key] = entry
        self.report.stored += 1
        tenants = self._fingerprint_tenants.setdefault(key.fingerprint, set())
        tenants.add(key.tenant_id)
        self._enforce_capacity()

    def _record_cross_tenant_risk(self, fingerprint, tenant_id):
        # type: (str, str) -> None
        tenants = self._fingerprint_tenants.get(fingerprint)
        if tenants and tenant_id not in tenants:
            self.report.cross_tenant_hits += 1
            detail = {
                "fingerprint": fingerprint,
                "tenant_id": tenant_id,
                "other_tenants": sorted(tenants),
            }
            self.report.cross_tenant_details.append(detail)
            if self.strict:
                raise CrossTenantLeakError(json.dumps(detail, ensure_ascii=False))

    # ------------------------------------------------------------------
    # 失效
    # ------------------------------------------------------------------
    def invalidate(self, event):
        # type: (InvalidationEvent) -> CleanupScope
        """按失效事件清理匹配条目，返回实际清理范围。"""
        scope = CleanupScope(reason=event.reason)
        for key, entry in list(self._entries.items()):
            if not event.matches(entry):
                continue
            scope.count += 1
            scope.tenant_ids.append(key.tenant_id)
            scope.fingerprints.append(key.fingerprint)
            scope.tables.extend(entry.tables)
            scope.evicted_keys.append(self._key_text(key))
            del self._entries[key]
        self._rebuild_fingerprint_index()
        if scope.count:
            self.report.invalidations += 1
            self.report.cleanup_scopes.append(scope)
        return scope

    def invalidate_many(self, events):
        # type: (List[InvalidationEvent]) -> List[CleanupScope]
        return [self.invalidate(event) for event in events]

    def _rebuild_fingerprint_index(self):
        # type: () -> None
        index = {}  # type: Dict[str, set]
        for key in self._entries:
            index.setdefault(key.fingerprint, set()).add(key.tenant_id)
        self._fingerprint_tenants = index

    # ------------------------------------------------------------------
    # LRU 回收
    # ------------------------------------------------------------------
    def _enforce_capacity(self):
        # type: () -> None
        if self.max_entries is None:
            return
        scope = CleanupScope(reason="lru_eviction")
        while len(self._entries) > self.max_entries:
            old_key, old_entry = self._entries.popitem(last=False)
            scope.count += 1
            scope.tenant_ids.append(old_key.tenant_id)
            scope.fingerprints.append(old_key.fingerprint)
            scope.tables.extend(old_entry.tables)
            scope.evicted_keys.append(self._key_text(old_key))
        if scope.count:
            self.report.evictions += scope.count
            self.report.cleanup_scopes.append(scope)
            self._rebuild_fingerprint_index()

    # ------------------------------------------------------------------
    # 错误结果校验（供模拟器/测试调用）
    # ------------------------------------------------------------------
    def record_wrong_result(self, request, expected_result, actual_result, cause):
        # type: (QueryRequest, Any, Any, str) -> Dict[str, Any]
        """登记一次错误结果（实际可见结果与应执行查询的结果不一致）。"""
        detail = {
            "request_id": request.request_id,
            "fingerprint": request.fingerprint,
            "tenant_id": request.tenant_id,
            "role": request.role,
            "cause": cause,
            "expected": expected_result,
            "actual": actual_result,
        }
        self.report.wrong_results += 1
        self.report.wrong_result_details.append(detail)
        return detail

    # ------------------------------------------------------------------
    # 辅助
    # ------------------------------------------------------------------
    @staticmethod
    def _key_text(key):
        # type: (CacheKey) -> str
        return json.dumps(key.as_namespace(), sort_keys=True, ensure_ascii=False)

    def __len__(self):
        return len(self._entries)

    def __contains__(self, key):
        return key in self._entries

    def keys(self):
        # type: () -> List[CacheKey]
        return list(self._entries.keys())

    def get_entry(self, key):
        # type: (CacheKey) -> Optional[CacheEntry]
        return self._entries.get(key)
