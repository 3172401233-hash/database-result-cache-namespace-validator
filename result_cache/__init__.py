"""查询结果缓存命名空间模拟器（纯标准库，不连接数据库）。

对外主要导出：

- ``ResultCacheNamespace``：缓存命名空间核心；
- ``InvalidationEvent`` 及其子类：失效事件；
- ``Simulation``：批量请求/事件驱动器；
- ``CacheReport``：统计报告（跨租户命中、错误结果、清理范围）。
"""
from result_cache.events import (
    DMLInvalidation,
    FunctionInvalidation,
    PermissionInvalidation,
    SchemaInvalidation,
    TenantResetInvalidation,
)
from result_cache.exceptions import CacheError, CrossTenantLeakError, StaleFunctionError
from result_cache.models import (
    CacheEntry,
    CacheKey,
    CacheReport,
    CleanupScope,
    QueryRequest,
    QueryResponse,
)
from result_cache.namespace import ResultCacheNamespace
from result_cache.simulation import Simulation

__all__ = [
    "ResultCacheNamespace",
    "Simulation",
    "DMLInvalidation",
    "SchemaInvalidation",
    "FunctionInvalidation",
    "PermissionInvalidation",
    "TenantResetInvalidation",
    "CacheError",
    "CrossTenantLeakError",
    "StaleFunctionError",
    "CacheKey",
    "CacheEntry",
    "CacheReport",
    "CleanupScope",
    "QueryRequest",
    "QueryResponse",
]
