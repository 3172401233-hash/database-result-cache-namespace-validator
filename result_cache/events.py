"""缓存失效事件。

事件是不可变值对象，``matches`` 判断某条缓存条目是否受该事件影响。
事件本身不执行删除，删除与清理范围统计由 ``ResultCacheNamespace`` 完成。
"""
from dataclasses import dataclass
from typing import Any, Tuple

from result_cache.models import CacheEntry


def _norm_table(name):
    # type: (Any) -> str
    return str(name).strip().lower()


@dataclass(frozen=True)
class InvalidationEvent:
    """失效事件基类。"""

    reason: str = "invalidation"

    def matches(self, entry):
        # type: (CacheEntry) -> bool
        raise NotImplementedError


@dataclass(frozen=True)
class DMLInvalidation(InvalidationEvent):
    """表数据变更（INSERT/UPDATE/DELETE/TRUNCATE）导致的失效。

    仅清理同租户下引用了受影响表的条目；行级安全（RLS）条目同样
    必须失效，因为缓存的行快照可能已经过时。
    """

    tenant_id: str = ""
    tables: Tuple[str, ...] = ()
    reason: str = "dml"

    def matches(self, entry):
        if entry.key.tenant_id != self.tenant_id:
            return False
        affected = {_norm_table(table) for table in self.tables}
        return bool(affected.intersection(entry.tables))


@dataclass(frozen=True)
class SchemaInvalidation(InvalidationEvent):
    """schema 结构或 search_path 解析规则变化导致的失效。

    清理同租户下 search_path 与受影响 schema 有交集的全部条目。
    ``schemas`` 为空表示该租户的全部缓存失效（如 search_path 全局调整）。
    """

    tenant_id: str = ""
    schemas: Tuple[str, ...] = ()
    reason: str = "schema_change"

    def matches(self, entry):
        if entry.key.tenant_id != self.tenant_id:
            return False
        if not self.schemas:
            return True
        affected = {_norm_table(schema) for schema in self.schemas}
        return bool(affected.intersection(entry.key.schema_path))


@dataclass(frozen=True)
class FunctionInvalidation(InvalidationEvent):
    """函数定义/版本变化导致的失效。

    清理同租户下依赖该函数且缓存版本低于新版本的条目。
    """

    tenant_id: str = ""
    function_name: str = ""
    new_version: str = ""
    reason: str = "function_change"

    def matches(self, entry):
        if entry.key.tenant_id != self.tenant_id:
            return False
        name = _norm_table(self.function_name)
        versions = dict(entry.key.function_versions)
        if name not in versions:
            return False
        return versions[name] != self.new_version


@dataclass(frozen=True)
class PermissionInvalidation(InvalidationEvent):
    """角色权限/RLS 策略变化导致的失效。

    必须清理同租户同角色的全部条目（权限版本不同天然不会命中，但旧
    条目仍占内存，需要主动清理）；``role`` 为空表示该租户所有角色失效。
    """

    tenant_id: str = ""
    role: str = ""
    reason: str = "permission_change"

    def matches(self, entry):
        if entry.key.tenant_id != self.tenant_id:
            return False
        if not self.role:
            return True
        return entry.key.role == self.role.strip().lower()


@dataclass(frozen=True)
class TenantResetInvalidation(InvalidationEvent):
    """租户级整体失效（如租户删除、密钥轮换、强制下线）。"""

    tenant_id: str = ""
    reason: str = "tenant_reset"

    def matches(self, entry):
        return entry.key.tenant_id == self.tenant_id
