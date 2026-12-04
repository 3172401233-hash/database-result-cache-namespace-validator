"""缓存命名空间相关异常。"""


class CacheError(Exception):
    """缓存模块基础异常。"""


class CrossTenantLeakError(CacheError):
    """检测到跨租户缓存泄露（不同租户命中同一份缓存条目）。

    仅在命名空间以严格模式（``strict=True``）运行时抛出；默认模式下
    该情况会被记录到报告的 ``cross_tenant_hits`` 统计中而不中断运行。
    """


class StaleFunctionError(CacheError):
    """请求依赖的函数版本与缓存条目记录的版本不一致。"""


class PermissionRevokedError(CacheError):
    """角色的行级权限已被撤销，旧结果不得继续可见。"""
