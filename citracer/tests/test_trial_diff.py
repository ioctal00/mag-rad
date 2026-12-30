from __future__ import annotations

import unittest

from citracer.comparison.episode import build_execution_episode
from citracer.comparison.trial_diff import build_trial_diff
from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle


class TrialDiffTest(unittest.TestCase):
    def test_trial_diff_summarizes_repeated_runtime_states(self) -> None:
        episode = cohort_episode([90.0, 100.0, 110.0], [60.0, 70.0, 80.0])

        result = build_trial_diff(episode, "before", "after")

        before = result["before_state"]["runtime"]
        after = result["after_state"]["runtime"]
        self.assertEqual(before["status"], "repeated_observations")
        self.assertEqual(before["median_ms"], 100.0)
        self.assertEqual(before["mad_ms"], 10.0)
        self.assertEqual(before["minimum_ms"], 90.0)
        self.assertEqual(before["maximum_ms"], 110.0)
        self.assertEqual(before["representative_execution_id"], "b2")
        self.assertEqual(before["representative_coverage_status"], "complete")
        self.assertEqual(before["representative_trace_status"], "complete")
        self.assertEqual(
            before["representative_selection_policy"],
            "prefer_complete_trace_and_runtime_coverage_then_nearest_median_then_execution_sequence",
        )
        self.assertEqual(after["median_ms"], 70.0)
        self.assertEqual(result["runtime_change"]["median_delta_ms"], -30.0)
        self.assertFalse(
            result["runtime_change"]["observed_range_overlap"]["overlaps"]
        )
        self.assertEqual(
            result["runtime_change"]["claim_scope"],
            "observed_cohort_runtime_change_not_stable_speedup",
        )
        domains = result["account_change"]["domain_summaries"]
        self.assertEqual(domains["physical_account"]["changed_median_count"], 0)
        self.assertGreater(
            domains["timing_and_scheduling"]["changed_median_count"], 0
        )
        self.assertIn("not a causal", domains["interpretation"]["claim"])

    def test_single_trace_state_is_not_called_stable(self) -> None:
        episode = cohort_episode([100.0], [80.0])

        result = build_trial_diff(episode, "before", "after")

        self.assertEqual(
            result["before_state"]["runtime"]["status"], "single_observation"
        )
        self.assertEqual(result["runtime_change"]["comparison_status"], "descriptive")
        self.assertEqual(result["interpretation"]["statistical_test"], "not_performed")

    def test_representative_prefers_complete_trace_before_median_distance(self) -> None:
        episode = cohort_episode([90.0, 100.0, 110.0], [60.0, 70.0, 80.0])
        episode["states"][0]["executions"][1]["account"]["quality"][
            "trace_status"
        ] = "partial"

        result = build_trial_diff(episode, "before", "after")

        before = result["before_state"]["runtime"]
        self.assertEqual(before["median_ms"], 100.0)
        self.assertEqual(before["representative_execution_id"], "b1")
        self.assertEqual(before["representative_trace_status"], "complete")

    def test_mixed_runtime_definitions_are_not_aggregated(self) -> None:
        episode = cohort_episode([90.0, 100.0], [70.0, 80.0])
        episode["states"][1]["executions"][1]["account"]["ledgers"]["wall_clock"][
            "end_to_end_ms"
        ]["metric_definition_id"] = "different.runtime.v1"

        result = build_trial_diff(episode, "before", "after")

        self.assertEqual(
            result["after_state"]["runtime"]["status"],
            "measurement_semantics_mixed",
        )
        self.assertEqual(
            result["runtime_change"]["comparison_status"], "not_comparable"
        )

    def test_structural_invariants_report_repetition_drift(self) -> None:
        episode = cohort_episode([90.0, 100.0], [70.0, 80.0])
        episode["states"][0]["executions"][1]["account"]["morphology"][
            "mechanisms"
        ].append("citus_repartition")

        result = build_trial_diff(episode, "before", "after")

        invariants = result["before_state"]["structural_invariants"]
        self.assertFalse(invariants["all_consistent"])
        self.assertFalse(invariants["checks"]["morphology"]["consistent"])
        self.assertEqual(invariants["checks"]["morphology"]["variant_count"], 2)

    def test_trial_diff_summarizes_account_measurements_across_state(self) -> None:
        episode = cohort_episode([90.0, 100.0, 110.0], [60.0, 70.0, 80.0])
        path = "materialization.values.external_sort_operator_count"
        for state in episode["states"]:
            value = 16 if state["state_id"] == "before" else 0
            for execution in state["executions"]:
                measurement = execution["account"]["ledgers"]["materialization"][
                    "values"
                ]["external_sort_operator_count"]
                measurement["value"] = value
                measurement["coverage_status"] = "complete"

        result = build_trial_diff(episode, "before", "after")

        before = result["before_state"]["account_cohort"]["measurements"][path]
        after = result["after_state"]["account_cohort"]["measurements"][path]
        self.assertEqual(before["coverage_status"], "complete")
        self.assertEqual(before["positive_observation_count"], 3)
        self.assertEqual(after["zero_observation_count"], 3)
        change = measurement_change(result, path)
        self.assertEqual(change["status"], "comparable")
        self.assertEqual(change["before_median"], 16.0)
        self.assertEqual(change["after_median"], 0.0)
        self.assertEqual(change["change_kind"], "removed")
        self.assertEqual(
            change["cohort_change_class"],
            "shift_with_disjoint_observed_ranges",
        )
        self.assertEqual(
            result["account_change"]["ledger_summaries"]["materialization"][
                "range_separated_count"
            ],
            1,
        )

    def test_missing_account_measurement_remains_partial_not_zero(self) -> None:
        episode = cohort_episode([90.0, 100.0, 110.0], [60.0, 70.0, 80.0])
        path = "materialization.values.external_sort_operator_count"
        for state in episode["states"]:
            for execution in state["executions"]:
                execution["account"]["ledgers"]["materialization"]["values"][
                    "external_sort_operator_count"
                ]["coverage_status"] = "complete"
        del episode["states"][0]["executions"][1]["account"]["ledgers"][
            "materialization"
        ]["values"]["external_sort_operator_count"]

        result = build_trial_diff(episode, "before", "after")

        summary = result["before_state"]["account_cohort"]["measurements"][path]
        self.assertEqual(summary["observed_count"], 2)
        self.assertEqual(summary["missing_count"], 1)
        self.assertEqual(summary["observed_execution_ids"], ["b1", "b3"])
        self.assertEqual(summary["missing_execution_ids"], ["b2"])
        self.assertEqual(summary["availability"]["fraction"], 2 / 3)
        self.assertEqual(summary["coverage_status"], "partial")
        self.assertNotIn(None, summary["values"])
        self.assertEqual(measurement_change(result, path)["status"], "coverage_changed")

    def test_physical_change_and_runtime_overlap_remain_separate(self) -> None:
        episode = cohort_episode([100.0, 110.0, 120.0], [105.0, 115.0, 125.0])
        path = "materialization.values.external_sort_operator_count"
        for state in episode["states"]:
            value = 16 if state["state_id"] == "before" else 0
            for execution in state["executions"]:
                measurement = execution["account"]["ledgers"]["materialization"][
                    "values"
                ]["external_sort_operator_count"]
                measurement["value"] = value
                measurement["coverage_status"] = "complete"

        result = build_trial_diff(episode, "before", "after")

        self.assertTrue(result["runtime_change"]["observed_range_overlap"]["overlaps"])
        self.assertEqual(
            measurement_change(result, path)["cohort_change_class"],
            "shift_with_disjoint_observed_ranges",
        )
        materialization = result["account_change"]["ledger_summaries"][
            "materialization"
        ]
        self.assertEqual(materialization["range_separated_count"], 1)
        physical = result["account_change"]["domain_summaries"][
            "physical_account"
        ]
        self.assertEqual(physical["range_separated_observed_change_count"], 1)
        primary = review_group(result, "repeat_supported_physical_changes")
        self.assertEqual([item["change_id"] for item in primary], [path])
        self.assertEqual(primary[0]["physical_domain"], "materialization")
        self.assertEqual(primary[0]["before_observed_summary"]["mad"], 0.0)
        timing = review_group(result, "timing_and_scheduling_context")
        self.assertTrue(
            any(item["change_id"] == "wall_clock.end_to_end_ms" for item in timing)
        )
        self.assertEqual(
            result["change_review"]["policy"]["severity_score"], "not_computed"
        )

    def test_consistent_morphology_change_precedes_measurements(self) -> None:
        episode = cohort_episode([100.0, 101.0], [80.0, 81.0])
        for execution in episode["states"][1]["executions"]:
            execution["account"]["morphology"]["mechanisms"].append(
                "citus_repartition"
            )

        result = build_trial_diff(episode, "before", "after")

        primary = review_group(result, "repeat_supported_physical_changes")
        self.assertEqual(primary[0]["change_id"], "morphology.mechanisms")
        self.assertEqual(
            primary[0]["repeat_support"], "consistent_within_both_states"
        )

    def test_one_sided_measurement_is_an_availability_change(self) -> None:
        episode = cohort_episode([100.0, 101.0], [80.0, 81.0])
        path = "materialization.values.external_sort_operator_count"
        for execution in episode["states"][1]["executions"]:
            del execution["account"]["ledgers"]["materialization"]["values"][
                "external_sort_operator_count"
            ]

        result = build_trial_diff(episode, "before", "after")

        availability = review_group(result, "availability_and_comparability")
        change = next(item for item in availability if item["change_id"] == path)
        self.assertEqual(change["change_kind"], "removed")
        self.assertEqual(change["repeat_support"], "one_sided_availability")

    def test_unstable_entity_paths_are_not_in_account_cohort(self) -> None:
        episode = cohort_episode([90.0, 100.0], [70.0, 80.0])

        result = build_trial_diff(episode, "before", "after")

        paths = result["before_state"]["account_cohort"]["measurements"]
        self.assertFalse(any("coordinators.gac.plans." in path for path in paths))
        self.assertFalse(any(".entities." in path for path in paths))
        self.assertLess(len(paths), 250)


def cohort_episode(before_durations: list[float], after_durations: list[float]):
    entries = []
    for state_id, durations in (
        ("before", before_durations),
        ("after", after_durations),
    ):
        for index, duration in enumerate(durations, start=1):
            execution_id = f"{state_id[0]}{index}"
            entries.append(
                (
                    document(execution_id, duration, state_id),
                    {"execution_id": execution_id, "state_id": state_id},
                )
            )
    episode = build_execution_episode(
        entries,
        {
            "episode_id": "trial-example",
            "states": [
                {"state_id": "before", "label": "Before"},
                {"state_id": "after", "label": "After"},
            ],
            "transitions": [
                {
                    "from": "before",
                    "to": "after",
                    "declared_action": {"label": "Opaque change"},
                }
            ],
        },
    )
    durations_by_state = {
        "before": before_durations,
        "after": after_durations,
    }
    for state in episode["states"]:
        for execution, duration in zip(
            state["executions"],
            durations_by_state[state["state_id"]],
            strict=True,
        ):
            execution["account"]["ledgers"]["wall_clock"]["end_to_end_ms"][
                "value"
            ] = duration
    return episode


def document(trace_token: str, duration_ms: float, variant: str):
    bundle = trace_bundle()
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


def measurement_change(result, path: str):
    return next(
        item
        for item in result["account_change"]["measurements"]
        if item["path"] == path
    )


def review_group(result, group_id: str):
    return next(
        item["changes"]
        for item in result["change_review"]["groups"]
        if item["group_id"] == group_id
    )


if __name__ == "__main__":
    unittest.main()
