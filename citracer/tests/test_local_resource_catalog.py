from __future__ import annotations

import unittest
from typing import Any

from citracer.analysis.metric_catalog import (
    comparison_plan_properties,
    coverage_plan_properties,
    metric_catalog_document,
    plan_property_names_for_view,
)
from citracer.comparison.intervention import build_intervention_record
from citracer.comparison.trace_diff import build_trace_diff_result
from citracer.core.evidence import OutputPolicy
from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle
from tests.test_intervention import manifest


RESOURCE_CASES = (
    (
        "Seq Scan",
        {
            "Shared I/O Read Time": (1.25, 2.5),
            "Shared I/O Write Time": (0.0, 0.5),
            "Local I/O Read Time": (3.0, 4.0),
            "Local I/O Write Time": (0.5, 1.5),
            "I/O Read Time": (4.25, 6.5),
            "I/O Write Time": (0.5, 2.0),
            "Temp I/O Read Time": (2.0, 3.0),
            "Temp I/O Write Time": (3.0, 5.0),
        },
    ),
    ("Aggregate", {"HashAgg Batches": (1, 4), "Disk Usage": (0, 128)}),
    (
        "Hash",
        {
            "Original Hash Buckets": (512, 1024),
            "Hash Buckets": (1024, 2048),
            "Original Hash Batches": (1, 2),
            "Hash Batches": (2, 4),
        },
    ),
    ("Materialize", {"Storage": ("Memory", "Disk"), "Maximum Storage": (64, 128)}),
    (
        "Memoize",
        {
            "Cache Hits": (10, 20),
            "Cache Misses": (5, 10),
            "Cache Evictions": (0, 2),
            "Cache Overflows": (0, 1),
            "Cache Mode": ("logical", "binary"),
        },
    ),
)
RESOURCE_VALUES = {
    name: values for _, properties in RESOURCE_CASES for name, values in properties.items()
}
COMPARISON_ONLY = {"Storage", "Cache Mode", "Original Hash Buckets", "Original Hash Batches"}


def resource_document(
    side: int, *, omit: bool = False, detail_level: str = "compact"
) -> dict[str, Any]:
    bundle = trace_bundle()
    bundle["trace_token"] = f"trace-local-resource-{side}"
    bundle["regional_plans"][0]["application_name"] = f"trace-local-resource-{side}-eu"
    for node_type, properties in RESOURCE_CASES:
        bundle["gac_plan"]["Plan"]["Plans"].append(
            {
                "Node Type": node_type,
                "Parent Relationship": "InitPlan",
                "Actual Rows": 1,
                "Actual Loops": 1,
                **({} if node_type == "Seq Scan" else {"Plans": [{"Node Type": "Result"}]}),
                **({} if omit else {name: values[side] for name, values in properties.items()}),
            }
        )
    return build_trace_document(
        bundle, output_policy=OutputPolicy.for_detail_level(detail_level)
    )


def resource_deltas(views: dict[str, Any]) -> dict[str, Any]:
    return {
        delta["property"]: delta
        for operator in views["resources"]["operator_property_deltas"]
        for delta in operator["property_deltas"]
    }


class LocalResourceCatalogTest(unittest.TestCase):
    def test_resource_properties_are_classified_and_exported(self) -> None:
        exported = {
            item["property_name"]: item
            for item in metric_catalog_document()["plan_properties"]
        }
        for name in RESOURCE_VALUES:
            with self.subTest(property=name):
                self.assertIn(name, comparison_plan_properties())
                self.assertIn(name, plan_property_names_for_view("resources"))
                self.assertEqual(exported[name]["diff_view"], "resources")
                self.assertEqual(
                    name in coverage_plan_properties(), name not in COMPARISON_ONLY
                )
                for view in ("data_flow", "placement", "outcome_context"):
                    self.assertNotIn(name, plan_property_names_for_view(view))

    def test_raw_properties_survive_compact_and_full_trace_builds(self) -> None:
        for detail_level in ("compact", "full"):
            document = resource_document(0, detail_level=detail_level)
            nodes = {
                tuple(node["attributes"]["plan_path"]): node
                for node in document["operator_execution_graph"]["nodes"]
                if node["kind"] == "gac_operator"
            }
            for index, (_, properties) in enumerate(RESOURCE_CASES, start=1):
                retained = nodes[(index,)]["attributes"]["properties"]
                for name, values in properties.items():
                    with self.subTest(detail_level=detail_level, property=name):
                        self.assertEqual(retained[name], values[0])
                        self.assertIs(type(retained[name]), type(values[0]))

    def test_intervention_includes_numeric_and_categorical_resource_changes(self) -> None:
        record = build_intervention_record(
            resource_document(0), resource_document(1), manifest()
        )
        self.assertEqual(record["record_status"], "accepted")
        deltas = resource_deltas(record["structured_diff"])
        self.assertEqual(set(deltas), set(RESOURCE_VALUES))
        for name, (before, after) in RESOURCE_VALUES.items():
            with self.subTest(property=name):
                self.assertEqual(deltas[name]["before"], before)
                self.assertEqual(deltas[name]["after"], after)
                self.assertEqual(
                    deltas[name]["delta"],
                    None if isinstance(before, str) else after - before,
                )

    def test_trace_diff_types_each_resource_change_and_retains_evidence_refs(self) -> None:
        result = build_trace_diff_result(resource_document(0), resource_document(1))
        self.assertEqual(result["construction_status"]["status"], "complete")
        deltas = resource_deltas(result["views"])
        changes = {
            item["property_delta"]["property"]: item
            for item in result["changes"]
            if item["type"] == "resource_evidence_changed"
        }
        self.assertEqual(set(changes), set(RESOURCE_VALUES))
        self.assertEqual(set(deltas), set(RESOURCE_VALUES))
        for name, change in changes.items():
            with self.subTest(property=name):
                self.assertEqual(change["property_delta"], deltas[name])
                self.assertEqual(change["scope"], "operator:gac")
                self.assertIn(change["alignment_level"], {"identity_exact", "path_exact"})
                self.assertEqual(
                    set(change["evidence_refs"]), {change["before_id"], change["after_id"]}
                )

    def test_missing_resource_properties_are_not_imputed_as_zero(self) -> None:
        missing = resource_document(0, omit=True)
        observed = resource_document(1)
        for node in missing["operator_execution_graph"]["nodes"]:
            properties = node.get("attributes", {}).get("properties", {})
            self.assertFalse(set(properties) & set(RESOURCE_VALUES))
        for before, after in ((missing, observed), (observed, missing)):
            with self.subTest(before_missing=before is missing):
                result = build_trace_diff_result(before, after)
                self.assertEqual(resource_deltas(result["views"]), {})
                record = build_intervention_record(before, after, manifest())
                self.assertEqual(resource_deltas(record["structured_diff"]), {})
        missing_result = build_trace_diff_result(missing, resource_document(1, omit=True))
        self.assertEqual(resource_deltas(missing_result["views"]), {})

    def test_observed_zero_is_not_missing_and_unchanged_values_produce_no_delta(self) -> None:
        result = build_trace_diff_result(resource_document(0), resource_document(1))
        deltas = resource_deltas(result["views"])
        for name in ("Shared I/O Write Time", "Disk Usage", "Cache Evictions", "Cache Overflows"):
            with self.subTest(property=name):
                self.assertEqual(deltas[name]["before"], 0)
                self.assertEqual(deltas[name]["after"], RESOURCE_VALUES[name][1])
                self.assertEqual(deltas[name]["delta"], RESOURCE_VALUES[name][1])
        unchanged = resource_document(0)
        self.assertEqual(
            resource_deltas(build_trace_diff_result(unchanged, unchanged)["views"]), {}
        )


if __name__ == "__main__":
    unittest.main()
