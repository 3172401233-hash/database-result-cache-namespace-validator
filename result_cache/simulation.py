"""批量请求/事件模拟驱动器与旧版（仅 SQL 键）缓存对照器。"""
from collections import OrderedDict
from typing import Any, List, Optional, Tuple

from result_cache.events import InvalidationEvent
from result_cache.models import QueryRequest, QueryResponse
from result_cache.namespace import ResultCacheNamespace


class Simulation:
    """按时间顺序驱动请求与失效事件，聚合可见结果与统计报告。

    用法::

        sim = Simulation(max_entries=128)
        sim.submit_requests([...])          # 或 submit(...) 交错事件与请求
        sim.submit_events([...])
        report = sim.report

    当请求提供了 ``expected_result`` 时，驱动器会把缓存实际返回的结果
    与期望值比较，不一致即登记为错误结果（wrong result）。
    """

    def __init__(self, max_entries=None, strict=False):
        # type: (Optional[int], bool) -> None
        self.cache = ResultCacheNamespace(max_entries=max_entries, strict=strict)
        self._responses = OrderedDict()  # type: OrderedDict[str, QueryResponse]

    def submit(self, item):
        # type: (Any) -> Any
        """提交单个请求或失效事件。"""
        if isinstance(item, InvalidationEvent):
            return self.cache.invalidate(item)
        return self.submit_request(item)

    def submit_request(self, request):
        # type: (QueryRequest) -> QueryResponse
        response = self.cache.execute(request)
        self._responses[request.request_id] = response
        if request.expected_result is not None and response.result != request.expected_result:
            self.cache.record_wrong_result(
                request=request,
                expected_result=request.expected_result,
                actual_result=response.result,
                cause="stale_or_cross_namespace_result",
            )
        return response

    def submit_requests(self, requests):
        # type: (List[QueryRequest]) -> List[QueryResponse]
        return [self.submit_request(request) for request in requests]

    def submit_events(self, events):
        # type: (List[InvalidationEvent]) -> List[Any]
        return [self.cache.invalidate(event) for event in events]

    def submit_event(self, event):
        # type: (InvalidationEvent) -> Any
        return self.cache.invalidate(event)

    @property
    def report(self):
        return self.cache.report

    def response_of(self, request_id):
        # type: (str) -> Optional[QueryResponse]
        return self._responses.get(request_id)


class LegacySqlOnlyCache:
    """仅以 SQL 文本/指纹为键的旧版缓存，用于复现题目中的缺陷。

    该实现刻意忽略租户、角色、search_path、函数版本与权限版本，
    相同指纹的请求会直接复用先到者写入的结果，从而产生跨租户命中
    和错误结果，供测试与文档对照使用。
    """

    def __init__(self):
        self._store = OrderedDict()  # type: OrderedDict[str, Tuple[str, Any]]
        self.cross_tenant_hits = 0
        self.wrong_results = 0

    def execute(self, request):
        # type: (QueryRequest) -> QueryResponse
        key = request.fingerprint
        if key in self._store:
            owner_tenant, cached_result = self._store[key]
            if owner_tenant != request.tenant_id:
                self.cross_tenant_hits += 1
            if request.expected_result is not None and cached_result != request.expected_result:
                self.wrong_results += 1
            cache_key = self.cache_key(request)
            return QueryResponse(
                request_id=request.request_id,
                cache_key=cache_key,
                hit=True,
                result=cached_result,
                owner_tenant=owner_tenant,
                owner_role=None,
                stored=False,
            )
        self._store[key] = (request.tenant_id, request.result)
        cache_key = self.cache_key(request)
        return QueryResponse(
            request_id=request.request_id,
            cache_key=cache_key,
            hit=False,
            result=request.result,
            owner_tenant=request.tenant_id,
            owner_role=request.role,
            stored=True,
        )

    @staticmethod
    def cache_key(request):
        # type: (QueryRequest) -> Any
        # 旧键只有 SQL 指纹，其余命名空间维度被丢弃——这正是缺陷来源。
        return CacheKeyShim(fingerprint=request.fingerprint)


class CacheKeyShim:
    """旧版缓存键的最小表示，仅包含 SQL 指纹。"""

    def __init__(self, fingerprint):
        self.fingerprint = fingerprint

    def as_namespace(self):
        return {"fingerprint": self.fingerprint}

    def __repr__(self):
        return "CacheKeyShim(fingerprint=%r)" % self.fingerprint
