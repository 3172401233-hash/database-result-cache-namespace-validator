"""缓存命名空间的数据模型。

所有模型仅使用标准库，且保持 Python 3.8.2 兼容
（``dataclasses`` + ``typing``，不使用 3.9+ 的内置泛型写法）。
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


def normalize_search_path(search_path):
    # type: (Any) -> Tuple[str, ...]
    """将 search_path 归一化为去空白、去空项的小写字符串元组。

    大小写按常见数据库（如 PostgreSQL 未加引号的标识符）规则统一折叠，
    保证 ``"Public, App"`` 与 ``"public,app"`` 生成相同的键组成部分。
    """
    if search_path is None:
        return ()
    if isinstance(search_path, str):
        parts = search_path.split(",")
    else:
        parts = list(search_path)
    normalized = []
    for part in parts:
        name = str(part).strip().lower()
        if name:
            normalized.append(name)
    return tuple(normalized)


def normalize_function_versions(function_versions):
    # type: (Any) -> Tuple[Tuple[str, str], ...]
    """将函数版本映射/序列归一化为有序的 ``(函数名, 版本)`` 元组。"""
    if function_versions is None:
        return ()
    if isinstance(function_versions, dict):
        items = list(function_versions.items())
    else:
        items = list(function_versions)
    normalized = [(str(name).strip().lower(), str(version)) for name, version in items]
    return tuple(sorted(normalized))


@dataclass(frozen=True)
class CacheKey:
    """完整缓存键。

    键中除 SQL 指纹外还包含租户、角色、归一化 search_path、函数版本、
    权限版本以及临时 schema 所属会话，任意一项不同都会得到不同的键，
    从而避免相同 SQL 文本跨租户/角色/schema 命中彼此的结果。
    """

    fingerprint: str
    tenant_id: str
    role: str
    schema_path: Tuple[str, ...]
    function_versions: Tuple[Tuple[str, str], ...]
    permission_version: int
    session_id: Optional[str]

    def as_namespace(self):
        # type: () -> Dict[str, Any]
        """返回键的可读字典形式，便于日志与断言。"""
        return {
            "fingerprint": self.fingerprint,
            "tenant_id": self.tenant_id,
            "role": self.role,
            "search_path": list(self.schema_path),
            "function_versions": dict(self.function_versions),
            "permission_version": self.permission_version,
            "session_id": self.session_id,
        }


@dataclass
class CacheEntry:
    """一条缓存结果及其可见性元数据。"""

    key: CacheKey
    result: Any
    tables: Tuple[str, ...]
    row_security: bool
    created_at: int
    last_hit_at: int
    hit_count: int = 0

    def touch(self, now):
        # type: (int) -> None
        self.last_hit_at = now
        self.hit_count += 1


@dataclass
class QueryRequest:
    """一次查询请求（模拟器的输入单元）。

    :param request_id: 请求唯一标识，用于报告追踪。
    :param fingerprint: SQL 指纹（归一化后的 SQL 文本标识）。
    :param tenant_id: 租户标识。
    :param role: 当前数据库角色。
    :param search_path: schema 搜索路径（字符串或序列）。
    :param function_versions: 请求依赖的函数名到版本的映射。
    :param result: 缓存未命中时“执行查询”得到的结果（模拟器不真正连库）。
    :param tables: 查询引用的关系表（用于 DML/schema 失效匹配）。
    :param row_security: 是否受行级安全策略（RLS）约束。
    :param permission_version: 角色权限版本号；权限变更后递增。
    :param session_id: 会话标识；涉及临时 schema 时必须提供。
    :param temp_schemas: 显式声明的临时 schema 名称列表；为空时
        自动从 search_path 中识别 ``pg_temp`` 开头的 schema。
    """

    request_id: str
    fingerprint: str
    tenant_id: str
    role: str
    search_path: Any = ()
    function_versions: Any = None
    result: Any = None
    expected_result: Any = None
    tables: Tuple[str, ...] = ()
    row_security: bool = False
    permission_version: int = 1
    session_id: Optional[str] = None
    temp_schemas: Optional[List[str]] = None

    def normalized_tables(self):
        # type: () -> Tuple[str, ...]
        return tuple(sorted({str(table).strip().lower() for table in self.tables}))


@dataclass
class QueryResponse:
    """一次请求的可见结果与命中信息。"""

    request_id: str
    cache_key: CacheKey
    hit: bool
    result: Any
    owner_tenant: Optional[str]
    owner_role: Optional[str]
    stored: bool


@dataclass
class CleanupScope:
    """一次失效/回收操作实际清理的范围。"""

    reason: str
    count: int = 0
    tenant_ids: List[str] = field(default_factory=list)
    fingerprints: List[str] = field(default_factory=list)
    tables: List[str] = field(default_factory=list)
    evicted_keys: List[str] = field(default_factory=list)

    def as_dict(self):
        # type: () -> Dict[str, Any]
        return {
            "reason": self.reason,
            "count": self.count,
            "tenant_ids": sorted(set(self.tenant_ids)),
            "fingerprints": sorted(set(self.fingerprints)),
            "tables": sorted(set(self.tables)),
            "evicted_keys": list(self.evicted_keys),
        }


@dataclass
class CacheReport:
    """命名空间运行统计报告。"""

    total_requests: int = 0
    hits: int = 0
    misses: int = 0
    stored: int = 0
    cross_tenant_hits: int = 0
    wrong_results: int = 0
    invalidations: int = 0
    evictions: int = 0
    cleanup_scopes: List[CleanupScope] = field(default_factory=list)
    wrong_result_details: List[Dict[str, Any]] = field(default_factory=list)
    cross_tenant_details: List[Dict[str, Any]] = field(default_factory=list)

    def as_dict(self):
        # type: () -> Dict[str, Any]
        return {
            "total_requests": self.total_requests,
            "hits": self.hits,
            "misses": self.misses,
            "stored": self.stored,
            "cross_tenant_hits": self.cross_tenant_hits,
            "wrong_results": self.wrong_results,
            "invalidations": self.invalidations,
            "evictions": self.evictions,
            "cleanup_scopes": [scope.as_dict() for scope in self.cleanup_scopes],
            "wrong_result_details": list(self.wrong_result_details),
            "cross_tenant_details": list(self.cross_tenant_details),
        }
