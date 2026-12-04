# database-result-cache-namespace-validator

验证查询结果缓存命名空间、租户隔离与失效回收的纯 Python 模拟器。

## 背景与问题

旧实现的查询结果缓存键只包含 SQL 文本（SQL 指纹）：

- 不区分**租户**：租户 B 的相同 SQL 直接命中租户 A 写入的结果；
- 不区分**角色 / 行级权限（RLS）**：低权限角色读到高权限角色缓存的行；
- 不区分 **search_path**：同名对象在不同 schema 下解析到不同数据却互相命中；
- 不区分**函数版本**：函数定义变更后仍返回基于旧函数计算的结果；
- 不区分**临时 schema 会话**：不同会话的私有临时对象互相污染。

本项目实现一个带完整命名空间的内存结果缓存，并输出跨租户命中、
错误结果与清理范围统计，用于验证缓存设计的正确性。

## 重要说明：不连接数据库

本项目是**缓存逻辑模拟器**，全程不连接任何数据库：

- 不依赖任何数据库驱动，不打开网络连接，不执行真实 SQL；
- “查询执行结果”由调用方在 `QueryRequest.result` 中直接提供；
- SQL 指纹（fingerprint）被视为已归一化的输入，项目不做 SQL 解析；
- 仅使用 Python 标准库，目标运行版本 **Python 3.8.2**
  （使用 `dataclasses`、`typing`、`collections.OrderedDict`，无 3.9+ 语法）。

## 缓存键命名空间

完整缓存键 `CacheKey` 由以下维度共同组成，任一维度不同即为不同条目：

| 维度 | 归一化规则 | 隔离的问题 |
| --- | --- | --- |
| `fingerprint` | 原样使用 | SQL 文本 |
| `tenant_id` | 原样使用 | 跨租户泄露 |
| `role` | 去空白、转小写 | 角色 / RLS 越权 |
| `schema_path` | 拆分逗号、去空白、转小写、去空项后排序无关比较 | search_path 差异 |
| `function_versions` | `(函数名, 版本)` 排序元组，传入顺序无关 | 函数变更后陈旧结果 |
| `permission_version` | 整数，权限/RLS 策略变更后递增 | 权限缓存陈旧 |
| `session_id` | 仅当涉及临时 schema（`pg_temp*`）时绑定 | 临时 schema 会话隔离 |

涉及临时 schema 的请求必须提供 `session_id`，否则抛出 `ValueError`；
不含临时 schema 的请求该维度恒为 `None`，普通会话间共享缓存不受影响。

## 失效事件与清理范围

所有事件均为租户内匹配，不会误伤其他租户：

- `DMLInvalidation`：按 `(租户, 表)` 清理引用该表的条目（含 RLS 条目）；
- `SchemaInvalidation`：按 `(租户, schema)` 清理 search_path 命中的条目，
  `schemas` 为空表示该租户全量失效；
- `FunctionInvalidation`：清理同租户依赖该函数且版本不是新版本的条目；
- `PermissionInvalidation`：清理同租户某角色（或全部角色）的条目；
- `TenantResetInvalidation`：整租户失效（删除租户、密钥轮换等）。

每次失效返回 `CleanupScope`，记录原因、数量、涉及租户/指纹/表以及被清理
键的完整文本，便于审计“清理范围”。

## 缓存回收

- `ResultCacheNamespace(max_entries=N)` 启用容量上限；
- 基于 `OrderedDict` 的 LRU：命中时移动到队尾，超限时从队首淘汰；
- 淘汰同样生成 `CleanupScope(reason="lru_eviction")` 并计入 `report.evictions`。

## 统计输出

`CacheReport` 关键字段：

- `cross_tenant_hits` / `cross_tenant_details`：相同指纹出现在多个租户时
  记录**跨租户风险次数**（新命名空间下键不同，不会真正泄露，仅用于监控）；
  `strict=True` 时改为直接抛出 `CrossTenantLeakError`；
- `wrong_results` / `wrong_result_details`：请求声明了 `expected_result`
  但缓存实际返回值不一致的次数与详情（陈旧结果、跨命名空间结果）；
- `cleanup_scopes`：每次失效与 LRU 回收的清理范围清单。

## 目录结构

```
result_cache/
  exceptions.py      # 异常定义
  models.py          # CacheKey / CacheEntry / QueryRequest / CacheReport / CleanupScope
  events.py          # 五类失效事件及匹配规则
  namespace.py       # 缓存命名空间核心：键构建、命中、失效、LRU
  simulation.py      # 批量驱动器 + 旧版仅 SQL 键缓存对照器
tests/
  test_cache_namespace.py   # 18 个 unittest 用例
examples/
  demo.py            # 端到端对照示例（不连数据库）
```

## 使用方式

```python
from result_cache import (
    QueryRequest, ResultCacheNamespace,
    PermissionInvalidation, DMLInvalidation,
)

cache = ResultCacheNamespace(max_entries=128)

request = QueryRequest(
    request_id="req-1",
    fingerprint="fp_select_orders",
    tenant_id="tenant-a",
    role="analyst",
    search_path=("public", "app"),
    function_versions={"tax": "v1"},
    tables=("orders",),
    row_security=True,
    permission_version=1,
    result={"rows": [...]},          # 模拟“执行查询”的结果
)
response = cache.execute(request)
print(response.hit, response.result)

cache.invalidate(PermissionInvalidation(tenant_id="tenant-a", role="analyst"))
cache.invalidate(DMLInvalidation(tenant_id="tenant-a", tables=("orders",)))
print(cache.report.as_dict())
```

运行端到端示例：

```bash
python examples/demo.py
```

## 运行测试

```bash
python -m unittest
```

测试覆盖：

- **租户隔离**：相同 SQL 在不同租户/角色/权限版本/search_path/函数版本下键不同；
- **schema 变化**：search_path 归一化、顺序差异与 `SchemaInvalidation`；
- **权限缓存**：RLS 角色权限版本隔离与 `PermissionInvalidation` 清理；
- **临时 schema**：会话必填校验、跨会话隔离；
- **函数变更**：版本参与键、`FunctionInvalidation`；
- **缓存回收**：LRU 容量与淘汰范围；
- **旧缓存对照**：`LegacySqlOnlyCache` 复现跨租户命中与错误结果。
