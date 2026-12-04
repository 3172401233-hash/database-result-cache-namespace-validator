import unittest

from result_cache import (
    DMLInvalidation,
    FunctionInvalidation,
    PermissionInvalidation,
    QueryRequest,
    ResultCacheNamespace,
    SchemaInvalidation,
    Simulation,
    TenantResetInvalidation,
)
from result_cache.models import normalize_search_path
from result_cache.namespace import detect_temp_schemas
from result_cache.simulation import LegacySqlOnlyCache


def make_request(
    request_id,
    fingerprint="fp_select_orders",
    tenant_id="t1",
    role="analyst",
    result=None,
    expected_result=None,
    search_path=("public",),
    function_versions=None,
    tables=("orders",),
    row_security=False,
    permission_version=1,
    session_id=None,
    temp_schemas=None,
):
    return QueryRequest(
        request_id=request_id,
        fingerprint=fingerprint,
        tenant_id=tenant_id,
        role=role,
        search_path=search_path,
        function_versions=function_versions or {},
        result=result if result is not None else {"rows": ["%s-default" % tenant_id]},
        expected_result=expected_result,
        tables=tables,
        row_security=row_security,
        permission_version=permission_version,
        session_id=session_id,
        temp_schemas=temp_schemas,
    )


class CacheKeyNamespaceTest(unittest.TestCase):
    def test_same_request_hits_cache(self):
        cache = ResultCacheNamespace()
        first = cache.execute(make_request("r1", result={"rows": ["a"]}))
        second = cache.execute(make_request("r2", result={"rows": ["b"]}))

        self.assertFalse(first.hit)
        self.assertTrue(second.hit)
        self.assertEqual(second.result, {"rows": ["a"]})
        self.assertEqual(cache.report.hits, 1)
        self.assertEqual(cache.report.misses, 1)

    def test_tenant_isolation_same_sql_separate_keys(self):
        cache = ResultCacheNamespace()
        cache.execute(make_request("r1", tenant_id="t1", result={"rows": ["t1-data"]}))
        response_t2 = cache.execute(
            make_request("r2", tenant_id="t2", result={"rows": ["t2-data"]})
        )

        self.assertFalse(response_t2.hit)
        self.assertEqual(response_t2.result, {"rows": ["t2-data"]})
        self.assertEqual(len(cache), 2)
        self.assertEqual(cache.report.cross_tenant_hits, 1)
        self.assertEqual(cache.report.wrong_results, 0)

    def test_role_and_permission_version_participate_in_key(self):
        cache = ResultCacheNamespace()
        cache.execute(make_request("r1", role="analyst", permission_version=1))

        other_role = cache.execute(
            make_request("r2", role="auditor", permission_version=1)
        )
        bumped = cache.execute(
            make_request("r3", role="analyst", permission_version=2)
        )

        self.assertFalse(other_role.hit)
        self.assertFalse(bumped.hit)

    def test_search_path_normalization_and_isolation(self):
        self.assertEqual(
            normalize_search_path("Public, App"),
            normalize_search_path(["public", "app"]),
        )
        cache = ResultCacheNamespace()
        cache.execute(make_request("r1", search_path=("public", "app")))
        changed = cache.execute(make_request("r2", search_path=("app", "public")))

        self.assertFalse(changed.hit)
        same = cache.execute(make_request("r3", search_path="public, app"))
        self.assertTrue(same.hit)

    def test_function_versions_participate_in_key(self):
        cache = ResultCacheNamespace()
        cache.execute(
            make_request("r1", function_versions={"tax": "v1", "fx": "9"})
        )
        changed = cache.execute(
            make_request("r2", function_versions={"tax": "v2", "fx": "9"})
        )
        reordered = cache.execute(
            make_request("r3", function_versions={"fx": "9", "tax": "v1"})
        )

        self.assertFalse(changed.hit)
        self.assertTrue(reordered.hit)


class TempSchemaTest(unittest.TestCase):
    def test_temp_schema_requires_session(self):
        cache = ResultCacheNamespace()
        request = make_request(
            "r1", search_path=("pg_temp", "public"), session_id=None
        )
        with self.assertRaises(ValueError):
            cache.execute(request)

    def test_temp_schema_session_isolation(self):
        cache = ResultCacheNamespace()
        req_kwargs = dict(search_path=("pg_temp_3", "public"))
        cache.execute(
            make_request("r1", session_id="s1", result={"rows": ["s1"]}, **req_kwargs)
        )
        other_session = cache.execute(
            make_request("r2", session_id="s2", result={"rows": ["s2"]}, **req_kwargs)
        )
        same_session = cache.execute(
            make_request("r3", session_id="s1", result={"rows": ["ignored"]}, **req_kwargs)
        )

        self.assertFalse(other_session.hit)
        self.assertEqual(other_session.result, {"rows": ["s2"]})
        self.assertTrue(same_session.hit)
        self.assertEqual(same_session.result, {"rows": ["s1"]})

    def test_detect_temp_schemas_explicit_and_auto(self):
        explicit = make_request("r1", temp_schemas=["PG_TEMP_X"])
        self.assertEqual(detect_temp_schemas(explicit), ("pg_temp_x",))
        auto = make_request("r2", search_path=("public", "pg_temp_2"))
        self.assertEqual(detect_temp_schemas(auto), ("pg_temp_2",))


class InvalidationTest(unittest.TestCase):
    def test_dml_invalidation_scoped_to_tenant_and_table(self):
        cache = ResultCacheNamespace()
        cache.execute(
            make_request("r1", tenant_id="t1", tables=("orders",), fingerprint="fp1")
        )
        cache.execute(
            make_request("r2", tenant_id="t1", tables=("users",), fingerprint="fp2")
        )
        cache.execute(
            make_request("r3", tenant_id="t2", tables=("orders",), fingerprint="fp1")
        )

        scope = cache.invalidate(DMLInvalidation(tenant_id="t1", tables=("orders",)))

        self.assertEqual(scope.count, 1)
        self.assertEqual(scope.tenant_ids, ["t1"])
        self.assertEqual(len(cache), 2)
        again = cache.execute(
            make_request("r4", tenant_id="t1", tables=("orders",), fingerprint="fp1")
        )
        self.assertFalse(again.hit)

    def test_schema_invalidation_matches_search_path(self):
        cache = ResultCacheNamespace()
        cache.execute(make_request("r1", tenant_id="t1", search_path=("public", "app")))
        cache.execute(make_request("r2", tenant_id="t1", search_path=("reporting",)))

        scope = cache.invalidate(SchemaInvalidation(tenant_id="t1", schemas=("app",)))
        self.assertEqual(scope.count, 1)
        self.assertEqual(len(cache), 1)

        full_scope = cache.invalidate(SchemaInvalidation(tenant_id="t1"))
        self.assertEqual(full_scope.count, 1)
        self.assertEqual(len(cache), 0)

    def test_function_invalidation(self):
        cache = ResultCacheNamespace()
        cache.execute(
            make_request("r1", tenant_id="t1", function_versions={"tax": "v1"})
        )
        scope = cache.invalidate(
            FunctionInvalidation(tenant_id="t1", function_name="tax", new_version="v2")
        )
        self.assertEqual(scope.count, 1)
        self.assertEqual(scope.reason, "function_change")

    def test_permission_invalidation_clears_role_cache(self):
        cache = ResultCacheNamespace()
        cache.execute(make_request("r1", tenant_id="t1", role="analyst", row_security=True))
        cache.execute(make_request("r2", tenant_id="t1", role="auditor"))
        cache.execute(make_request("r3", tenant_id="t2", role="analyst"))

        scope = cache.invalidate(
            PermissionInvalidation(tenant_id="t1", role="analyst")
        )
        self.assertEqual(scope.count, 1)
        self.assertEqual(len(cache), 2)

        tenant_scope = cache.invalidate(PermissionInvalidation(tenant_id="t2"))
        self.assertEqual(tenant_scope.count, 1)

    def test_tenant_reset_clears_only_one_tenant(self):
        cache = ResultCacheNamespace()
        cache.execute(make_request("r1", tenant_id="t1"))
        cache.execute(make_request("r2", tenant_id="t2"))

        scope = cache.invalidate(TenantResetInvalidation(tenant_id="t1"))
        self.assertEqual(scope.count, 1)
        self.assertEqual(len(cache), 1)


class EvictionTest(unittest.TestCase):
    def test_lru_eviction_respects_capacity(self):
        cache = ResultCacheNamespace(max_entries=2)
        cache.execute(make_request("r1", fingerprint="fp1"))
        cache.execute(make_request("r2", fingerprint="fp2"))
        # 刷新 fp1，使 fp2 成为最久未使用
        cache.execute(make_request("r3", fingerprint="fp1"))
        cache.execute(make_request("r4", fingerprint="fp3"))

        self.assertEqual(len(cache), 2)
        self.assertEqual(cache.report.evictions, 1)
        eviction_scope = cache.report.cleanup_scopes[-1]
        self.assertEqual(eviction_scope.reason, "lru_eviction")
        self.assertEqual(eviction_scope.fingerprints, ["fp2"])

        fp2_again = cache.execute(make_request("r5", fingerprint="fp2"))
        self.assertFalse(fp2_again.hit)


class SimulationAndWrongResultTest(unittest.TestCase):
    def test_expected_result_mismatch_is_recorded(self):
        sim = Simulation()
        sim.submit_request(
            make_request("r1", tenant_id="t1", result={"v": 1}, expected_result={"v": 1})
        )
        # 模拟失效后真实结果已变为 v2，但事件缺失导致返回陈旧 v1
        sim.submit_request(
            make_request("r2", tenant_id="t1", result={"v": 2}, expected_result={"v": 2})
        )
        self.assertEqual(sim.report.wrong_results, 1)
        detail = sim.report.wrong_result_details[0]
        self.assertEqual(detail["cause"], "stale_or_cross_namespace_result")

    def test_legacy_sql_only_cache_leaks_across_tenants(self):
        legacy = LegacySqlOnlyCache()
        legacy.execute(
            make_request("r1", tenant_id="t1", result={"rows": ["secret-t1"]})
        )
        response = legacy.execute(
            make_request(
                "r2",
                tenant_id="t2",
                result={"rows": ["t2"]},
                expected_result={"rows": ["t2"]},
            )
        )
        self.assertTrue(response.hit)
        self.assertEqual(response.result, {"rows": ["secret-t1"]})
        self.assertEqual(legacy.cross_tenant_hits, 1)
        self.assertEqual(legacy.wrong_results, 1)

    def test_namespaced_cache_has_no_wrong_result_in_full_flow(self):
        sim = Simulation(max_entries=10)
        sim.submit_request(
            make_request(
                "r1",
                tenant_id="t1",
                role="analyst",
                row_security=True,
                result={"rows": ["t1-v1"]},
                expected_result={"rows": ["t1-v1"]},
            )
        )
        sim.submit_request(
            make_request(
                "r2",
                tenant_id="t2",
                role="analyst",
                row_security=True,
                result={"rows": ["t2-v1"]},
                expected_result={"rows": ["t2-v1"]},
            )
        )
        # 权限变更：旧权限版本条目被清理，新版本重新执行
        sim.submit_event(PermissionInvalidation(tenant_id="t1", role="analyst"))
        sim.submit_request(
            make_request(
                "r3",
                tenant_id="t1",
                role="analyst",
                row_security=True,
                permission_version=2,
                result={"rows": ["t1-v2"]},
                expected_result={"rows": ["t1-v2"]},
            )
        )

        report = sim.report
        self.assertEqual(report.wrong_results, 0)
        # t2 首次请求识别一次；t1 权限失效后索引重建，再次请求又识别一次
        self.assertEqual(report.cross_tenant_hits, 2)
        self.assertEqual(report.invalidations, 1)
        self.assertEqual(report.cleanup_scopes[0].tenant_ids, ["t1"])

    def test_strict_mode_raises_on_cross_tenant(self):
        sim = Simulation(strict=True)
        sim.submit_request(make_request("r1", tenant_id="t1"))
        with self.assertRaises(Exception):
            sim.submit_request(make_request("r2", tenant_id="t2"))


if __name__ == "__main__":
    unittest.main()
