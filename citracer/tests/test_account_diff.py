from __future__ import annotations

import unittest
from copy import deepcopy

from citracer.analysis.accounting import build_execution_account
from citracer.comparison.account_diff import (
    build_account_diff,
    build_episode_account_diff,
    fdw_batching_change,
)
from citracer.comparison.episode import build_execution_episode
from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle


class AccountDiffTest(unittest.TestCase):
    def test_diff_compares_compatible_ledger_values(self) -> None:
        before = account("trace-before", (100, 100), 25.0)
        after = account("trace-after", (200, 200), 40.0)
        after["ledgers"]["wall_clock"]["end_to_end_ms"]["value"] = 40.0

        result = build_account_diff(before, after)

        wall_change = next(
            item
            for item in result["ledgers"]["wall_clock"]["changes"]
            if item["path"] == "end_to_end_ms"
        )
        self.assertEqual(wall_change["unit"], "milliseconds")
        self.assertEqual(wall_change["absolute_delta"], 15.0)
        self.assertEqual(wall_change["direction"], "increased")
        self.assertEqual(wall_change["before_coverage_status"], "complete")
        self.assertEqual(result["interpretation"]["causal_attribution"], "not_claimed")

    def test_workbench_keeps_fixed_sections_and_unchanged_measurements(self) -> None:
        before = account("trace-before", (100, 100), 25.0)
        after = account("trace-after", (100, 100), 25.0)

        result = build_account_diff(before, after)
        workbench = result["workbench"]

        self.assertEqual(workbench["schema"], "citracer-diff-workbench-v1")
        self.assertEqual(
            workbench["section_order"],
            [
                "mechanisms",
                "boundaries",
                "materialization",
                "distribution",
                "coordinators",
                "outcome",
                "elapsed_occupancy",
            ],
        )
        outcome = workbench["sections"]["outcome"]["measurements"]
        runtime = next(item for item in outcome if item["path"] == "end_to_end_ms")
        self.assertEqual(runtime["status"], "unchanged")
        self.assertEqual(runtime["before"], runtime["after"])
        self.assertEqual(runtime["display_name"], "End-to-end runtime")
        self.assertEqual(runtime["comparison_status"], "comparable")

        elapsed_names = {
            item["path"]: item["display_name"]
            for item in workbench["sections"]["elapsed_occupancy"]["measurements"]
        }
        self.assertEqual(
            elapsed_names["scopes.regional.summed_statement_elapsed_ms"],
            "Regional summed statement elapsed",
        )
        self.assertEqual(
            elapsed_names["scopes.worker_tasks.summed_statement_elapsed_ms"],
            "Worker-task summed statement elapsed",
        )

        headline = {item["headline_id"]: item for item in workbench["headline"]}
        self.assertEqual(
            list(headline),
            [
                "region_to_gac_bytes",
                "temp_writes",
                "distribution_shift",
                "runtime",
            ],
        )
        self.assertEqual(headline["runtime"]["before"], 25.0)
        self.assertEqual(headline["runtime"]["after"], 25.0)
        self.assertEqual(
            headline["region_to_gac_bytes"]["status"], "unavailable"
        )
        self.assertNotIn("before", headline["region_to_gac_bytes"])
        self.assertIn(
            headline["distribution_shift"]["status"], {"changed", "unchanged"}
        )
        self.assertEqual(
            headline["temp_writes"]["detail"],
            "No statement-root temp writes observed in either execution",
        )

        matrix_rows = [
            *workbench["sections"]["outcome"]["measurements"],
            *workbench["sections"]["elapsed_occupancy"]["measurements"],
            *workbench["sections"]["materialization"]["measurements"],
        ]
        for section_name in ("boundaries", "coordinators"):
            for scope in workbench["sections"][section_name]["scopes"]:
                matrix_rows.extend(scope["measurements"])
        self.assertTrue(matrix_rows)
        self.assertTrue(all(item["slot_id"] for item in matrix_rows))
        self.assertTrue(
            all(item.get("metric_definition_id") for item in matrix_rows)
        )
        self.assertEqual(
            {item["status"] for item in matrix_rows},
            {"unchanged"},
        )
        self.assertEqual(
            workbench["summary"]["measurement_slot_count"], len(matrix_rows)
        )
        self.assertEqual(
            workbench["summary"]["changed_measurement_slot_count"], 0
        )

    def test_workbench_headline_uses_typed_region_to_gac_bytes_when_observed(
        self,
    ) -> None:
        result = build_account_diff(
            fdw_batch_account("trace-before", fetch_size=100, batches=10),
            fdw_batch_account("trace-after", fetch_size=1000, batches=1),
        )

        headline = {
            item["headline_id"]: item for item in result["workbench"]["headline"]
        }
        self.assertEqual(headline["region_to_gac_bytes"]["before"], 1000)
        self.assertEqual(headline["region_to_gac_bytes"]["after"], 1000)
        self.assertEqual(headline["region_to_gac_bytes"]["unit"], "bytes")
        self.assertEqual(headline["region_to_gac_bytes"]["status"], "unchanged")
        self.assertEqual(
            headline["region_to_gac_bytes"]["label"],
            "Region → GAC stream bytes",
        )
        boundary_scope = next(
            scope
            for scope in result["workbench"]["sections"]["boundaries"]["scopes"]
            if scope["boundary_kind"] == "region_to_gac"
        )
        stream_bytes = next(
            item
            for item in boundary_scope["measurements"]
            if item["path"] == "dimensions.bytes"
        )
        self.assertEqual(stream_bytes["display_name"], "Application-stream bytes")

    def test_workbench_temp_headline_prefers_changed_global_statement_root(self) -> None:
        before = account("trace-before", (100, 100), 25.0)
        after = account("trace-after", (100, 100), 25.0)
        before["ledgers"]["materialization"]["values"][
            "statement_temp_written_blocks_max"
        ]["value"] = 1290
        after["ledgers"]["materialization"]["values"][
            "statement_temp_written_blocks_max"
        ]["value"] = 0

        headline = {
            item["headline_id"]: item
            for item in build_account_diff(before, after)["workbench"]["headline"]
        }

        self.assertEqual(headline["temp_writes"]["before"], 1290)
        self.assertEqual(headline["temp_writes"]["after"], 0)
        self.assertEqual(headline["temp_writes"]["status"], "changed")
        self.assertIn("all captured statement roots", headline["temp_writes"]["detail"])

    def test_workbench_distribution_headline_reports_workload_not_duration_noise(
        self,
    ) -> None:
        unchanged_workload = build_account_diff(
            account("trace-before", (100, 100), 25.0),
            account("trace-after", (100, 100), 40.0),
        )["workbench"]
        unchanged_headline = next(
            item
            for item in unchanged_workload["headline"]
            if item["headline_id"] == "distribution_shift"
        )
        self.assertEqual(unchanged_headline["status"], "unchanged")
        self.assertEqual(unchanged_headline["value"], 0.0)
        self.assertNotIn("duration", unchanged_headline["detail"])

        shifted_workload = build_account_diff(
            account("trace-before", (100, 100), 25.0),
            account("trace-after", (0, 200), 40.0),
        )["workbench"]
        shifted_headline = next(
            item
            for item in shifted_workload["headline"]
            if item["headline_id"] == "distribution_shift"
        )
        self.assertEqual(shifted_headline["status"], "changed")
        self.assertEqual(shifted_headline["value"], 0.5)
        self.assertIn("input rows", shifted_headline["detail"])

    def test_workbench_surfaces_scopes_that_exist_on_only_one_side(self) -> None:
        before = account("trace-before", (100, 100), 25.0)
        after = account("trace-after", (100, 100), 25.0)
        after_boundaries = after["ledgers"]["dataflow"]["typed_boundaries"][
            "records"
        ]
        after["ledgers"]["dataflow"]["typed_boundaries"]["records"] = [
            item
            for item in after_boundaries
            if item["boundary_kind"] != "region_to_gac"
        ]
        after["ledgers"]["coordinators"]["by_region"].pop("eu")
        after["ledgers"]["distribution"]["comparison_groups"] = [
            item
            for item in after["ledgers"]["distribution"]["comparison_groups"]
            if item["comparison_id"] != "workers:eu"
        ]

        workbench = build_account_diff(before, after)["workbench"]

        removed_boundary = next(
            item
            for item in workbench["sections"]["boundaries"]["scopes"]
            if item.get("availability") == "only_before"
        )
        self.assertTrue(removed_boundary["measurements"])
        self.assertTrue(
            all(
                item["status"] == "only_before"
                for item in removed_boundary["measurements"]
            )
        )
        removed_region = next(
            item
            for item in workbench["sections"]["coordinators"]["scopes"]
            if item.get("scope_id") == "region:eu"
        )
        self.assertEqual(removed_region["availability"], "only_before")
        self.assertTrue(removed_region["measurements"])
        self.assertEqual(
            workbench["sections"]["distribution"]["only_before"][0][
                "comparison_id"
            ],
            "workers:eu",
        )

    def test_summary_counts_removed_boundary_mechanism(self) -> None:
        before = account("trace-before", (100, 100), 25.0)
        after = account("trace-after", (100, 100), 25.0)
        records = after["ledgers"]["dataflow"]["typed_boundaries"]["records"]
        after["ledgers"]["dataflow"]["typed_boundaries"]["records"] = [
            item
            for item in records
            if item["boundary_kind"] != "worker_to_region"
        ]

        result = build_account_diff(before, after)

        self.assertEqual(result["summary"]["changed_boundary_mechanism_count"], 1)

    def test_workbench_preserves_missing_peer_without_converting_it_to_zero(self) -> None:
        before = account("trace-before", (100, 100), 25.0)
        after = account("trace-after", (100, 100), 25.0)
        before["ledgers"]["materialization"]["values"]["custom_direct_bytes"] = {
            "value": 128,
            "unit": "bytes",
            "measurement_kind": "direct",
            "availability": "observed",
        }

        result = build_account_diff(before, after)
        rows = result["workbench"]["sections"]["materialization"]["measurements"]
        row = next(item for item in rows if item["path"] == "values.custom_direct_bytes")
        self.assertEqual(row["status"], "only_before")
        self.assertEqual(row["before"], 128)
        self.assertIsNone(row["after"])

    def test_missing_value_is_not_reported_as_zero(self) -> None:
        before = account("trace-before", (100, 100), 25.0)
        after = account("trace-after", (100, 100), 25.0)
        before["ledgers"]["dataflow"]["values"]["direct_bytes"] = {
            "value": 100,
            "unit": "bytes",
            "measurement_kind": "observed",
            "availability": "observed",
        }

        result = build_account_diff(before, after)

        self.assertIn(
            "values.direct_bytes",
            result["ledgers"]["dataflow"]["only_before"],
        )
        self.assertFalse(
            any(
                item["path"] == "values.direct_bytes"
                for item in result["ledgers"]["dataflow"]["changes"]
            )
        )

    def test_different_measurement_kinds_are_not_compared(self) -> None:
        before = account("trace-before", (100, 100), 25.0)
        after = account("trace-after", (100, 100), 25.0)
        path = "worker_to_region_task_payload_bytes"
        after["ledgers"]["dataflow"]["values"][path][
            "measurement_kind"
        ] = "proxy"

        result = build_account_diff(before, after)

        mismatch = next(
            item
            for item in result["ledgers"]["dataflow"]["not_comparable"]
            if item["path"] == f"values.{path}"
        )
        self.assertEqual(mismatch["reason"], "measurement_semantics_changed")
        self.assertIn("measurement_kind", mismatch["changed_fields"])

    def test_same_unit_and_kind_with_different_definitions_are_not_compared(
        self,
    ) -> None:
        before = account("trace-before", (100, 100), 25.0)
        after = account("trace-after", (100, 100), 25.0)
        path = "worker_to_region_task_payload_bytes"
        after_value = after["ledgers"]["dataflow"]["values"][path]
        after_value["value"] = float(after_value["value"]) * 2
        after_value["metric_definition_id"] = (
            "fdw.application_stream_received_bytes.v1"
        )

        result = build_account_diff(before, after)

        mismatch = next(
            item
            for item in result["ledgers"]["dataflow"]["not_comparable"]
            if item["path"] == f"values.{path}"
        )
        self.assertEqual(mismatch["reason"], "measurement_semantics_changed")
        self.assertIn("metric_definition_id", mismatch["changed_fields"])
        self.assertFalse(
            any(
                item["path"] == f"values.{path}"
                for item in result["ledgers"]["dataflow"]["changes"]
            )
        )

    def test_coverage_change_is_reported_without_normal_ratio(self) -> None:
        before = account("trace-before", (100, 100), 25.0)
        after = account("trace-after", (100, 100), 25.0)
        path = "worker_to_region_task_payload_bytes"
        before_value = before["ledgers"]["dataflow"]["values"][path]
        after_value = after["ledgers"]["dataflow"]["values"][path]
        before_value["coverage_status"] = "partial"
        before_value["value"] = 800
        after_value["value"] = 1600

        result = build_account_diff(before, after)

        change = next(
            item
            for item in result["ledgers"]["dataflow"]["changes"]
            if item["path"] == f"values.{path}"
        )
        self.assertEqual(change["comparison_status"], "coverage_changed")
        self.assertNotIn("ratio_after_to_before", change)
        self.assertNotIn("log2_ratio", change)

    def test_partial_values_have_bounded_change_without_normal_ratio(self) -> None:
        before = account("trace-before", (100, 100), 25.0)
        after = account("trace-after", (100, 100), 25.0)
        path = "worker_to_region_task_payload_bytes"
        before_value = before["ledgers"]["dataflow"]["values"][path]
        after_value = after["ledgers"]["dataflow"]["values"][path]
        before_value["coverage_status"] = "partial"
        after_value["coverage_status"] = "partial"
        before_value["value"] = 800
        after_value["value"] = 1200

        result = build_account_diff(before, after)

        change = next(
            item
            for item in result["ledgers"]["dataflow"]["changes"]
            if item["path"] == f"values.{path}"
        )
        self.assertEqual(change["comparison_status"], "bounded")
        self.assertNotIn("ratio_after_to_before", change)

    def test_partial_zero_baseline_is_not_classified_as_introduced(self) -> None:
        before = account("trace-before", (100, 100), 25.0)
        after = account("trace-after", (100, 100), 25.0)
        path = "worker_to_region_task_payload_bytes"
        before_value = before["ledgers"]["dataflow"]["values"][path]
        after_value = after["ledgers"]["dataflow"]["values"][path]
        before_value["coverage_status"] = "partial"
        before_value["value"] = 0
        after_value["coverage_status"] = "complete"
        after_value["value"] = 500

        result = build_account_diff(before, after)
        change = next(
            item
            for item in result["ledgers"]["dataflow"]["changes"]
            if item["path"] == f"values.{path}"
        )
        self.assertEqual(change["comparison_status"], "coverage_changed")
        self.assertEqual(change["change_kind"], "increased")
        self.assertNotEqual(change["change_kind"], "introduced")

    def test_episode_diff_selects_any_two_execution_references(self) -> None:
        first = document("trace-1", (100, 100), 20.0, "one")
        second = document("trace-2", (120, 120), 25.0, "two")
        third = document("trace-3", (200, 200), 40.0, "three")
        episode = build_execution_episode(
            [
                (first, {"execution_id": "one"}),
                (second, {"execution_id": "two"}),
                (third, {"execution_id": "three"}),
            ]
        )

        result = build_episode_account_diff(episode, "one", "three")

        self.assertEqual(result["episode"]["before_execution_id"], "one")
        self.assertEqual(result["episode"]["after_execution_id"], "three")
        self.assertEqual(result["episode"]["logical_question_id"], "sql:same-sql")

    def test_episode_diff_supports_adjacent_and_distant_pairs(self) -> None:
        executions = [
            document(
                f"trace-{index}",
                (100 + index, 100 + index),
                20.0 + index,
                f"r{index}",
            )
            for index in range(4)
        ]
        episode = build_execution_episode(
            [
                (execution, {"execution_id": f"R{index}", "state_id": f"R{index}"})
                for index, execution in enumerate(executions)
            ],
            {
                "transitions": [
                    {
                        "from": f"R{index}",
                        "to": f"R{index + 1}",
                        "declared_action": {"label": f"step-{index + 1}"},
                    }
                    for index in range(3)
                ]
            },
        )

        first_step = build_episode_account_diff(episode, "R0", "R1")["episode"]
        last_step = build_episode_account_diff(episode, "R2", "R3")["episode"]
        full_span = build_episode_account_diff(episode, "R0", "R3")["episode"]

        self.assertEqual(first_step["comparison_kind"], "direct_transition")
        self.assertEqual(first_step["declared_action"]["label"], "step-1")
        self.assertEqual(last_step["declared_action"]["label"], "step-3")
        self.assertEqual(full_span["comparison_kind"], "multi_transition_span")
        self.assertIsNone(full_span["declared_action"])
        self.assertEqual(full_span["transition_path"]["transition_count"], 3)
        self.assertEqual(
            full_span["transition_path"]["intermediate_state_ids"], ["R1", "R2"]
        )
        self.assertEqual(
            [
                item["declared_action"]["label"]
                for item in full_span["transition_path"]["transitions"]
            ],
            ["step-1", "step-2", "step-3"],
        )

    def test_diff_compares_scoped_worker_rollups(self) -> None:
        before = account("trace-before", (200, 200), 25.0)
        after = account("trace-after", (0, 400), 25.0)

        result = build_account_diff(before, after)
        paths = {
            item["path"]: item
            for item in result["ledgers"]["distribution"]["changes"]
        }

        cv_path = (
            "scope_rollups.workers.dimensions.input_rows.values.cv"
        )
        worker_path = (
            "scope_rollups.workers.entities.worker:eu:eu-worker-2."
            "dimensions.input_rows"
        )
        shard_path = (
            "scope_rollups.shards.entities.shard:eu:events_103."
            "dimensions.input_rows"
        )
        self.assertEqual(paths[cv_path]["before"], 0.0)
        self.assertEqual(paths[cv_path]["after"], 1.0)
        self.assertEqual(paths[worker_path]["before"], 200.0)
        self.assertEqual(paths[worker_path]["after"], 400.0)
        self.assertEqual(paths[shard_path]["before"], 200.0)
        self.assertEqual(paths[shard_path]["after"], 400.0)

    def test_typed_boundaries_align_by_semantics_across_trace_runs(self) -> None:
        before = account("trace-before", (200, 200), 25.0)
        after = account("trace-after", (0, 400), 25.0)

        result = build_account_diff(before, after)
        boundaries = result["typed_boundaries"]

        self.assertEqual(boundaries["alignment"], "hierarchical_boundary_accounting")
        exact = boundaries["levels"]["exact_entity"]
        self.assertEqual(exact["matched_scope_count"], 3)
        self.assertEqual(exact["only_before"], [])
        self.assertEqual(exact["only_after"], [])
        changes = [
            change
            for scope in exact["matched_scopes"]
            for change in scope["changes"]
        ]
        removed = next(
            item
            for item in changes
            if item["path"] == "dimensions.bytes"
            and item["before"] == 1600.0
        )
        doubled = next(
            item
            for item in changes
            if item["path"] == "dimensions.bytes"
            and item["after"] == 3200.0
        )
        self.assertEqual(removed["change_kind"], "removed")
        self.assertNotIn("ratio_after_to_before", removed)
        self.assertEqual(doubled["log2_ratio"], 1.0)

        worker_rollup = next(
            item
            for item in boundaries["levels"]["rollup_scope"]["matched_scopes"]
            if item["boundary_kind"] == "worker_to_region"
        )
        self.assertEqual(worker_rollup["change_count"], 0)

    def test_boundary_cut_diff_survives_branch_identity_changes(self) -> None:
        before = account("trace-before", (100, 100), 25.0)
        after = account("trace-after", (200, 200), 25.0)

        result = build_account_diff(before, after)
        worker_rollup = next(
            item
            for item in result["typed_boundaries"]["levels"]["rollup_scope"][
                "matched_scopes"
            ]
            if item["boundary_kind"] == "worker_to_region"
        )
        byte_change = next(
            item
            for item in worker_rollup["changes"]
            if item["path"] == "dimensions.bytes"
        )

        self.assertEqual(byte_change["before"], 1600.0)
        self.assertEqual(byte_change["after"], 3200.0)
        self.assertEqual(byte_change["log2_ratio"], 1.0)
        self.assertEqual(
            result["summary"]["changed_boundary_rollup_scope_count"], 1
        )

    def test_unchanged_rollup_does_not_claim_unchanged_branches_or_traces(self) -> None:
        before = account("trace-before", (90, 10), 25.0)
        after = account("trace-after", (10, 90), 25.0)

        result = build_account_diff(before, after)
        boundaries = result["typed_boundaries"]["levels"]
        exact = boundaries["exact_entity"]
        rollup = next(
            item
            for item in boundaries["rollup_scope"]["matched_scopes"]
            if item["boundary_kind"] == "worker_to_region"
        )

        self.assertEqual(exact["changed_scope_count"], 2)
        self.assertEqual(rollup["change_count"], 0)
        self.assertEqual(
            rollup["scope_interpretation"]["individual_attribution"],
            "individual_boundary_attribution_not_established",
        )
        self.assertFalse(
            rollup["scope_interpretation"]["trace_equality_implied"]
        )

    def test_fdw_fetch_batch_profile_is_compared_without_bottleneck_claim(self) -> None:
        before = fdw_batch_account("trace-before", fetch_size=100, batches=10)
        after = fdw_batch_account("trace-after", fetch_size=1000, batches=2)

        result = build_account_diff(before, after)
        region_to_gac = next(
            item
            for item in result["typed_boundaries"]["levels"]["rollup_scope"][
                "matched_scopes"
            ]
            if item["boundary_kind"] == "region_to_gac"
        )
        changes = {item["path"]: item for item in region_to_gac["changes"]}

        self.assertEqual(changes["dimensions.fetch_batches"]["before"], 10)
        self.assertEqual(changes["dimensions.fetch_batches"]["after"], 2)
        self.assertEqual(
            changes["dimensions.rows_per_fetch_batch"]["ratio_after_to_before"],
            5,
        )
        self.assertEqual(
            changes[
                "dimensions.application_stream_bytes_per_fetch_batch"
            ]["ratio_after_to_before"],
            5,
        )
        self.assertNotIn("bottleneck", str(result).lower())
        batching = next(
            item
            for item in result["observations"]
            if item["phenomenon"] == "fdw_fetch_batching_changed"
        )
        self.assertEqual(batching["scope"], "region_to_gac")
        self.assertEqual(batching["detail"]["row_flow_status"], "unchanged")
        self.assertEqual(
            batching["detail"]["fetch_batches"]["before"],
            10,
        )
        self.assertEqual(
            batching["detail"]["fetch_batches"]["after"],
            2,
        )
        self.assertEqual(
            batching["detail"]["byte_semantics"],
            "postgres_stream_including_tls_framing",
        )

    def test_fdw_batching_observation_uses_all_region_mechanism_rollup(self) -> None:
        def boundary(rows: int, before_batches: int, after_batches: int):
            return {
                "boundary_kind": "region_to_gac",
                "changes": [
                    {
                        "path": "dimensions.fetch_batches",
                        "before": before_batches,
                        "after": after_batches,
                    },
                    {
                        "path": "dimensions.rows_per_fetch_batch",
                        "before": rows / before_batches,
                        "after": rows / after_batches,
                    },
                ],
                "measurements": [
                    {
                        "path": "dimensions.rows",
                        "status": "unchanged",
                        "comparison_status": "comparable",
                        "before": rows,
                        "after": rows,
                    }
                ],
            }

        detail = fdw_batching_change(
            {
                "rollup_scope": {
                    "matched_scopes": [boundary(100, 10, 1), boundary(200, 20, 2)]
                },
                "mechanism_only": {
                    "matched_scopes": [boundary(300, 30, 3)]
                },
            }
        )

        self.assertIsNotNone(detail)
        self.assertEqual(detail["rows"], 300)
        self.assertEqual(detail["fetch_batches"]["before"], 30)
        self.assertEqual(detail["fetch_batches"]["after"], 3)

    def test_distribution_diff_measures_share_shift_without_thresholds(self) -> None:
        before = account("trace-before", (200, 200), 25.0)
        after = account("trace-after", (0, 400), 25.0)

        result = build_account_diff(before, after)
        worker_group = next(
            item
            for item in result["distributions"]["matched_groups"]
            if item["comparison_id"] == "workers:eu"
        )
        row_shift = next(
            item
            for item in worker_group["share_changes"]
            if item["dimension"] == "input_rows"
        )

        self.assertTrue(worker_group["shifted"])
        self.assertEqual(row_shift["total_variation_distance"], 0.5)
        self.assertEqual(
            row_shift["largest_share_change"]["entity_id"],
            "worker:eu:eu-worker-1",
        )
        self.assertIn(
            "sibling_entity_share_distribution_changed",
            {item["phenomenon"] for item in result["observations"]},
        )

    def test_distribution_diff_reports_total_change_and_entity_set_jaccard(self) -> None:
        before = account("trace-before", (200, 200), 25.0)
        after = account("trace-after", (200, 200), 25.0)
        group = next(
            item
            for item in after["ledgers"]["distribution"]["comparison_groups"]
            if item["comparison_id"] == "workers:eu"
        )
        group["entities"].pop("worker:eu:eu-worker-1")

        result = build_account_diff(before, after)
        worker_group = next(
            item
            for item in result["distributions"]["matched_groups"]
            if item["comparison_id"] == "workers:eu"
        )
        rows = next(
            item for item in worker_group["share_changes"] if item["dimension"] == "input_rows"
        )

        self.assertEqual(worker_group["entity_set"]["interpretation"], "placement_changed")
        self.assertEqual(worker_group["entity_set"]["jaccard"], 0.5)
        self.assertEqual(rows["before_total"], 400.0)
        self.assertEqual(rows["after_total"], 200.0)
        self.assertEqual(rows["total_variation_distance"], 0.5)

    def test_distribution_diff_withholds_tvd_for_partial_coverage(self) -> None:
        before = account("trace-before", (200, 200), 25.0)
        after = account("trace-after", (0, 400), 25.0)
        group = next(
            item
            for item in after["ledgers"]["distribution"]["comparison_groups"]
            if item["comparison_id"] == "workers:eu"
        )
        group["coverage_status"] = "partial"
        group["dimensions"]["input_rows"]["values"]["sum"]["coverage_status"] = "partial"

        result = build_account_diff(before, after)
        worker_group = next(
            item
            for item in result["distributions"]["matched_groups"]
            if item["comparison_id"] == "workers:eu"
        )
        rows = next(
            item for item in worker_group["share_changes"] if item["dimension"] == "input_rows"
        )

        self.assertEqual(rows["comparison_status"], "evidence_incomplete")
        self.assertIsNone(rows["total_variation_distance"])
        self.assertFalse(worker_group["shifted"])

    def test_negative_control_has_no_account_observations(self) -> None:
        before = account("trace-before", (200, 200), 25.0)
        after = account("trace-after", (200, 200), 25.0)

        result = build_account_diff(before, after)

        self.assertTrue(
            all(
                level["changed_scope_count"] == 0
                for level in result["typed_boundaries"]["levels"].values()
            )
        )
        self.assertEqual(result["coordinators"]["changed_scope_count"], 0)
        self.assertEqual(result["distributions"]["shifted_group_count"], 0)
        self.assertEqual(result["observations"], [])

    def test_account_compared_with_itself_has_no_changes(self) -> None:
        same = account("trace-same", (200, 200), 25.0)

        result = build_account_diff(same, deepcopy(same))

        self.assertEqual(result["observations"], [])
        self.assertEqual(result["summary"]["changed_boundary_exact_count"], 0)
        self.assertEqual(result["summary"]["changed_boundary_rollup_scope_count"], 0)
        self.assertEqual(result["workbench"]["summary"]["changed_measurement_slot_count"], 0)

    def test_local_boundary_record_ids_do_not_change_rollup_diff(self) -> None:
        before = account("trace-before", (200, 200), 25.0)
        after = deepcopy(before)
        for index, record in enumerate(
            after["ledgers"]["dataflow"]["typed_boundaries"]["records"]
        ):
            record["boundary_record_id"] = f"local-after-{index}"

        result = build_account_diff(before, after)

        self.assertEqual(result["observations"], [])
        self.assertTrue(
            all(
                scope["change_count"] == 0
                for scope in result["typed_boundaries"]["levels"]["rollup_scope"]["matched_scopes"]
            )
        )

    def test_coordinators_compare_statements_and_regional_rollups_separately(self) -> None:
        before = account("trace-before", (200, 200), 25.0)
        after = account("trace-after", (200, 200), 25.0)
        after["ledgers"]["coordinators"]["by_region"]["eu"][
            "statement_elapsed_distribution_ms"
        ]["p50"] = 40.0

        result = build_account_diff(before, after)
        region = next(
            item
            for item in result["coordinators"]["regional_rollups"]["matched_scopes"]
            if item["scope"] == "region:eu"
        )

        self.assertEqual(
            result["coordinators"]["alignment"],
            "hierarchical_coordinator_accounting",
        )
        self.assertIn("elapsed_p50_ms", {item["path"] for item in region["changes"]})
        exact = result["coordinators"]["statement_levels"]["exact_entity"]
        self.assertEqual(exact["matched_statement_count"], 1)
        self.assertEqual(exact["ambiguous_count"], 0)

    def test_non_unique_regional_statement_match_degrades_to_region_rollup(self) -> None:
        before = account("trace-before", (200, 200), 25.0)
        after = account("trace-after", (200, 200), 25.0)
        regional = after["ledgers"]["coordinators"]["regional"]
        duplicate = deepcopy(next(iter(regional.values())))
        duplicate["execution_id"] = "regional_execution:duplicate"
        regional[duplicate["execution_id"]] = duplicate

        result = build_account_diff(before, after)
        exact = result["coordinators"]["statement_levels"]["exact_entity"]

        self.assertEqual(exact["matched_statement_count"], 0)
        self.assertEqual(exact["ambiguous_count"], 1)
        self.assertEqual(
            exact["ambiguous"][0]["fallback_alignment"], "rollup_scope"
        )
        self.assertEqual(
            result["coordinators"]["regional_rollups"]["matched_scope_count"], 1
        )


def account(trace_token: str, rows: tuple[int, int], duration_ms: float):
    return build_execution_account(document(trace_token, rows, duration_ms, trace_token))


def fdw_batch_account(trace_token: str, *, fetch_size: int, batches: int):
    bundle = trace_bundle()
    bundle["trace_token"] = trace_token
    for regional_plan in bundle["regional_plans"]:
        regional_plan["application_name"] = f"{trace_token}-regional"
    bundle["gac_plan"]["Plan"]["Plans"][0]["Citracer Branch ID"] = "fdw-branch-1"
    bundle["gac_network_observation"] = {
        "kind": "linux_tcp_info_query_delta",
        "availability": "observed",
        "byte_semantics": "tcp_application_stream_bytes",
        "coverage": {"status": "complete"},
        "total_bytes_received": 1000,
        "fdw_branches": [
            {
                "branch_id": "fdw-branch-1",
                "cursor_number": 1,
                "fetch_size": fetch_size,
                "fetch_batch_count": batches,
                "availability": "observed",
                "coverage": {"status": "complete"},
                "bytes_received": 1000,
            }
        ],
        "reconciliation": {
            "branch_bytes_received": 1000,
            "unattributed_bytes_received": 0,
            "branch_overage_bytes_received": 0,
        },
    }
    return build_execution_account(build_trace_document(bundle))


def document(
    trace_token: str,
    rows: tuple[int, int],
    duration_ms: float,
    variant: str,
):
    bundle = trace_bundle(task_rows=rows)
    bundle["trace_token"] = trace_token
    bundle["regional_plans"][0]["application_name"] = f"{trace_token}-eu"
    bundle["query_timing"]["gac_duration_ms"] = duration_ms
    bundle["query_timing"]["gac_finished_at_unix"] = (
        bundle["query_timing"]["gac_started_at_unix"] + duration_ms / 1000
    )
    bundle["query_identity"] = {
        "normalized_sql_hash": "same-sql",
        "query_variant_id": variant,
    }
    return build_trace_document(bundle)


if __name__ == "__main__":
    unittest.main()
