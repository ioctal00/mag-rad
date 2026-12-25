"""Coordinator temp writes cover every local plan root of a regional coordinator.

The shapes mirror a captured join-placement pair (memorija_hj_g vs memorija_hj_c,
work_mem=64kB): moving the join from the GAC to the EU coordinator empties the
outer regional plan root (760 -> 0 blocks) while two Citus internal stage plans
write 388 + 380 blocks and the coordinator local task, in its own backend,
writes 4776 blocks.
"""

import unittest

from citracer.analysis.coordinator_accounting import build_coordinator_ledger
from citracer.comparison.account_diff import build_account_diff


def trace_document(*, outer, stages=(), local_tasks=()):
    """Build the minimal trace document read by build_coordinator_ledger.

    ``outer`` is a list of temp blocks, one per outer regional plan root.
    ``stages`` are temp blocks of internal stage roots owned by the first
    regional execution. ``local_tasks`` are ``(temp_blocks, backend)`` pairs; the
    backend ``"outer"`` reuses the first outer plan backend.
    """
    nodes, edges, plans, identities = [], [], [], []

    def add_plan(label, relation, owner, temp, backend, *, node_type="Custom Scan"):
        root = f"op:{label}"
        properties = {"Node Type": node_type, "Actual Rows": 8, "Actual Total Time": 1.0}
        if label == "outer:0" and stages:
            properties["Distributed Query"] = {"Subplans": [
                {"PlannedStmt": [{"Plan": {"Node Type": "Custom Scan"}}]} for _ in stages
            ]}
        if temp is not None:
            properties["Temp Written Blocks"] = temp
            properties["Temp Read Blocks"] = temp
        nodes.append({"id": root, "attributes": {"properties": properties}})
        plans.append({
            "plan_id": f"plan:{label}",
            "owner_relation": relation,
            "owner_node_id": owner,
            "root_operator_id": root,
            "backend_id": backend,
        })
        identities.append({"plan_id": f"plan:{label}", "operator_id": root})

    for index, temp in enumerate(outer):
        execution = f"regional_execution:{index}"
        nodes.append({"id": execution, "attributes": {
            "region": "eu", "duration_ms": 10.0, "coordinator_pid": str(5001 + index),
        }})
        add_plan(f"outer:{index}", "regional_plan", execution, temp, f"backend:outer:{index}")
    for index, temp in enumerate(stages):
        add_plan(f"stage:{index}", "citus_internal_stage_plan", "regional_execution:0",
                 temp, "backend:outer:0")
    for index, (temp, backend) in enumerate(local_tasks):
        execution = f"coordinator_task_execution:{index}"
        nodes.append({"id": execution, "attributes": {
            "region": "eu", "duration_ms": 5.0,
            "coordinator_pid": "5001" if backend == "outer" else str(6001 + index),
        }})
        edges.append({"source": "regional_execution:0", "target": execution,
                      "relation": "coordinator_task_execution"})
        add_plan(f"task:{index}", "coordinator_task_plan", execution, temp,
                 "backend:outer:0" if backend == "outer" else f"backend:{backend}",
                 node_type="Subquery Scan")
    return {
        "operator_execution_graph": {"nodes": nodes, "edges": edges},
        "canonical_trace": {"plan_scope_index": {"plans": plans, "operator_identities": identities}},
    }


def ledger(**kwargs):
    return build_coordinator_ledger(trace_document(**kwargs), {"records": []})


def account(label, **kwargs):
    return {"account_id": label, "ledgers": {"coordinators": ledger(**kwargs)}}


GAC_JOIN = {"outer": [380, 380]}
COORDINATOR_JOIN = {"outer": [0], "stages": [388, 380], "local_tasks": [(4776, "task")]}


class CoordinatorPlanRootsTest(unittest.TestCase):
    def test_region_total_sums_outer_internal_stage_and_local_task_roots(self):
        region = ledger(**COORDINATOR_JOIN)["by_region"]["eu"]
        total = region["coordinator_plan_root_resources"]
        written = total["temp_written_blocks"]
        self.assertEqual(written["value"], 0 + 388 + 380 + 4776)
        self.assertEqual(written["coverage_status"], "complete")
        self.assertEqual(written["aggregation_law"], "sum_across_disjoint_coordinator_plan_roots")
        components = total["components"]
        self.assertEqual(components["outer_plans"]["temp_written_blocks"]["value"], 0)
        self.assertEqual(components["internal_stages"]["temp_written_blocks"]["value"], 768)
        self.assertEqual(components["local_tasks"]["temp_written_blocks"]["value"], 4776)
        # The legacy outer-only view keeps its meaning.
        self.assertEqual(region["statement_root_resources"]["temp_written_blocks"]["value"], 0)

    def test_statement_entry_owns_its_stages_and_local_tasks(self):
        entry = ledger(**COORDINATOR_JOIN)["regional"]["regional_execution:0"]
        self.assertEqual(len(entry["internal_stage_plans"]), 2)
        written = entry["coordinator_plan_root_resources"]["temp_written_blocks"]
        self.assertEqual(written["value"], 5544)

    def test_diff_reports_coordinator_spill_growth_not_removal(self):
        diff = build_account_diff(account("gac", **GAC_JOIN), account("coord", **COORDINATOR_JOIN))
        scope = diff["coordinators"]["regional_rollups"]["matched_scopes"][0]
        changes = {change["path"]: change for change in scope["changes"]}
        total = changes["temp.written_blocks"]
        self.assertEqual((total["before"], total["after"]), (760, 5544))
        self.assertEqual(total["change_kind"], "increased")
        outer = changes["temp.outer.written_blocks"]
        self.assertEqual((outer["before"], outer["after"]), (760, 0))
        self.assertEqual(outer["change_kind"], "removed")
        rows = {row["path"]: row for row in scope["measurements"]}
        self.assertEqual(rows["temp.internal_stages.written_blocks"]["after"], 768)
        self.assertEqual(rows["temp.local_tasks.written_blocks"]["after"], 4776)

    def test_local_task_in_owner_backend_is_withheld_and_total_partial(self):
        region = ledger(outer=[10], stages=[20], local_tasks=[(40, "outer")])["by_region"]["eu"]
        total = region["coordinator_plan_root_resources"]
        self.assertEqual(total["withheld_local_task_root_count"], 1)
        self.assertEqual(total["temp_written_blocks"]["value"], 30)
        self.assertEqual(total["temp_written_blocks"]["coverage_status"], "partial")

    def test_task_id_in_a_different_namespace_does_not_prove_a_separate_process(self):
        for pid in (5001, None):
            with self.subTest(pid=pid):
                doc = trace_document(outer=[100], local_tasks=[(40, "task")])
                task = next(n for n in doc["operator_execution_graph"]["nodes"]
                            if n["id"] == "coordinator_task_execution:0")
                task["attributes"]["coordinator_pid"] = pid
                result = build_coordinator_ledger(doc, {"records": []})
                for scope in (result["by_region"]["eu"], result["regional"]["regional_execution:0"]):
                    total = scope["coordinator_plan_root_resources"]
                    self.assertEqual(total["withheld_local_task_root_count"], 1)
                    for key in ("temp_written_blocks", "temp_read_blocks"):
                        self.assertEqual(total[key]["value"], 100)
                        self.assertEqual(total[key]["coverage_status"], "partial")

    def test_missing_preparation_is_not_zero(self):
        doc = trace_document(outer=[0])
        op = doc["operator_execution_graph"]["nodes"][1]
        op["attributes"]["properties"]["Distributed Query"] = {"Subplans": [{}]}
        region = build_coordinator_ledger(doc, {"records": []})["by_region"]["eu"]
        total = region["coordinator_plan_root_resources"]
        self.assertEqual(total["uncaptured_internal_stage_plan_count"], 1)
        self.assertEqual(total["temp_written_blocks"]["coverage_status"], "partial")

    def test_replaying_an_old_graph_does_not_add_an_undeclared_nested_call(self):
        doc = trace_document(outer=[308, 0], stages=[308])
        del doc["operator_execution_graph"]["nodes"][1]["attributes"]["properties"]["Distributed Query"]
        data = build_coordinator_ledger(doc, {"records": []})
        for scope in (data["regional"]["regional_execution:0"], data["by_region"]["eu"]):
            total = scope["coordinator_plan_root_resources"]
            self.assertEqual(total["temp_written_blocks"]["value"], 308)
            self.assertEqual(total["temp_written_blocks"]["coverage_status"], "partial")
            self.assertEqual(total["withheld_internal_stage_root_count"], 1)

    def test_another_statement_cannot_supply_a_missing_preparation(self):
        doc = trace_document(outer=[80, 10], stages=[40])
        doc["canonical_trace"]["plan_scope_index"]["plans"][-1]["owner_node_id"] = "regional_execution:1"
        data = build_coordinator_ledger(doc, {"records": []})
        total = data["by_region"]["eu"]["coordinator_plan_root_resources"]
        self.assertEqual(total["temp_written_blocks"]["value"], 90)
        self.assertEqual(total["uncaptured_internal_stage_plan_count"], 1)
        self.assertEqual(total["withheld_internal_stage_root_count"], 1)

    def test_local_task_without_captured_plan_makes_total_partial(self):
        local_boundary = {"boundary_kind": "coordinator_local_task",
                          "coordinator_execution_id": "regional_execution:0", "region": "eu"}
        coordinators = build_coordinator_ledger(
            trace_document(outer=[10], stages=[20]), {"records": [local_boundary]})
        for scope in (coordinators["by_region"]["eu"],
                      coordinators["regional"]["regional_execution:0"]):
            total = scope["coordinator_plan_root_resources"]
            self.assertEqual(total["uncaptured_local_task_plan_count"], 1)
            self.assertEqual(total["temp_written_blocks"]["value"], 30)
            self.assertEqual(total["temp_written_blocks"]["coverage_status"], "partial")

    def test_captured_local_task_plan_keeps_total_complete(self):
        local_boundary = {"boundary_kind": "coordinator_local_task",
                          "coordinator_execution_id": "regional_execution:0", "region": "eu"}
        coordinators = build_coordinator_ledger(
            trace_document(**COORDINATOR_JOIN), {"records": [local_boundary]})
        total = coordinators["by_region"]["eu"]["coordinator_plan_root_resources"]
        self.assertEqual(total["uncaptured_local_task_plan_count"], 0)
        self.assertEqual(total["temp_written_blocks"]["coverage_status"], "complete")

    def test_a_different_local_job_cannot_supply_the_missing_plan(self):
        doc = trace_document(outer=[10], local_tasks=[(20, "other")])
        nodes = doc["operator_execution_graph"]["nodes"]
        task = next(n["attributes"] for n in nodes if n["id"] == "coordinator_task_execution:0")
        nodes.append({"id": "local", "attributes": {"source_text_sha256": "a" * 64}})
        record = {"boundary_kind": "coordinator_local_task", "task_id": "local",
                  "coordinator_execution_id": "regional_execution:0", "region": "eu"}
        for digest, expected in [("b" * 64, "partial"), ("a" * 64, "complete")]:
            task["correlation_text_sha256"] = digest
            result = build_coordinator_ledger(doc, {"records": [record]})
            for scope in (result["regional"]["regional_execution:0"], result["by_region"]["eu"]):
                total = scope["coordinator_plan_root_resources"]
                self.assertEqual(total["temp_written_blocks"]["coverage_status"], expected)
                self.assertEqual(total["temp_written_blocks"]["value"], 30)

    def test_region_cannot_borrow_a_missing_task_from_another_statement(self):
        doc = trace_document(outer=[10, 12], local_tasks=[(15, "first")])
        record = {"boundary_kind": "coordinator_local_task", "region": "eu",
                  "coordinator_execution_id": "regional_execution:1"}
        region = build_coordinator_ledger(doc, {"records": [record]})["by_region"]["eu"]
        total = region["coordinator_plan_root_resources"]
        self.assertEqual(total["temp_written_blocks"]["coverage_status"], "partial")
        self.assertEqual(total["uncaptured_local_task_plan_count"], 1)

    def test_missing_stage_counter_is_not_zero(self):
        region = ledger(outer=[10], stages=[None])["by_region"]["eu"]
        written = region["coordinator_plan_root_resources"]["temp_written_blocks"]
        self.assertEqual(written["value"], 10)
        self.assertEqual(written["coverage_status"], "partial")

    def test_partial_total_has_no_ratio(self):
        diff = build_account_diff(
            account("before", outer=[10], stages=[None]),
            account("after", outer=[20], stages=[None]),
        )
        scope = diff["coordinators"]["regional_rollups"]["matched_scopes"][0]
        total = next(c for c in scope["changes"] if c["path"] == "temp.written_blocks")
        self.assertNotIn("ratio_after_to_before", total)

    def test_outer_only_coordinator_keeps_previous_total(self):
        region = ledger(**GAC_JOIN)["by_region"]["eu"]
        total = region["coordinator_plan_root_resources"]["temp_written_blocks"]
        outer = region["statement_root_resources"]["temp_written_blocks"]
        self.assertEqual(total["value"], outer["value"])
        self.assertEqual(total["coverage_status"], "complete")


if __name__ == "__main__":
    unittest.main()
