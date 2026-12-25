from __future__ import annotations

import unittest

from citracer.core.evidence import (
    OutputPolicy,
    collection_summary,
    evidence_reference_summary,
)
from citracer.analysis.metric_catalog import (
    DOMAINS,
    METRICS,
    PLAN_PROPERTIES,
    comparison_plan_properties,
    coverage_plan_properties,
    metric,
    metric_catalog_document,
    metric_ids_for_regime_vector,
    metric_ids_for_view,
    plan_property_names_for_view,
)
from citracer.analysis.regime import sum_repartition_stage_counts


class MetricCatalogTest(unittest.TestCase):
    def test_repartition_stage_counts_are_read_from_retained_citus_job(self) -> None:
        root = {
            "id": "regional-stage",
            "attributes": {
                "properties": {
                    "Distributed Query": {
                        "Job": {
                            "Dependent Jobs": [
                                {"Map Task Count": 64, "Merge Task Count": 12},
                                {"Map Task Count": 64, "Merge Task Count": 12},
                            ],
                            "Task Count": 12,
                        }
                    }
                }
            },
        }

        self.assertEqual(
            sum_repartition_stage_counts([root]),
            {"map": 128.0, "merge": 24.0, "final": 12.0},
        )

    def test_repartition_stage_counts_deduplicate_repeated_hook_observations(self) -> None:
        first = repartition_stage_root("stage-event-1", "distributed-stage:stable")
        repeated = repartition_stage_root("stage-event-2", "distributed-stage:stable")
        distinct = repartition_stage_root("stage-event-3", "distributed-stage:other")

        self.assertEqual(
            sum_repartition_stage_counts([first, repeated, distinct]),
            {"map": 128.0, "merge": 24.0, "final": 8.0},
        )

    def test_catalog_has_unique_ids_and_valid_domain_references(self) -> None:
        domain_ids = [item.domain_id for item in DOMAINS]
        metric_ids = [item.metric_id for item in METRICS]
        property_names = [item.property_name for item in PLAN_PROPERTIES]

        self.assertEqual(len(domain_ids), len(set(domain_ids)))
        self.assertEqual(len(metric_ids), len(set(metric_ids)))
        self.assertEqual(len(property_names), len(set(property_names)))
        self.assertTrue(all(item.domain_id in domain_ids for item in METRICS))

        document = metric_catalog_document()
        self.assertEqual(document["schema_version"], "citracer-metric-catalog-v10")
        self.assertEqual(len(document["domains"]), 6)
        self.assertEqual(
            sum(len(domain["metrics"]) for domain in document["domains"]),
            len(METRICS),
        )

        fdw_payload = metric("region_to_gac_payload_bytes")
        self.assertEqual(fdw_payload.evidence_kind, "observed")
        self.assertEqual(fdw_payload.measurement_kind, "observed")

    def test_diff_and_coverage_views_are_derived_from_the_catalog(self) -> None:
        self.assertEqual(
            metric_ids_for_view("data_flow"),
            {
                "worker_to_region_task_payload_bytes",
                "region_to_gac_rows",
                "region_to_gac_payload_bytes",
                "regional_input_rows",
                "regional_output_rows",
                "regional_input_to_output_rows_ratio",
                "drf_rows",
                "join_output_rows",
                "side_a_scan_rows",
                "side_b_scan_rows",
                "gac_final_rows",
                "gac_fanin_rows",
                "gac_fanin_to_final_rows_ratio",
                "repartition_transfer_bytes",
                "intermediate_materialized_bytes",
                "intermediate_materialized_bytes_per_source_row",
                "side_a_partitioned_rows",
                "side_b_partitioned_rows",
                "target_partition_input_rows",
                "logical_fragment_count",
                "fetch_call_count",
                "fragment_copy_attempt_count",
                "unique_fragment_copy_count",
                "retry_fragment_copy_count",
                "remote_transfer_count",
                "local_transfer_count",
                "remote_fragment_fraction",
                "target_fanin_isf",
                "fragment_size_cv",
                "consumer_function_scan_count",
                "consumer_call_count",
                "consumer_result_binding_count",
                "unique_consumed_fragment_count",
                "orphan_fragment_count",
                "unresolved_fetch_count",
                "intermediate_lifetime",
            },
        )
        self.assertEqual(
            metric_ids_for_view("resources"),
            {
                "spill_operator_count",
                "statement_temp_written_blocks_max",
                "statement_temp_read_blocks_max",
                "statement_spill_count",
                "max_operator_temp_written_blocks",
                "external_sort_operator_count",
                "multi_batch_hash_operator_count",
                "consumer_temp_blocks_per_input_row",
            },
        )
        self.assertEqual(
            metric_ids_for_view("placement"),
            {
                "citus_task_count",
                "repartition_marker_count",
                "repartition_stage_count",
                "producer_statement_count",
                "potential_fragment_slot_count",
                "target_partition_count",
                "repartition_map_task_count_sum",
                "repartition_merge_task_count_sum",
                "repartition_final_task_count_sum",
                "distinct_worker_endpoint_count",
                "regional_rows_isf_normalized",
                "task_scan_rows_isf_normalized",
            },
        )
        self.assertIn("Actual Rows", comparison_plan_properties())
        self.assertIn("Actual Rows", coverage_plan_properties())
        self.assertNotIn("Plan Rows", coverage_plan_properties())
        self.assertIn(
            "Temp Written Blocks", plan_property_names_for_view("resources")
        )

    def test_regime_vector_excludes_raw_topology_counts_and_quality_gates(self) -> None:
        eligible = metric_ids_for_regime_vector()

        self.assertNotIn("citus_task_count", eligible)
        self.assertNotIn("distinct_worker_endpoint_count", eligible)
        self.assertNotIn("producer_statement_count", eligible)
        self.assertNotIn("fragment_copy_attempt_count", eligible)
        self.assertNotIn("task_plan_coverage_ratio", eligible)
        self.assertIn("remote_fragment_fraction", eligible)
        self.assertIn("target_fanin_isf", eligible)
        self.assertIn("intermediate_materialized_bytes_per_source_row", eligible)
        self.assertIn("consumer_temp_blocks_per_input_row", eligible)

    def test_every_metric_declares_a_supported_regime_role(self) -> None:
        supported_roles = {"eligible", "quality_gate", "context_only"}

        self.assertTrue(METRICS)
        self.assertTrue(all(item.regime_role in supported_roles for item in METRICS))

    def test_compact_evidence_is_bounded_but_keeps_count_and_digest(self) -> None:
        summary = evidence_reference_summary(
            (f"node:{index:03d}" for index in range(20)), OutputPolicy()
        )

        self.assertEqual(len(summary["evidence_refs"]), 8)
        self.assertEqual(summary["evidence_ref_count"], 20)
        self.assertTrue(summary["evidence_refs_truncated"])
        self.assertEqual(len(summary["evidence_refs_sha256"]), 64)

        items = collection_summary(range(10), OutputPolicy(detail_item_limit=2))
        self.assertEqual(items["items"], [0, 1])
        self.assertEqual(items["item_count"], 10)
        self.assertTrue(items["items_truncated"])


def repartition_stage_root(node_id: str, canonical_stage_id: str) -> dict:
    return {
        "id": node_id,
        "attributes": {
            "canonical_stage_id": canonical_stage_id,
            "properties": {
                "Distributed Query": {
                    "Job": {
                        "Dependent Jobs": [
                            {"Map Task Count": 64, "Merge Task Count": 12}
                        ],
                        "Task Count": 4,
                    }
                }
            },
        },
    }


if __name__ == "__main__":
    unittest.main()
