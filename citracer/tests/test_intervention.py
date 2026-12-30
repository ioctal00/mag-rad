from __future__ import annotations

import unittest

from citracer.trace.document import build_trace_document
from citracer.core.evidence import OutputPolicy
from citracer.comparison.intervention import build_intervention_record, compare_distributed_stages
from citracer.core.model import TraceContractError
from tests.fixtures import trace_bundle


def manifest(status: str = "equivalent") -> dict[str, object]:
    return {
        "logical_question_id": "tenant-count",
        "action_id": "regional-aggregation",
        "intervention_id": "tenant-count-step-1",
        "declared_at": "2026-08-14T09:00:00Z",
        "action": {
            "description": "Move partial aggregation to the region",
            "declared_type": "sql_rewrite",
            "target": {"scope": "query", "component": "gac_sql"},
            "scope": "query",
            "change": {"name": "sql_text", "before": "before.sql", "after": "after.sql"},
            "expected_effect": "move partial aggregation to regional coordinators",
            "rollback_required": True,
            "rollback": {"status": "verified", "command": "restore before.sql"},
        },
        "result_equivalence": {
            "status": status,
            "rule": "multiset_sha256",
            "before_signature": "abc",
            "after_signature": "abc" if status == "equivalent" else "def",
        },
    }


class InterventionRecordTest(unittest.TestCase):
    def test_distributed_stage_diff_uses_unique_semantic_fallback(self) -> None:
        before = distributed_stage_document(
            materialized_bytes=1024,
            producer_wall_ms=800,
            producer_peak=2,
            source_fragment_count=2,
        )
        after = distributed_stage_document(
            materialized_bytes=512,
            producer_wall_ms=600,
            producer_peak=3,
            source_fragment_count=2,
        )
        after_stage = after["distributed_stage_view"]["stages"][0]
        after_stage["comparison_key"] = (
            "region:eu/kind:repartition_join/ordinal:2/level:1"
        )

        value = compare_distributed_stages(before, after)

        self.assertEqual(value["matched_stage_count"], 1)
        self.assertEqual(value["semantic_stage_match_count"], 1)
        self.assertEqual(value["added_stage_keys"], [])
        self.assertEqual(value["removed_stage_keys"], [])
        match = value["matched_stages"][0]
        self.assertEqual(match["alignment"], "semantic_stage")
        self.assertNotEqual(
            match["before_comparison_key"], match["after_comparison_key"]
        )

    def test_distributed_stage_diff_preserves_scope_and_phase_identity(self) -> None:
        before = distributed_stage_document(
            materialized_bytes=1024,
            producer_wall_ms=800,
            producer_peak=2,
            source_fragment_count=2,
        )
        after = distributed_stage_document(
            materialized_bytes=256,
            producer_wall_ms=500,
            producer_peak=4,
            source_fragment_count=3,
        )

        value = compare_distributed_stages(before, after)

        self.assertEqual(value["matched_stage_count"], 1)
        stage = value["matched_stages"][0]
        stage_bytes = next(
            item for item in stage["stage_metric_deltas"]
            if item["property"] == "materialized_intermediate_bytes"
        )
        self.assertEqual(stage_bytes["unit"], "bytes")
        self.assertEqual(stage_bytes["scope"], "regional_stage")
        self.assertEqual(stage_bytes["delta"], -768.0)
        pipeline = stage["worker_pipeline_diff"]["matched_pipelines"][0]
        producer = next(
            item for item in pipeline["phase_diffs"]
            if item["phase_kind"] == "partition_producer"
        )
        peak = next(
            item for item in producer["metric_deltas"]
            if item["property"] == "peak_concurrency"
        )
        self.assertEqual(peak["unit"], "concurrent_statements")
        self.assertEqual(peak["scope"], "worker_phase:partition_producer")
        self.assertEqual(peak["delta"], 2.0)
        channel = stage["exchange_channel_diff"]["matched_channels"][0]
        fragments = next(
            item
            for item in channel["metric_deltas"]
            if item["property"] == "source_fragment_count"
        )
        self.assertEqual(fragments["delta"], 1.0)
        self.assertEqual(fragments["scope"], "partition_exchange_channel")
        self.assertIn("not converted into per-worker", value["interpretation"])

    def test_builds_accepted_record_with_runtime_and_domain_deltas(self) -> None:
        before_bundle = trace_bundle(task_rows=(180, 20))
        after_bundle = trace_bundle(task_rows=(90, 10))
        after_bundle["trace_token"] = "trace-b"
        after_bundle["gac_plan"]["Plan"]["Actual Total Time"] = 12.5
        after_bundle["regional_plans"][0]["application_name"] = "trace-b-eu"
        before = build_trace_document(before_bundle)
        after = build_trace_document(after_bundle)

        record = build_intervention_record(before, after, manifest())

        self.assertEqual(record["record_status"], "accepted")
        self.assertEqual(record["runtime_outcome"]["direction"], "faster")
        self.assertAlmostEqual(record["runtime_outcome"]["log2_gain"], 1.0)
        self.assertEqual(
            len(record["structured_diff"]["regime"]["domain_deltas"]), 6
        )
        self.assertEqual(record["action"]["declared_type"], "sql_rewrite")
        self.assertEqual(record["episode"]["validation_status"], "accepted")
        self.assertIn(
            "operator_alignment", record["structured_diff"]["structural"]
        )
        self.assertIn("temporal", record["structured_diff"])
        temporal = record["structured_diff"]["temporal"]
        self.assertEqual(temporal["before"]["task_intervals_observed"], 2)
        self.assertEqual(temporal["after"]["task_intervals_observed"], 2)
        self.assertIn("distributed_execution_span_lower_estimate_ms", temporal["before"])
        self.assertIn("distributed_execution_span_upper_estimate_ms", temporal["after"])
        self.assertIn("completion_chain_change", temporal)
        alignment = record["structured_diff"]["structural"]["operator_alignment"]
        self.assertGreater(
            alignment["summary"]["identity_exact_match_count"]
            + alignment["summary"]["path_exact_match_count"],
            0,
        )
        self.assertIn("data_flow", record["structured_diff"])
        self.assertIn("placement", record["structured_diff"])
        self.assertIn("resources", record["structured_diff"])
        self.assertIn("outcome_context", record["structured_diff"])
        placement = record["structured_diff"]["placement"]["task_placement_diff"]
        self.assertEqual(placement["summary"]["matched_task_identity_count"], 2)
        self.assertEqual(placement["summary"]["moved_task_count"], 0)

    def test_reports_task_movement_for_stable_task_identity(self) -> None:
        before = build_trace_document(trace_bundle())
        after_bundle = trace_bundle()
        after_bundle["trace_token"] = "trace-moved"
        after_bundle["regional_plans"][0]["application_name"] = "trace-moved-eu"
        first_task = after_bundle["regional_plans"][0]["plan"]["Plan"][
            "Distributed Query"
        ]["Job"]["Tasks"][0]
        first_task["Node"] = "host=10.0.0.9 port=5432 dbname=app"
        after_bundle["worker_actual_plans"][0]["worker_endpoint"] = "10.0.0.9"
        after_bundle["worker_actual_plans"][0]["worker_host"] = "eu-worker-9"
        after = build_trace_document(after_bundle)

        record = build_intervention_record(before, after, manifest())
        placement = record["structured_diff"]["placement"]["task_placement_diff"]

        self.assertEqual(placement["summary"]["matched_task_identity_count"], 2)
        self.assertEqual(placement["summary"]["moved_task_count"], 1)
        self.assertEqual(placement["moved_tasks"][0]["before_worker"], "10.0.0.1")
        self.assertEqual(placement["moved_tasks"][0]["after_worker"], "10.0.0.9")
        self.assertFalse(record["interpretation"]["causal_attribution"] == "claimed")

    def test_compact_diff_bounds_repeated_details_and_keeps_full_counts(self) -> None:
        before = build_trace_document(trace_bundle())
        after_bundle = trace_bundle()
        after_bundle["trace_token"] = "trace-limited"
        after_bundle["regional_plans"][0]["application_name"] = "trace-limited-eu"
        after_bundle["gac_plan"]["Plan"]["Plans"].append(
            {"Node Type": "Result", "Actual Rows": 1, "Actual Total Time": 0.1}
        )
        after = build_trace_document(after_bundle)

        record = build_intervention_record(
            before,
            after,
            manifest(),
            output_policy=OutputPolicy(detail_item_limit=1),
        )
        full_record = build_intervention_record(
            before,
            after,
            manifest(),
            output_policy=OutputPolicy.for_detail_level("full"),
        )
        alignment = record["structured_diff"]["structural"]["operator_alignment"]

        self.assertLessEqual(len(alignment["added_operators"]), 1)
        self.assertEqual(
            alignment["added_operators_count"],
            alignment["summary"]["added_operator_count"],
        )
        self.assertEqual(len(alignment["added_operators_sha256"]), 64)
        self.assertEqual(
            alignment["added_operators_truncated"],
            alignment["added_operators_count"] > 1,
        )
        self.assertEqual(record["record_id"], full_record["record_id"])

    def test_non_equivalent_result_is_retained_but_not_accepted(self) -> None:
        before = build_trace_document(trace_bundle())
        after_bundle = trace_bundle()
        after_bundle["trace_token"] = "trace-c"
        after_bundle["regional_plans"][0]["application_name"] = "trace-c-eu"
        after = build_trace_document(after_bundle)

        record = build_intervention_record(before, after, manifest("not_equivalent"))

        self.assertEqual(record["record_status"], "retained_for_audit")
        self.assertEqual(record["result_equivalence"]["status"], "not_equivalent")

    def test_incomplete_trace_is_not_accepted_as_reusable_experience(self) -> None:
        before = build_trace_document(trace_bundle())
        after_bundle = trace_bundle()
        after_bundle["trace_token"] = "trace-partial"
        after_bundle["regional_plans"][0]["application_name"] = "trace-partial-eu"
        after_bundle["worker_actual_plans"].pop()
        after = build_trace_document(after_bundle)

        record = build_intervention_record(before, after, manifest())

        self.assertEqual(record["record_status"], "retained_for_audit")
        self.assertIn("after_trace_incomplete", record["episode"]["acceptance_reasons"])

    def test_rejects_equivalent_status_with_conflicting_signatures(self) -> None:
        before = build_trace_document(trace_bundle())
        after = build_trace_document(trace_bundle())
        value = manifest()
        value["result_equivalence"]["after_signature"] = "different"

        with self.assertRaisesRegex(TraceContractError, "different result signatures"):
            build_intervention_record(before, after, value)


def distributed_stage_document(
    *,
    materialized_bytes: int,
    producer_wall_ms: int,
    producer_peak: int,
    source_fragment_count: int,
) -> dict[str, object]:
    comparison_key = "region:eu/kind:repartition_join/ordinal:0/level:1"
    pipeline_key = "region:eu/worker:eu-worker-1"
    return {
        "distributed_stage_view": {
            "schema_version": "citracer-distributed-stage-view-v2",
            "stages": [
                {
                    "stage_id": "stage-before-or-after",
                    "comparison_key": comparison_key,
                    "region": "eu",
                    "kind": "repartition_join",
                    "observed_worker_execution_count": 3,
                    "data_movement": {
                        "materialized_intermediate_result": {
                            "value": materialized_bytes,
                            "unit": "bytes",
                            "scope": "regional_stage",
                        }
                    },
                    "phases": [
                        {
                            "kind": "partition_exchange",
                            "exchange_channels": [
                                {
                                    "channel_id": "trace-local-channel",
                                    "comparison_key": (
                                        "input:events/destination:0/target:eu-worker-1"
                                    ),
                                    "source_partition_count": source_fragment_count,
                                    "consumer_execution_node_ids": ["join-exec"],
                                    "reader_operator_node_ids": ["reader"],
                                    "artifact_lifecycle": {
                                        "target_local_replicas": {
                                            "transfer_batch_ids": ["batch-1"],
                                            "fetch_event_count": source_fragment_count,
                                        }
                                    },
                                }
                            ],
                        }
                    ],
                    "worker_pipelines": [
                        {
                            "worker_pipeline_id": "pipeline-before-or-after",
                            "comparison_key": pipeline_key,
                            "execution_count": 3,
                            "backend_session_count": 2,
                            "timing": {
                                "wall_span_ms": producer_wall_ms + 200,
                                "summed_execution_ms": producer_wall_ms + 350,
                                "peak_concurrency": producer_peak,
                            },
                            "phases": [
                                {
                                    "kind": "partition_producer",
                                    "execution_count": 2,
                                    "timing": {
                                        "wall_span_ms": producer_wall_ms,
                                        "summed_execution_ms": producer_wall_ms + 100,
                                        "peak_concurrency": producer_peak,
                                    },
                                    "output": {"actual_rows_sum": 500},
                                },
                                {
                                    "kind": "partition_consumer",
                                    "execution_count": 1,
                                    "timing": {
                                        "wall_span_ms": 200,
                                        "summed_execution_ms": 200,
                                        "peak_concurrency": 1,
                                    },
                                    "output": {"actual_rows_sum": 40},
                                },
                            ],
                        }
                    ],
                }
            ],
        }
    }


if __name__ == "__main__":
    unittest.main()
