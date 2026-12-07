from __future__ import annotations

import unittest

from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle


class DiagnosisOverviewTest(unittest.TestCase):
    def test_reports_latest_branch_without_calling_it_wan_root_cause(self) -> None:
        diagnosis = build_trace_document(trace_bundle())["diagnosis_overview"]

        timing = next(
            item for item in diagnosis["findings"] if item["category"] == "timing"
        )
        self.assertIn("completed last", timing["title"])
        self.assertIn("not an isolated WAN cause", timing["statement"])
        self.assertFalse(timing["causal_claim"])
        self.assertEqual(timing["phenomenon"], "latest_observed_completion")
        self.assertEqual(timing["critical_path_relation"], "on_selected_chain")
        self.assertTrue(timing["alternative_explanations"])

    def test_marks_spill_when_it_is_on_selected_task_branch(self) -> None:
        bundle = trace_bundle()
        # The second fixture task finishes last and therefore forms the selected branch.
        bundle["worker_actual_plans"][1]["plan"]["Plan"]["Temp Written Blocks"] = 128

        diagnosis = build_trace_document(bundle)["diagnosis_overview"]
        spill = next(
            item for item in diagnosis["findings"] if item["category"] == "resource"
        )

        self.assertIn("critical chain", spill["statement"])
        self.assertFalse(spill["causal_claim"])

    def test_drf_finding_explicitly_rejects_time_attribution(self) -> None:
        diagnosis = build_trace_document(trace_bundle(task_rows=(180, 20)))[
            "diagnosis_overview"
        ]
        reduction = next(
            item for item in diagnosis["findings"] if item["category"] == "data_flow"
        )

        self.assertIn("not a time contribution", reduction["statement"])


if __name__ == "__main__":
    unittest.main()
