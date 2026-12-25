from __future__ import annotations

import copy
import unittest

from citracer.trace.document import build_trace_document, prepare_trace_document, validate_trace_document
from citracer.core.model import TraceContractError
from tests.fixtures import trace_bundle


class ContractFailureTest(unittest.TestCase):
    def test_rejects_regional_plan_from_another_trace(self) -> None:
        bundle = trace_bundle()
        bundle["regional_plans"][0]["application_name"] = "another-trace"

        with self.assertRaises(TraceContractError):
            build_trace_document(bundle)

    def test_worker_endpoint_mismatch_is_partial_not_silent(self) -> None:
        bundle = copy.deepcopy(trace_bundle())
        bundle["worker_actual_plans"][0]["worker_endpoint"] = "10.99.0.1"
        document = build_trace_document(bundle)

        self.assertFalse(document["validation"]["complete"])
        self.assertEqual(
            document["operator_execution_graph"]["coverage"]["actual_worker_plans"]["status"],
            "partial",
        )
        self.assertIn(
            "task_worker_mismatch",
            {issue["code"] for issue in document["operator_execution_graph"]["issues"]},
        )

    def test_childless_gather_is_reported_as_incomplete_plan_evidence(self) -> None:
        bundle = copy.deepcopy(trace_bundle())
        worker_root = bundle["worker_actual_plans"][0]["plan"]["Plan"]
        worker_root["Plans"] = [
            {
                "Node Type": "Gather",
                "Workers Planned": 2,
                "Workers Launched": 2,
                "Actual Rows": 100,
            }
        ]

        document = build_trace_document(bundle)

        self.assertTrue(document["validation"]["valid"])
        self.assertFalse(document["validation"]["complete"])
        issue = document["validation"]["operator_shape_issues"][0]
        self.assertEqual(issue["code"], "invalid_operator_main_child_count")
        self.assertEqual(issue["node_type"], "Gather")
        self.assertEqual(issue["observed_main_children"], 0)

    def test_initplan_is_not_counted_as_sort_main_input(self) -> None:
        bundle = copy.deepcopy(trace_bundle())
        original_root = bundle["gac_plan"]["Plan"]
        original_root["Parent Relationship"] = "Outer"
        bundle["gac_plan"]["Plan"] = {
            "Node Type": "Sort",
            "Sort Key": ["tenant_id"],
            "Plans": [
                {
                    "Node Type": "Result",
                    "Parent Relationship": "InitPlan",
                    "Actual Rows": 1,
                },
                original_root,
            ],
        }

        document = build_trace_document(bundle)

        self.assertEqual(document["validation"]["operator_shape_issues"], [])
        self.assertTrue(document["validation"]["complete"])

    def test_setop_inputs_follow_postgres_version_and_ignore_initplans(self) -> None:
        for version, inputs, valid in (
            ("180004", 2, True), ("180004", 1, False), ("170010", 1, True),
            ("170010", 2, False), (None, 1, True), (None, 2, True),
            (None, 0, False), (None, 3, False),
        ):
            with self.subTest(version=version, inputs=inputs):
                bundle = trace_bundle()
                bundle["execution_context"] = {"postgres_nodes": {
                    "gac-1": {"node_role": "gac", "metadata": {"server_version_num": version}},
                }}
                bundle["gac_plan"]["Plan"] = {
                    "Node Type": "SetOp",
                    "Plans": [{"Node Type": "Result"} for _ in range(inputs)] +
                             [{"Node Type": "Result", "Parent Relationship": "InitPlan"}],
                }
                document = build_trace_document(bundle)
                self.assertEqual(not document["validation"]["operator_shape_issues"], valid)
                self.assertEqual(validate_trace_document(document), document["validation"])

    def test_loading_saved_postgres_18_setop_refreshes_old_unary_validation(self) -> None:
        bundle = trace_bundle()
        bundle["execution_context"] = {"postgres_nodes": {
            "gac-1": {"node_role": "gac", "metadata": {"server_version_num": "180004"}},
            "another-gac": {"node_role": "gac", "metadata": {"server_version_num": "170010"}},
        }}
        bundle["gac_plan"]["Plan"] = {
            "Node Type": "SetOp",
            "Plans": [bundle["gac_plan"]["Plan"], {"Node Type": "Result"}],
        }
        original = build_trace_document(bundle)
        self.assertTrue(original["validation"]["complete"])
        stale = copy.deepcopy(original)
        stale["validation"].update(complete=False, issue_count=1, operator_shape_issues=[
            {"node_type": "SetOp", "expected": "exactly 1 main child"},
        ])
        self.assertEqual(prepare_trace_document(stale)["validation"], original["validation"])
        bundle["gac_plan"]["Plan"]["Plans"].pop()
        self.assertFalse(build_trace_document(bundle)["validation"]["complete"])


if __name__ == "__main__":
    unittest.main()
