from __future__ import annotations

import copy
import unittest

from citracer.trace.document import build_trace_document
from citracer.analysis.fcm import attach_fcm_projection, project_fcm
from citracer.analysis.metric_catalog import METRIC_CATALOG_VERSION
from citracer.core.model import TraceContractError
from tests.fixtures import trace_bundle


def model() -> dict[str, object]:
    return {
        "schema_version": "citracer-fcm-model-v1",
        "model_id": "fcm:test-v1",
        "metric_catalog_version": METRIC_CATALOG_VERSION,
        "fuzzifier": 2.0,
        "minimum_feature_fraction": 1.0,
        "features": [
            {
                "metric_id": "task_scan_rows_isf_normalized",
                "transform": "identity",
                "center": 0.0,
                "scale": 1.0,
                "weight": 1.0,
            },
            {
                "metric_id": "drf_rows",
                "transform": "log1p",
                "center": 0.0,
                "scale": 1.0,
                "weight": 1.0,
            },
        ],
        "prototypes": [
            {
                "prototype_id": "prototype:spill",
                "label": "Spill-heavy composite",
                "coordinates": {
                    "task_scan_rows_isf_normalized": 1.0,
                    "drf_rows": 0.0,
                },
            },
            {
                "prototype_id": "prototype:reduction",
                "label": "Regional reduction composite",
                "coordinates": {
                    "task_scan_rows_isf_normalized": 0.0,
                    "drf_rows": 1.0,
                },
            },
        ],
    }


class FCMProjectionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.trace = build_trace_document(trace_bundle())

    def test_projects_snapshot_through_frozen_prototypes(self) -> None:
        projection = project_fcm(self.trace, model())

        self.assertEqual(projection["availability"], "complete")
        self.assertAlmostEqual(
            sum(item["membership"] for item in projection["memberships"]), 1.0
        )
        self.assertFalse(projection["interpretation"]["membership_ranks_interventions"])
        self.assertEqual(projection["snapshot_id"], self.trace["canonical_snapshot"]["snapshot_id"])

    def test_attachment_updates_diagnosis_but_not_measured_snapshot(self) -> None:
        enriched = attach_fcm_projection(self.trace, model())

        self.assertNotEqual(enriched["document_id"], self.trace["document_id"])
        self.assertEqual(
            enriched["canonical_snapshot"]["snapshot_id"],
            self.trace["canonical_snapshot"]["snapshot_id"],
        )
        self.assertEqual(len(enriched["diagnosis_overview"]["regime_memberships"]), 2)
        self.assertIn("fcm_projection", enriched["analysis_extensions"])

    def test_missing_required_feature_returns_unavailable_projection(self) -> None:
        value = model()
        value["features"].append(
            {
                "metric_id": "remote_fragment_fraction",
                "transform": "identity",
                "scale": 1.0,
            }
        )
        for prototype in value["prototypes"]:
            prototype["coordinates"]["remote_fragment_fraction"] = 0.0

        projection = project_fcm(self.trace, value)

        self.assertEqual(projection["availability"], "unavailable")
        self.assertEqual(projection["memberships"], [])
        self.assertEqual(projection["abstention_reason"], "insufficient_feature_coverage")

    def test_rejects_raw_topology_count_as_fcm_feature(self) -> None:
        value = model()
        value["features"][0]["metric_id"] = "citus_task_count"
        for prototype in value["prototypes"]:
            coordinate = prototype["coordinates"].pop(
                "task_scan_rows_isf_normalized"
            )
            prototype["coordinates"]["citus_task_count"] = coordinate

        with self.assertRaisesRegex(TraceContractError, "context_only"):
            project_fcm(self.trace, value)

    def test_abstains_before_projection_when_task_plan_coverage_is_low(self) -> None:
        trace = copy.deepcopy(self.trace)
        metric = next(
            item
            for item in trace["canonical_snapshot"]["metrics"]["values"]
            if item["metric_id"] == "task_plan_coverage_ratio"
        )
        metric["value"] = 0.5

        projection = project_fcm(trace, model())

        self.assertEqual(projection["availability"], "unavailable")
        self.assertEqual(
            projection["abstention_reason"],
            "task_plan_coverage_below_frozen_minimum",
        )

    def test_rejects_model_fitted_with_a_different_metric_catalog(self) -> None:
        value = model()
        value["metric_catalog_version"] = "citracer-metric-catalog-v2"

        with self.assertRaisesRegex(TraceContractError, "metric catalog"):
            project_fcm(self.trace, value)


if __name__ == "__main__":
    unittest.main()
