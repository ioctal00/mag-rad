from copy import deepcopy
import unittest

from citracer.analysis.coordinator_accounting import observed_scalar
from citracer.comparison.account_diff import build_account_diff, compare_coordinator_ledgers


def counter(value):
    return observed_scalar(value, "blocks", "postgres_explain_plan_root_buffers")


def account(label, values):
    tasks = {}
    for i, value in enumerate(values):
        execution_id = f"{label}:task:{i}"
        tasks[execution_id] = {
            "execution_id": execution_id, "role": "regional_coordinator_task",
            "regional_execution_id": f"{label}:root", "ownership_status": "unique",
            "identity": {"region": "eu", "coordinator_pid": f"{label}-{i}",
                         "backend_lineage_id": f"node:42:{label}-{i}:100.000000",
                         "backend_statement_sequence": i + 1},
            "plan": {"plan_id": f"{label}:plan:{i}", "root_operator_type": "Aggregate",
                     "root_temp_written_blocks": counter(value), "root_temp_read_blocks": counter(0)},
            "statement_root_resources": {"temp_written_blocks": counter(value)},
        }
    return {"account_id": label, "ledgers": {"coordinators": {
        "coordinator_tasks": tasks,
        "by_region": {"eu": {"statement_root_resources": {
            "temp_written_blocks": counter(0), "temp_read_blocks": counter(0)}}},
    }}}


class CoordinatorAccountDiffTest(unittest.TestCase):
    def test_local_scope_is_visible_in_native_diff_workbench_and_observations(self):
        before, after = account("before", [7, 5]), account("after", [14, 10])
        original = deepcopy((before, after))
        diff = build_account_diff(before, after)
        local = diff["coordinators"]["local_tasks"]
        self.assertEqual(local["changed_scope_count"], 1)
        self.assertEqual(diff["summary"]["changed_coordinator_scope_count"], 1)
        self.assertEqual(diff["coordinators"]["regional_rollups"]["changed_scope_count"], 0)
        scope = local["scopes"][0]
        self.assertEqual(scope["entity_alignment"], "not_attempted")
        self.assertEqual(len(scope["before_roots"]), 2)
        self.assertEqual(len(scope["after_roots"]), 2)
        writes = next(m for m in scope["measurements"] if m["path"].endswith("written_blocks_max"))
        self.assertEqual((writes["before"], writes["after"]), (7, 14))
        self.assertEqual(writes["absolute_delta"], 7)
        self.assertEqual(writes["ratio_after_to_before"], 2)
        self.assertEqual(writes["aggregation_law"], "maximum_not_sum")
        self.assertIsNone(local["total_nonoverlap"])
        self.assertTrue(local["total_nonoverlap_reason"])
        visible = next(s for s in diff["workbench"]["sections"]["coordinators"]["scopes"]
                       if s["scope_kind"] == "coordinator_local_tasks")
        self.assertEqual(visible["measurements"], scope["measurements"])
        observation = next(o for o in diff["observations"] if o["rule_id"] == "ACCOUNT-COORDINATOR-WORK-CHANGE-v1")
        self.assertIn("coordinator_local_tasks:region:eu", observation["detail"]["changed_scopes"])
        self.assertEqual((before, after), original)

    def test_changed_PIDs_and_plan_ids_do_not_create_entity_matches(self):
        diff = build_account_diff(account("before", [7]), account("after", [7]))
        scope = diff["coordinators"]["local_tasks"]["scopes"][0]
        self.assertEqual(scope["availability"], "matched")
        self.assertEqual(scope["alignment_level"], "rollup_scope")
        self.assertEqual(scope["entity_alignment"], "not_attempted")
        self.assertEqual(scope["change_count"], 0)
        self.assertNotEqual(scope["before_roots"][0]["execution_id"], scope["after_roots"][0]["execution_id"])

    def test_missing_local_scope_is_not_a_zero(self):
        diff = build_account_diff(account("before", []), account("after", [7]))
        scope = diff["coordinators"]["local_tasks"]["scopes"][0]
        self.assertEqual(scope["availability"], "only_after")
        self.assertEqual(scope["before_root_count"], 0)
        self.assertTrue(all(m["before"] is None for m in scope["measurements"]))
        self.assertTrue(all(m["status"] == "only_after" for m in scope["measurements"]))
        self.assertEqual(diff["coordinators"]["local_tasks"]["changed_scope_count"], 1)

    def test_incomplete_or_unattributable_roots_suppress_maximum_and_ratio(self):
        for field in ("ownership", "coverage", "missing"):
            with self.subTest(field=field):
                before, after = account("before", [7, 5]), account("after", [14, 10])
                root = after["ledgers"]["coordinators"]["coordinator_tasks"]["after:task:1"]
                if field == "ownership":
                    root["ownership_status"] = "unresolved"
                elif field == "coverage":
                    root["plan"]["root_temp_written_blocks"]["coverage_status"] = "partial"
                else:
                    del root["plan"]["root_temp_written_blocks"]
                scope = build_account_diff(before, after)["coordinators"]["local_tasks"]["scopes"][0]
                writes = next(m for m in scope["measurements"] if m["path"].endswith("written_blocks_max"))
                self.assertIsNone(writes["after"])
                self.assertNotIn("ratio_after_to_before", writes)

    def test_changed_counter_definition_cannot_hide_behind_maximum(self):
        before, after = account("before", [7]), account("after", [14])
        root = after["ledgers"]["coordinators"]["coordinator_tasks"]["after:task:0"]
        root["plan"]["root_temp_written_blocks"]["formula_version"] = "v2"
        scope = build_account_diff(before, after)["coordinators"]["local_tasks"]["scopes"][0]
        writes = next(m for m in scope["measurements"] if m["path"].endswith("written_blocks_max"))
        self.assertEqual(writes["status"], "not_comparable")
        self.assertIn("payload_semantics", writes["changed_fields"])
        self.assertNotIn("absolute_delta", writes)

    def test_regions_are_separate_and_unmatched_regions_are_not_fabricated_pairs(self):
        before, after = account("before", [7]), account("after", [14])
        after["ledgers"]["coordinators"]["coordinator_tasks"]["after:task:0"]["identity"]["region"] = "us"
        scopes = build_account_diff(before, after)["coordinators"]["local_tasks"]["scopes"]
        self.assertEqual([(s["region"], s["availability"]) for s in scopes], [("eu", "only_before"), ("us", "only_after")])
        self.assertTrue(all("ratio_after_to_before" not in m for s in scopes for m in s["measurements"]))

    def test_no_tasks_keeps_existing_coordinator_views_unchanged(self):
        diff = compare_coordinator_ledgers({}, {})
        self.assertEqual(diff["local_tasks"]["scopes"], [])
        self.assertEqual(diff["changed_scope_count"], 0)


if __name__ == "__main__":
    unittest.main()
