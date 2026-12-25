from __future__ import annotations

import copy
import unittest

from citracer.reconstruction.correlation import resolve_bipartite
from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle


class BipartiteCorrelationTest(unittest.TestCase):
    def test_counts_distributed_subplan_tasks_even_if_not_all_were_captured(self) -> None:
        bundle = trace_bundle()
        root = bundle["regional_plans"][0]["plan"]["Plan"]
        outer_job = root["Distributed Query"]["Job"]
        nested_task = outer_job["Tasks"].pop()
        outer_job["Task Count"] = 1
        # Workers' rendered EXPLAIN text is not another coordinator job.
        nested_task["Remote Plan"] = [{"Distributed Query": {"Job": {"Task Count": 50}}}]
        nested_job = {"Task Count": 1, "Tasks": [nested_task]}
        root["Distributed Query"]["Subplans"] = [{
            "PlannedStmt": [{"Plan": {"Node Type": "Aggregate", "Plans": [
                {"Node Type": "Custom Scan", "Distributed Query": {"Job": nested_job}}
            ]}}]
        }]
        for declared, observed, complete in ((1, 2, True), (2, 2, False), (1, 1, False)):
            with self.subTest(declared=declared, observed=observed):
                nested_job["Task Count"] = declared
                bundle["worker_actual_plans"] = bundle["worker_actual_plans"][:observed]
                doc = build_trace_document(bundle)
                coverage = doc["operator_execution_graph"]["coverage"]
                self.assertEqual(coverage["citus_tasks"]["planned"], 1 + declared)
                workers = coverage["actual_worker_plans"]
                self.assertEqual(workers["expected_tasks"], 1 + declared)
                self.assertEqual(workers["matched_tasks"], observed)
                self.assertEqual(workers["missing_tasks"], 1 + declared - observed)
                self.assertEqual(doc["validation"]["complete"], complete)

    def test_accepts_unique_global_assignment(self) -> None:
        result = resolve_bipartite(
            {
                "worker-a": {"task-1": 20, "task-2": 2},
                "worker-b": {"task-1": 2, "task-2": 20},
            }
        )

        self.assertEqual(
            {(item.left_id, item.right_id) for item in result.matches},
            {("task-1", "worker-a"), ("task-2", "worker-b")},
        )
        self.assertFalse(result.ambiguous)
        self.assertFalse(result.unmatched)

    def test_preserves_multiple_optimal_assignments_as_ambiguous(self) -> None:
        result = resolve_bipartite(
            {
                "worker-a": {"task-1": 10, "task-2": 10},
                "worker-b": {"task-1": 10, "task-2": 10},
            }
        )

        self.assertFalse(result.matches)
        self.assertEqual(
            result.ambiguous,
            {
                "worker-a": ("task-1", "task-2"),
                "worker-b": ("task-1", "task-2"),
            },
        )

    def test_reports_missing_candidate_as_unmatched(self) -> None:
        result = resolve_bipartite({"worker-a": {}})

        self.assertEqual(result.unmatched, ("worker-a",))
        self.assertFalse(result.matches)

    def test_two_worker_plans_cannot_claim_one_task(self) -> None:
        bundle = trace_bundle()
        bundle["worker_actual_plans"].append(dict(bundle["worker_actual_plans"][0]))
        bundle["worker_actual_plans"][-1]["worker_pid"] = "9901"
        bundle["worker_actual_plans"][-1]["query_id"] = "9902"

        document = build_trace_document(bundle)
        coverage = document["operator_execution_graph"]["coverage"]["actual_worker_plans"]
        ledger = document["evidence_ledger"]

        self.assertEqual(coverage["duplicate_task_matches"], 0)
        self.assertEqual(coverage["status"], "partial")
        self.assertGreaterEqual(ledger["summary"]["by_status"]["ambiguous"], 2)

    def test_query_scoped_nested_statement_is_not_a_missing_worker_plan(self) -> None:
        bundle = trace_bundle()
        nested = copy.deepcopy(bundle["worker_actual_plans"][0])
        nested.update(
            {
                "worker_pid": "9911",
                "query_id": "9912",
                "query_text": "SELECT count(*) FROM public.events_102 WHERE tenant_id > 0",
            }
        )
        bundle["worker_actual_plans"].append(nested)

        document = build_trace_document(bundle)
        graph = document["operator_execution_graph"]
        coverage = graph["coverage"]["actual_worker_plans"]

        self.assertEqual(coverage["status"], "complete")
        self.assertEqual(coverage["nested_worker_executions"], 1)
        self.assertEqual(coverage["observed"], 3)
        self.assertTrue(document["validation"]["complete"])
        self.assertIn(
            "nested_worker_execution",
            {edge["relation"] for edge in graph["edges"]},
        )


if __name__ == "__main__":
    unittest.main()
