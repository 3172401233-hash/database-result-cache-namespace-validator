"""端到端示例：对比旧版“仅 SQL 键”缓存与命名空间缓存。

运行方式：``python examples/demo.py``

整个示例不连接任何数据库，查询结果由请求对象直接给出。
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from result_cache import (
    DMLInvalidation,
    PermissionInvalidation,
    QueryRequest,
    Simulation,
)
from result_cache.simulation import LegacySqlOnlyCache


def build_requests():
    return [
        QueryRequest(
            request_id="t1-analyst-v1",
            fingerprint="fp_select_orders",
            tenant_id="tenant-a",
            role="analyst",
            search_path=("public", "app"),
            function_versions={"tax": "v1"},
            tables=("orders",),
            row_security=True,
            permission_version=1,
            result={"rows": ["A-订单-1"]},
            expected_result={"rows": ["A-订单-1"]},
        ),
        QueryRequest(
            request_id="t2-analyst-v1",
            fingerprint="fp_select_orders",
            tenant_id="tenant-b",
            role="analyst",
            search_path=("public", "app"),
            function_versions={"tax": "v1"},
            tables=("orders",),
            row_security=True,
            permission_version=1,
            result={"rows": ["B-订单-1"]},
            expected_result={"rows": ["B-订单-1"]},
        ),
    ]


def run_legacy(requests):
    print("== 旧版缓存（键只含 SQL 指纹）==")
    legacy = LegacySqlOnlyCache()
    for request in requests:
        response = legacy.execute(request)
        print(
            "  %s -> hit=%s result=%s"
            % (request.request_id, response.hit, response.result)
        )
    print(
        "  跨租户命中=%d 错误结果=%d"
        % (legacy.cross_tenant_hits, legacy.wrong_results)
    )


def run_namespaced(requests):
    print("== 命名空间缓存（租户/角色/schema/函数/权限/会话）==")
    simulation = Simulation(max_entries=16)
    for request in requests:
        response = simulation.submit_request(request)
        print(
            "  %s -> hit=%s owner=%s result=%s"
            % (
                request.request_id,
                response.hit,
                response.owner_tenant,
                response.result,
            )
        )

    print("-- 权限失效：tenant-a analyst 的 RLS 策略调整 --")
    scope = simulation.submit_event(
        PermissionInvalidation(tenant_id="tenant-a", role="analyst")
    )
    print("  清理范围:", json.dumps(scope.as_dict(), ensure_ascii=False))

    refreshed = QueryRequest(
        request_id="t1-analyst-v2",
        fingerprint="fp_select_orders",
        tenant_id="tenant-a",
        role="analyst",
        search_path=("public", "app"),
        function_versions={"tax": "v1"},
        tables=("orders",),
        row_security=True,
        permission_version=2,
        result={"rows": ["A-订单-2"]},
        expected_result={"rows": ["A-订单-2"]},
    )
    response = simulation.submit_request(refreshed)
    print("  %s -> hit=%s result=%s" % (refreshed.request_id, response.hit, response.result))

    print("-- DML 失效：tenant-a 的 orders 表更新 --")
    scope = simulation.submit_event(
        DMLInvalidation(tenant_id="tenant-a", tables=("orders",))
    )
    print("  清理范围:", json.dumps(scope.as_dict(), ensure_ascii=False))
    print("  报告:", json.dumps(simulation.report.as_dict(), ensure_ascii=False, indent=2))


def main():
    requests = build_requests()
    run_legacy(requests)
    print()
    run_namespaced(requests)


if __name__ == "__main__":
    main()
