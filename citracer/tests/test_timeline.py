from __future__ import annotations

import unittest

from citracer.reconstruction.timeline import (
    async_execution_summary,
    build_stage_barriers,
    causal_display_interval,
    complete_stage_barriers,
    interval_from_execution_attributes,
)
from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle


class TimelineTest(unittest.TestCase):
    def test_trace_document_links_causal_timeline_parents(self) -> None:
        document = build_trace_document(trace_bundle())
        intervals = document["temporal_execution_view"]["wall_clock_intervals"]
        regional = next(item for item in intervals if item["kind"] == "regional_execution")
        tasks = [item for item in intervals if item["kind"] == "citus_task_execution"]

        self.assertEqual(regional["parent_interval_id"], "gac-query")
        self.assertTrue(tasks)
        self.assertTrue(
            all(item["parent_interval_id"] == regional["interval_id"] for item in tasks)
        )
        self.assertTrue(all("causal_display" in item for item in [regional, *tasks]))

    def test_causal_display_anchors_only_within_clock_uncertainty(self) -> None:
        parent = {
            "interval_id": "region:eu",
            "started_at_unix": 10.050,
            "finished_at_unix": 10.100,
            "clock_uncertainty_ms": 20.0,
        }
        child = {
            "interval_id": "task:eu",
            "started_at_unix": 10.010,
            "finished_at_unix": 10.015,
            "clock_uncertainty_ms": 25.0,
        }

        display = causal_display_interval(child, parent)

        self.assertEqual(display["status"], "anchored_within_uncertainty")
        self.assertAlmostEqual(display["started_at_unix"], 10.050)
        self.assertAlmostEqual(display["finished_at_unix"], 10.055)
        self.assertAlmostEqual(display["adjustment_ms"], 40.0)
        self.assertEqual(display["raw_started_at_unix"], 10.010)

    def test_causal_display_does_not_hide_clock_conflict(self) -> None:
        parent = {
            "interval_id": "region:eu",
            "started_at_unix": 10.050,
            "finished_at_unix": 10.100,
            "clock_uncertainty_ms": 2.0,
        }
        child = {
            "interval_id": "task:eu",
            "started_at_unix": 10.010,
            "finished_at_unix": 10.015,
            "clock_uncertainty_ms": 3.0,
        }

        display = causal_display_interval(child, parent)

        self.assertEqual(display["status"], "conflicts_with_parent_bounds")
        self.assertEqual(display["started_at_unix"], child["started_at_unix"])
        self.assertEqual(display["finished_at_unix"], child["finished_at_unix"])

    def test_upgrades_legacy_regional_concurrency_bound_name(self) -> None:
        temporal = {
            "timeline_id": "timeline:legacy",
            "wall_clock_intervals": [],
            "milestones": [],
            "async_execution": {
                "duration_evidence": {"minimum_concurrent_time_ms": 25.0}
            },
            "parallelism_layers": {
                "gac_to_regions": {"minimum_concurrent_time_ms": 25.0}
            },
        }

        changed = complete_stage_barriers(temporal, {})

        self.assertTrue(changed)
        self.assertEqual(
            temporal["async_execution"]["duration_evidence"][
                "regional_concurrency_excess_lower_bound_ms"
            ],
            25.0,
        )
        self.assertNotIn(
            "minimum_concurrent_time_ms",
            temporal["parallelism_layers"]["gac_to_regions"],
        )

    def test_builds_repartition_stage_milestones_and_barrier_relations(self) -> None:
        graph = {
            "nodes": [
                {
                    "id": "set:a",
                    "kind": "intermediate_result",
                    "attributes": {
                        "region": "eu",
                        "producer_timing": {"finished_at_unix": 12.2},
                    },
                },
                {
                    "id": "set:b",
                    "kind": "intermediate_result",
                    "attributes": {
                        "region": "eu",
                        "producer_timing": {"finished_at_unix": 12.5},
                    },
                },
                {
                    "id": "fragment:a",
                    "kind": "produced_fragment",
                    "attributes": {
                        "region": "eu",
                        "producer_timing": {"finished_at_unix": 10.2},
                    },
                },
                {
                    "id": "fragment:b",
                    "kind": "produced_fragment",
                    "attributes": {
                        "region": "eu",
                        "producer_timing": {"finished_at_unix": 10.5},
                    },
                },
                {
                    "id": "attempt:a",
                    "kind": "transfer_attempt",
                    "attributes": {
                        "region": "eu",
                        "produced_fragment_id": "fragment:a",
                        "timing": {
                            "started_at_unix": 10.3,
                            "finished_at_unix": 11.0,
                        },
                    },
                },
                {
                    "id": "attempt:b",
                    "kind": "transfer_attempt",
                    "attributes": {
                        "region": "eu",
                        "produced_fragment_id": "fragment:b",
                        "timing": {
                            "started_at_unix": 10.4,
                            "finished_at_unix": 11.2,
                        },
                    },
                },
                {
                    "id": "read:a",
                    "kind": "consumer_read",
                    "attributes": {
                        "region": "eu",
                        "timing": {
                            "started_at_unix": 11.3,
                            "finished_at_unix": 11.8,
                        },
                    },
                },
            ],
            "target_partitions": [
                {
                    "target_partition_id": "target:3",
                    "region": "eu",
                    "inputs": [
                        {
                            "fragment_count": 1,
                            "transfer_attempt_ids": ["attempt:a"],
                        },
                        {
                            "fragment_count": 1,
                            "transfer_attempt_ids": ["attempt:b"],
                        },
                    ],
                }
            ],
        }
        execution_intervals = {
            "regional:eu": {
                "kind": "regional_execution",
                "region": "eu",
                "finished_at_unix": 12.0,
            }
        }

        barriers = build_stage_barriers(graph, execution_intervals)

        region = barriers["regions"][0]
        milestones = {
            item["kind"]: item for item in region["milestones"]
        }
        self.assertEqual(
            milestones["first_fragment_available_bound"]["at_unix"], 10.2
        )
        self.assertEqual(milestones["last_transfer_finished"]["at_unix"], 11.2)
        self.assertEqual(
            milestones["first_target_partition_ready"]["at_unix"], 11.2
        )
        self.assertEqual(
            region["producer_to_transfer"]["status"], "pipelining_observed"
        )
        self.assertEqual(
            region["producer_to_consumer"]["status"], "barrier_observed"
        )
        self.assertEqual(
            region["transfer_to_consumer"]["status"], "barrier_observed"
        )
        self.assertEqual(region["target_readiness"]["spread_ms"], 0.0)
        self.assertAlmostEqual(
            region["phase_durations_ms"]["producer_completion_spread"], 300.0
        )
        self.assertAlmostEqual(
            region["phase_durations_ms"]["transfer_wall_span"], 900.0
        )

    def test_builds_shared_timeline_and_detects_parallel_worker_tasks(self) -> None:
        timeline = build_trace_document(trace_bundle())["temporal_execution_view"]
        task_intervals = [
            item
            for item in timeline["wall_clock_intervals"]
            if item["kind"] == "citus_task_execution"
        ]

        self.assertEqual(len(task_intervals), 2)
        self.assertEqual(
            timeline["concurrency"]["worker_tasks"]["max_observed_concurrency"],
            2,
        )
        self.assertEqual(timeline["concurrency"]["worker_tasks"]["overlap_count"], 1)
        worker_concurrency = timeline["concurrency"]["worker_tasks"]
        self.assertGreater(worker_concurrency["average_concurrency"], 1.0)
        self.assertGreater(worker_concurrency["overlapped_busy_ms"], 0.0)
        self.assertEqual(worker_concurrency["idle_gap_count"], 0)
        self.assertGreaterEqual(
            worker_concurrency["max_possible_concurrency"],
            worker_concurrency["max_definite_concurrency"],
        )
        self.assertEqual(timeline["coverage"]["regional_wall_clock"]["observed"], 1)
        self.assertEqual(timeline["coverage"]["worker_wall_clock"]["observed"], 2)
        self.assertGreater(len(timeline["operator_timings"]), 0)
        critical = timeline["critical_path"]
        self.assertEqual(critical["status"], "partial")
        self.assertEqual(critical["path_interval_ids"][0], "gac-query")
        self.assertEqual(len(critical["path_task_node_ids"]), 1)
        self.assertTrue(any(item["slack_lower_ms"] > 0 for item in critical["slack"]))
        layers = timeline["parallelism_layers"]
        self.assertEqual(
            layers["regional_coordinator_to_tasks"]["by_region"][0][
                "max_observed_concurrency"
            ],
            2,
        )
        self.assertEqual(
            layers["postgresql_parallel_query_inside_task"]["status"],
            "not_observed",
        )

    def test_operator_times_are_not_reported_as_exclusive_costs(self) -> None:
        timeline = build_trace_document(trace_bundle())["temporal_execution_view"]

        self.assertTrue(
            all(
                item["time_basis"] == "node_local_inclusive_average_per_loop"
                for item in timeline["operator_timings"]
            )
        )
        self.assertTrue(
            all(
                "must not be summed" in item["interpretation"]
                for item in timeline["operator_timings"]
            )
        )

    def test_duration_bound_distinguishes_eligibility_from_concurrency(self) -> None:
        nodes = {
            "scan-a": {
                "kind": "gac_operator",
                "attributes": {
                    "properties": {
                        "Node Type": "Foreign Scan",
                        "Async Capable": True,
                    }
                },
            },
            "eu-execution": {
                "kind": "regional_execution",
                "attributes": {"region": "eu", "duration_ms": 450.0},
            },
            "us-execution": {
                "kind": "regional_execution",
                "attributes": {"region": "us", "duration_ms": 350.0},
            },
        }
        intervals = [
            {
                "interval_id": "gac-query",
                "kind": "gac_query",
                "started_at_unix": 10.0,
                "finished_at_unix": 10.6,
                "duration_ms": 600.0,
            },
            {
                "interval_id": "eu",
                "kind": "regional_execution",
                "region": "eu",
                "started_at_unix": 10.05,
                "finished_at_unix": 10.5,
                "duration_ms": 450.0,
                "clock_uncertainty_ms": 10.0,
            },
            {
                "interval_id": "us",
                "kind": "regional_execution",
                "region": "us",
                "started_at_unix": 10.2,
                "finished_at_unix": 10.55,
                "duration_ms": 350.0,
                "clock_uncertainty_ms": 10.0,
            },
        ]

        summary = async_execution_summary(nodes, intervals, {})

        self.assertEqual(summary["planner_async_capable_count"], 1)
        self.assertEqual(
            summary["duration_evidence"]["status"],
            "concurrency_required_by_duration_bounds",
        )
        self.assertEqual(
            summary["duration_evidence"]["regional_concurrency_excess_lower_bound_ms"],
            200.0,
        )
        self.assertEqual(summary["confirmed_cross_region_overlap_count"], 1)

    def test_clock_overlap_is_independent_of_duration_sum_bound(self) -> None:
        nodes = {
            "eu": {
                "kind": "regional_execution",
                "attributes": {"region": "eu", "duration_ms": 300.0},
            },
            "us": {
                "kind": "regional_execution",
                "attributes": {"region": "us", "duration_ms": 300.0},
            },
        }
        intervals = [
            {
                "interval_id": "gac-query",
                "kind": "gac_query",
                "started_at_unix": 10.0,
                "finished_at_unix": 10.8,
                "duration_ms": 800.0,
            },
            {
                "interval_id": "eu",
                "kind": "regional_execution",
                "region": "eu",
                "started_at_unix": 10.1,
                "finished_at_unix": 10.4,
                "duration_ms": 300.0,
                "clock_uncertainty_ms": 1.0,
            },
            {
                "interval_id": "us",
                "kind": "regional_execution",
                "region": "us",
                "started_at_unix": 10.2,
                "finished_at_unix": 10.5,
                "duration_ms": 300.0,
                "clock_uncertainty_ms": 1.0,
            },
        ]

        summary = async_execution_summary(nodes, intervals, {})

        self.assertEqual(summary["clock_aligned_cross_region_overlap_count"], 1)
        self.assertEqual(summary["confirmed_cross_region_overlap_count"], 1)
        self.assertEqual(
            summary["duration_evidence"]["status"],
            "not_demonstrated_by_duration_bounds",
        )

    def test_cursor_log_completion_is_not_used_as_result_return_time(self) -> None:
        interval = interval_from_execution_attributes(
            interval_id="eu",
            kind="regional_execution",
            label="EU",
            layer="regional",
            region="eu",
            host="eu-coord",
            attributes={
                "source_remote_sql": "DECLARE c1 CURSOR FOR SELECT 1",
                "normalized_started_at_unix": 10.0,
                "normalized_finished_at_unix": 11.0,
                "activity_interval": {
                    "query_started_at_unix": 10.2,
                    "last_seen_at_unix": 10.5,
                },
                "clock_alignment": {
                    "status": "available",
                    "clock_correction_ms": 0.0,
                    "uncertainty_ms": 2.0,
                },
            },
            completion_semantics="ignored for cursor",
        )

        self.assertIsNotNone(interval)
        assert interval is not None
        self.assertEqual(interval["started_at_unix"], 10.2)
        self.assertEqual(interval["finished_at_unix"], 10.5)
        self.assertEqual(interval["precision"], "aligned_sampled_lower_bound")

    def test_reports_postgresql_parallel_workers_inside_a_bound_task(self) -> None:
        bundle = trace_bundle()
        worker_root = bundle["worker_actual_plans"][0]["plan"]["Plan"]
        original_child = worker_root["Plans"][0]
        worker_root["Plans"] = [
            {
                "Node Type": "Gather",
                "Workers Planned": 2,
                "Workers Launched": 1,
                "Actual Rows": original_child["Actual Rows"],
                "Actual Total Time": original_child["Actual Total Time"],
                "Plans": [original_child],
            }
        ]

        task_parallelism = build_trace_document(bundle)["temporal_execution_view"][
            "parallelism_layers"
        ]["postgresql_parallel_query_inside_task"]

        self.assertEqual(task_parallelism["status"], "observed")
        self.assertEqual(task_parallelism["gather_node_count"], 1)
        self.assertEqual(task_parallelism["workers_planned_total"], 2)
        self.assertEqual(task_parallelism["workers_launched_total"], 1)
        self.assertEqual(task_parallelism["temporal_resolution"], "plan_evidence_only")


if __name__ == "__main__":
    unittest.main()
