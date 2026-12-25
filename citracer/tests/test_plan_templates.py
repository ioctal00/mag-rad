from __future__ import annotations

import unittest

from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle


class PlanTemplateViewTest(unittest.TestCase):
    def test_groups_identical_worker_plan_shapes(self) -> None:
        view = build_trace_document(trace_bundle())["plan_template_view"]

        self.assertEqual(view["template_count"], 1)
        self.assertEqual(view["instance_count"], 2)
        template = view["templates"][0]
        self.assertEqual(template["instance_count"], 2)
        self.assertEqual(template["root_node_type"], "Aggregate")
        self.assertEqual(len(template["operators"]), 2)

        root = next(item for item in template["operators"] if item["path"] == [])
        scan = next(item for item in template["operators"] if item["path"] == [0])
        self.assertEqual(root["time_ms"]["p50"], 9.5)
        self.assertAlmostEqual(root["time_ms"]["p95"], 9.95)
        self.assertEqual(scan["actual_rows"]["min"], 100.0)
        self.assertEqual(scan["actual_rows_per_loop"]["min"], 100.0)
        self.assertEqual(scan["effective_rows_total"]["min"], 100.0)
        self.assertEqual(scan["relation_pattern"], "events_#")
        self.assertEqual(root["spill"]["observed_instance_count"], 0)

    def test_separates_structurally_different_worker_plans(self) -> None:
        bundle = trace_bundle()
        bundle["worker_actual_plans"][1]["plan"]["Plan"]["Plans"][0][
            "Node Type"
        ] = "Index Scan"

        view = build_trace_document(bundle)["plan_template_view"]

        self.assertEqual(view["template_count"], 2)
        self.assertEqual(
            sorted(item["instance_count"] for item in view["templates"]),
            [1, 1],
        )

    def test_retains_spill_outlier_instance_reference(self) -> None:
        bundle = trace_bundle()
        bundle["worker_actual_plans"][1]["plan"]["Plan"]["Temp Written Blocks"] = 128

        template = build_trace_document(bundle)["plan_template_view"]["templates"][0]
        root = next(item for item in template["operators"] if item["path"] == [])

        self.assertEqual(root["spill"]["observed_instance_count"], 1)
        self.assertEqual(root["spill"]["instance_count"], 2)
        self.assertEqual(len(root["instance_refs"]), 2)

    def test_effective_rows_include_actual_loops_without_worker_double_count(self) -> None:
        bundle = trace_bundle(task_rows=(10, 20))
        first_scan = bundle["worker_actual_plans"][0]["plan"]["Plan"]["Plans"][0]
        first_scan["Actual Loops"] = 3
        first_scan["Workers"] = [
            {"Actual Rows": 7, "Actual Loops": 1},
            {"Actual Rows": 9, "Actual Loops": 1},
        ]

        template = build_trace_document(bundle)["plan_template_view"]["templates"][0]
        scan = next(item for item in template["operators"] if item["path"] == [0])

        self.assertEqual(scan["actual_rows_per_loop"]["min"], 10.0)
        self.assertEqual(scan["effective_rows_total"]["min"], 20.0)
        self.assertEqual(scan["effective_rows_total"]["max"], 30.0)
        self.assertEqual(
            scan["row_accounting"]["parallel_detail_policy"],
            "parent_summary_only",
        )


if __name__ == "__main__":
    unittest.main()
