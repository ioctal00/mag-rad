from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from statistics import median
from typing import Any

from citracer.comparison.account_diff import (
    MEASUREMENT_COMPATIBILITY_FIELDS,
    measurement_definition,
    typed_values,
)
from citracer.comparison.episode import state_by_reference, transition_action
from citracer.core.model import TraceContractError, digest, json_value

TRIAL_DIFF_SCHEMA = "citracer-trial-diff"
CHANGE_REVIEW_SCHEMA = "citracer-change-review-v1"

CHANGE_REVIEW_GROUPS = (
    "repeat_supported_physical_changes",
    "physical_changes_with_observed_variation",
    "timing_and_scheduling_context",
    "availability_and_comparability",
)

PHYSICAL_DOMAIN_ORDER = {
    "morphology": 0,
    "dataflow": 1,
    "materialization": 2,
    "distribution": 3,
    "structure": 4,
}


def build_trial_diff(
    episode: Mapping[str, Any], before_state_ref: str, after_state_ref: str
) -> dict[str, Any]:
    """Compare repeated execution states without making an inference claim."""
    before = state_by_reference(episode, before_state_ref)
    after = state_by_reference(episode, after_state_ref)
    if before.get("state_id") == after.get("state_id"):
        raise TraceContractError("trial diff requires two different episode states")

    before_summary = summarize_state(before)
    after_summary = summarize_state(after)
    runtime_change = compare_runtime_summaries(before_summary, after_summary)
    account_change = compare_account_cohorts(before_summary, after_summary)
    change_review = build_change_review(
        before_summary,
        after_summary,
        account_change,
    )
    result = {
        "schema": TRIAL_DIFF_SCHEMA,
        "contract_status": "evolving",
        "episode_id": episode.get("episode_id"),
        "logical_question_id": episode.get("logical_question_id"),
        "before_state": before_summary,
        "after_state": after_summary,
        "declared_action": transition_action(
            episode, str(before.get("state_id")), str(after.get("state_id"))
        ),
        "runtime_change": runtime_change,
        "account_change": account_change,
        "change_review": change_review,
        "structural_invariants": {
            "before": before_summary["structural_invariants"],
            "after": after_summary["structural_invariants"],
        },
        "interpretation": {
            "account_diff": "one execution compared with one execution",
            "trial_diff": (
                "descriptive comparison of runtime and compatible accounting "
                "measurements across repeated execution states"
            ),
            "statistical_test": "not_performed",
            "causal_attribution": "not_claimed",
            "review_order": (
                "repeat-supported physical changes precede physical changes with "
                "overlapping observations; timing and scheduling remain context"
            ),
            "single_observation": (
                "one execution describes an observed result, not stable runtime change"
            ),
        },
    }
    result["trial_diff_id"] = f"trial-diff:{digest(result)}"
    return result


def summarize_state(state: Mapping[str, Any]) -> dict[str, Any]:
    executions = [
        item for item in state.get("executions", []) if isinstance(item, Mapping)
    ]
    if not executions:
        raise TraceContractError("episode state contains no executions")

    observations = []
    missing_execution_ids = []
    for index, execution in enumerate(executions):
        measurement = runtime_measurement(execution)
        if measurement is None:
            missing_execution_ids.append(str(execution.get("execution_id")))
            continue
        observations.append(
            {
                "execution_id": execution.get("execution_id"),
                "execution_sequence": int(execution.get("sequence", index)),
                "value_ms": float(measurement["value"]),
                "definition": measurement_definition(measurement),
                "coverage_status": str(
                    measurement.get("coverage_status") or "complete"
                ),
                "trace_status": str(
                    mapping(mapping(execution.get("account")).get("quality")).get(
                        "trace_status"
                    )
                    or "partial"
                ),
            }
        )

    definitions = {
        definition_key(mapping(item.get("definition"))) for item in observations
    }
    compatible = len(definitions) <= 1
    values = [float(item["value_ms"]) for item in observations]
    runtime = {
        "status": (
            "unavailable"
            if not values
            else "measurement_semantics_mixed"
            if not compatible
            else "single_observation"
            if len(values) == 1
            else "repeated_observations"
        ),
        "repetition_count": len(executions),
        "observed_runtime_count": len(values),
        "missing_runtime_count": len(missing_execution_ids),
        "missing_execution_ids": missing_execution_ids,
        "measurement_definition": (
            observations[0]["definition"] if observations and compatible else None
        ),
        "coverage_status": cohort_coverage(observations, len(executions)),
        "values_ms": values,
    }
    if values and compatible:
        runtime_median = float(median(values))
        complete_candidates = [
            item
            for item in observations
            if item["coverage_status"] == "complete"
            and item["trace_status"] == "complete"
        ]
        representative_candidates = complete_candidates or observations
        representative = min(
            representative_candidates,
            key=lambda item: (
                abs(float(item["value_ms"]) - runtime_median),
                int(item["execution_sequence"]),
                str(item.get("execution_id")),
            ),
        )
        runtime.update(
            {
                "median_ms": runtime_median,
                "mad_ms": float(
                    median([abs(value - runtime_median) for value in values])
                ),
                "minimum_ms": min(values),
                "maximum_ms": max(values),
                "representative_execution_id": representative.get("execution_id"),
                "representative_coverage_status": representative.get(
                    "coverage_status"
                ),
                "representative_trace_status": representative.get("trace_status"),
                "representative_selection_policy": (
                    "prefer_complete_trace_and_runtime_coverage_then_nearest_median_then_execution_sequence"
                ),
            }
        )

    return {
        "state_id": state.get("state_id"),
        "label": state.get("label"),
        "execution_count": len(executions),
        "execution_ids": [item.get("execution_id") for item in executions],
        "runtime": runtime,
        "account_cohort": summarize_account_cohort(executions),
        "structural_invariants": structural_invariants(executions),
    }


def summarize_account_cohort(
    executions: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Summarize stable accounting slots without treating absence as zero."""
    execution_ids = [str(item.get("execution_id")) for item in executions]
    expected = len(execution_ids)
    observations: dict[str, list[dict[str, Any]]] = defaultdict(list)
    trace_statuses = Counter()
    observed_account_count = 0
    for execution in executions:
        account = mapping(execution.get("account"))
        if account:
            observed_account_count += 1
        trace_statuses[
            str(mapping(account.get("quality")).get("trace_status") or "partial")
        ] += 1
        for path, measurement in stable_account_measurements(account).items():
            observations[path].append(
                {
                    "execution_id": execution.get("execution_id"),
                    "value": json_value(measurement.get("value")),
                    "coverage_status": str(
                        measurement.get("coverage_status") or "complete"
                    ),
                    "definition": measurement_definition(measurement),
                }
            )

    measurements = {
        path: summarize_measurement_observations(items, execution_ids)
        for path, items in sorted(observations.items())
    }
    statuses = Counter(str(item.get("status")) for item in measurements.values())
    complete_count = sum(
        1
        for item in measurements.values()
        if item.get("coverage_status") == "complete"
    )
    return {
        "expected_execution_count": expected,
        "observed_account_count": observed_account_count,
        "missing_account_count": expected - observed_account_count,
        "trace_status_counts": dict(sorted(trace_statuses.items())),
        "measurement_count": len(measurements),
        "complete_measurement_count": complete_count,
        "partial_measurement_count": len(measurements) - complete_count,
        "mixed_semantics_measurement_count": statuses.get(
            "measurement_semantics_mixed", 0
        ),
        "measurements": measurements,
        "policy": (
            "Only stable account rollups are summarized. Missing slots remain "
            "missing; no stability threshold or inferential claim is applied."
        ),
    }


def stable_account_measurements(
    account: Mapping[str, Any],
) -> dict[str, Mapping[str, Any]]:
    """Select account paths whose identities are stable across repeated captures."""
    ledgers = mapping(account.get("ledgers"))
    result: dict[str, Mapping[str, Any]] = {}

    for ledger_name in (
        "wall_clock",
        "elapsed_occupancy",
        "materialization",
        "structure",
    ):
        add_typed_values(result, ledger_name, mapping(ledgers.get(ledger_name)))

    dataflow = mapping(ledgers.get("dataflow"))
    add_typed_values(result, "dataflow.values", mapping(dataflow.get("values")))
    add_typed_values(
        result,
        "dataflow.typed_boundaries.rollups",
        mapping(mapping(dataflow.get("typed_boundaries")).get("rollups")),
    )

    coordinators = mapping(ledgers.get("coordinators"))
    gac = {
        key: value
        for key, value in mapping(coordinators.get("gac")).items()
        if key != "plans"
    }
    add_typed_values(result, "coordinators.gac", gac)
    add_typed_values(
        result,
        "coordinators.by_region",
        mapping(coordinators.get("by_region")),
    )

    distribution = mapping(ledgers.get("distribution"))
    add_typed_values(
        result, "distribution.values", mapping(distribution.get("values"))
    )
    add_typed_values(
        result,
        "distribution.temporal_scopes",
        mapping(distribution.get("temporal_scopes")),
    )
    for scope_type, scope in sorted(
        mapping(distribution.get("scope_rollups")).items()
    ):
        if not isinstance(scope, Mapping):
            continue
        add_typed_values(
            result,
            f"distribution.scope_rollups.{scope_type}.dimensions",
            mapping(scope.get("dimensions")),
        )
    return result


def add_typed_values(
    destination: dict[str, Mapping[str, Any]],
    prefix: str,
    value: Mapping[str, Any],
) -> None:
    for path, measurement in typed_values(value).items():
        destination[f"{prefix}.{path}"] = measurement


def summarize_measurement_observations(
    observations: Sequence[Mapping[str, Any]], expected_execution_ids: Sequence[str]
) -> dict[str, Any]:
    expected = len(expected_execution_ids)
    observed_execution_ids = [str(item.get("execution_id")) for item in observations]
    observed_execution_id_set = set(observed_execution_ids)
    definitions = {
        definition_key(mapping(item.get("definition"))) for item in observations
    }
    compatible = len(definitions) <= 1
    values = [item.get("value") for item in observations]
    numeric_values = [float(value) for value in values if numeric(value)]
    all_numeric = len(numeric_values) == len(values)
    coverage = cohort_coverage(observations, expected)
    result = {
        "status": (
            "measurement_semantics_mixed"
            if not compatible
            else "single_observation"
            if len(observations) == 1
            else "repeated_observations"
        ),
        "expected_execution_count": expected,
        "observed_count": len(observations),
        "missing_count": expected - len(observations),
        "observed_execution_ids": observed_execution_ids,
        "missing_execution_ids": [
            execution_id
            for execution_id in expected_execution_ids
            if execution_id not in observed_execution_id_set
        ],
        "coverage_status": coverage,
        "availability": {
            "observed": len(observations),
            "expected": expected,
            "fraction": len(observations) / expected if expected else 0.0,
        },
        "complete_coverage_count": sum(
            1
            for item in observations
            if item.get("coverage_status") == "complete"
        ),
        "measurement_definition": (
            observations[0].get("definition")
            if observations and compatible
            else None
        ),
        "values": json_value(values),
        "constant_across_observations": len(unique_json_values(values)) <= 1,
    }
    if compatible and all_numeric and numeric_values:
        center = float(median(numeric_values))
        result.update(
            {
                "median": center,
                "mad": float(
                    median([abs(value - center) for value in numeric_values])
                ),
                "minimum": min(numeric_values),
                "maximum": max(numeric_values),
                "zero_observation_count": sum(
                    1 for value in numeric_values if value == 0
                ),
                "positive_observation_count": sum(
                    1 for value in numeric_values if value > 0
                ),
            }
        )
    return result


def compare_account_cohorts(
    before_state: Mapping[str, Any], after_state: Mapping[str, Any]
) -> dict[str, Any]:
    before = mapping(mapping(before_state.get("account_cohort")).get("measurements"))
    after = mapping(mapping(after_state.get("account_cohort")).get("measurements"))
    rows = []
    for path in sorted(set(before) | set(after)):
        left = mapping(before.get(path))
        right = mapping(after.get(path))
        if not left or not right:
            present = right if right else left
            rows.append(
                {
                    "path": path,
                    "status": "only_after" if right else "only_before",
                    "change_kind": "introduced" if right else "removed",
                    "before_median": left.get("median") if left else None,
                    "after_median": right.get("median") if right else None,
                    "before_observed_summary": (
                        cohort_observed_summary(left) if left else None
                    ),
                    "after_observed_summary": (
                        cohort_observed_summary(right) if right else None
                    ),
                    "measurement_definition": json_value(
                        present.get("measurement_definition")
                    ),
                }
            )
            continue
        rows.append(compare_cohort_measurement(path, left, right))

    statuses = Counter(str(item.get("status")) for item in rows)
    changed = sum(
        1
        for item in rows
        if item.get("change_kind") not in (None, "unchanged")
        and item.get("status") in {"comparable", "bounded", "coverage_changed"}
    )
    return {
        "measurement_count": len(rows),
        "changed_measurement_count": changed,
        "unchanged_measurement_count": sum(
            1 for item in rows if item.get("change_kind") == "unchanged"
        ),
        "not_comparable_measurement_count": statuses.get("not_comparable", 0),
        "only_before_measurement_count": statuses.get("only_before", 0),
        "only_after_measurement_count": statuses.get("only_after", 0),
        "range_separated_measurement_count": sum(
            1
            for item in rows
            if item.get("cohort_change_class")
            == "shift_with_disjoint_observed_ranges"
        ),
        "overlapping_range_change_count": sum(
            1
            for item in rows
            if item.get("cohort_change_class")
            == "shift_with_overlapping_observed_ranges"
        ),
        "ledger_summaries": summarize_changes_by_ledger(rows),
        "domain_summaries": summarize_changes_by_domain(rows),
        "measurements": rows,
        "claim_scope": "descriptive_cohort_account_change_not_causal_attribution",
    }


def compare_cohort_measurement(
    path: str, before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    before_definition = mapping(before.get("measurement_definition"))
    after_definition = mapping(after.get("measurement_definition"))
    if (
        before.get("status") == "measurement_semantics_mixed"
        or after.get("status") == "measurement_semantics_mixed"
        or definition_key(before_definition) != definition_key(after_definition)
    ):
        return {
            "path": path,
            "status": "not_comparable",
            "reason": "measurement_semantics_changed_or_mixed",
            "before_definition": json_value(before_definition),
            "after_definition": json_value(after_definition),
        }

    before_median = before.get("median")
    after_median = after.get("median")
    if not numeric(before_median) or not numeric(after_median):
        return {
            "path": path,
            "status": "not_comparable",
            "reason": "numeric_cohort_summary_unavailable",
        }

    before_coverage = str(before.get("coverage_status") or "partial")
    after_coverage = str(after.get("coverage_status") or "partial")
    status = (
        "comparable"
        if before_coverage == after_coverage == "complete"
        else "bounded"
        if before_coverage == after_coverage
        else "coverage_changed"
    )
    left = float(before_median)
    right = float(after_median)
    delta = right - left
    change_kind = (
        "introduced"
        if left == 0 and right > 0
        else "removed"
        if left > 0 and right == 0
        else direction(delta)
    )
    observed_overlap = cohort_range_overlap(
        float(before["minimum"]),
        float(before["maximum"]),
        float(after["minimum"]),
        float(after["maximum"]),
    )
    cohort_change_class = (
        "invariant"
        if delta == 0
        and before.get("constant_across_observations")
        and after.get("constant_across_observations")
        else "same_median_with_observed_variation"
        if delta == 0
        else "shift_with_overlapping_observed_ranges"
        if observed_overlap["overlaps"]
        else "shift_with_disjoint_observed_ranges"
    )
    result = {
        "path": path,
        "ledger": path.split(".", 1)[0],
        "status": status,
        "measurement_definition": json_value(before_definition),
        "before_median": left,
        "after_median": right,
        "median_delta": delta,
        "direction": direction(delta),
        "change_kind": change_kind,
        "before_coverage_status": before_coverage,
        "after_coverage_status": after_coverage,
        "before_observed_count": before.get("observed_count"),
        "after_observed_count": after.get("observed_count"),
        "before_constant_across_observations": before.get(
            "constant_across_observations"
        ),
        "after_constant_across_observations": after.get(
            "constant_across_observations"
        ),
        "observed_range_overlap": observed_overlap,
        "cohort_change_class": cohort_change_class,
        "before_observed_summary": cohort_observed_summary(before),
        "after_observed_summary": cohort_observed_summary(after),
    }
    if status == "comparable" and left > 0 and right > 0:
        ratio = right / left
        result["median_ratio_after_to_before"] = ratio
        result["median_log2_ratio"] = math.log2(ratio)
    return result


def cohort_observed_summary(summary: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "observed_count": summary.get("observed_count"),
        "median": summary.get("median"),
        "mad": summary.get("mad"),
        "minimum": summary.get("minimum"),
        "maximum": summary.get("maximum"),
        "constant_across_observations": summary.get(
            "constant_across_observations"
        ),
        "coverage_status": summary.get("coverage_status"),
    }


def build_change_review(
    before_state: Mapping[str, Any],
    after_state: Mapping[str, Any],
    account_change: Mapping[str, Any],
) -> dict[str, Any]:
    """Order changes for review without converting them into a severity score."""
    state_consistency = bool(
        mapping(before_state.get("structural_invariants")).get("all_consistent")
        and mapping(after_state.get("structural_invariants")).get("all_consistent")
    )
    changes: list[dict[str, Any]] = []
    morphology = morphology_review_change(before_state, after_state)
    if morphology is not None:
        changes.append(morphology)

    for item in mapping(account_change).get("measurements", []):
        if not isinstance(item, Mapping):
            continue
        if item.get("change_kind") == "unchanged":
            continue
        if item.get("change_kind") is None and item.get("status") not in {
            "not_comparable",
            "only_before",
            "only_after",
            "coverage_changed",
        }:
            continue
        changes.append(review_measurement_change(item, state_consistency))

    changes.sort(key=change_review_sort_key)
    grouped = []
    for group_id in CHANGE_REVIEW_GROUPS:
        group_changes = [
            item for item in changes if item.get("presentation_group") == group_id
        ]
        grouped.append(
            {
                "group_id": group_id,
                "change_count": len(group_changes),
                "changes": group_changes,
            }
        )
    return {
        "schema": CHANGE_REVIEW_SCHEMA,
        "groups": grouped,
        "summary": {
            "change_count": len(changes),
            **{
                f"{group_id}_count": sum(
                    item.get("presentation_group") == group_id for item in changes
                )
                for group_id in CHANGE_REVIEW_GROUPS
            },
        },
        "policy": {
            "severity_score": "not_computed",
            "absolute_thresholds": "not_used",
            "primary_change": (
                "complete, repeat-supported physical change with separated observed "
                "ranges, or a morphology transition consistent within both states"
            ),
            "timing": (
                "runtime, duration and concurrency changes retain observed summaries "
                "and never outrank repeat-supported physical changes"
            ),
            "causal_attribution": "not_claimed",
        },
    }


def morphology_review_change(
    before_state: Mapping[str, Any], after_state: Mapping[str, Any]
) -> dict[str, Any] | None:
    before = state_morphology(before_state)
    after = state_morphology(after_state)
    if before.get("value") == after.get("value"):
        return None
    repeat_supported = bool(before.get("consistent") and after.get("consistent"))
    return {
        "change_id": "morphology.mechanisms",
        "change_kind": "changed",
        "physical_domain": "morphology",
        "before": before.get("value"),
        "after": after.get("value"),
        "presentation_group": (
            "repeat_supported_physical_changes"
            if repeat_supported
            else "physical_changes_with_observed_variation"
        ),
        "repeat_support": (
            "consistent_within_both_states"
            if repeat_supported
            else "state_morphology_varied"
        ),
        "comparison_status": "comparable" if repeat_supported else "bounded",
    }


def state_morphology(state: Mapping[str, Any]) -> dict[str, Any]:
    check = mapping(
        mapping(mapping(state.get("structural_invariants")).get("checks")).get(
            "morphology"
        )
    )
    variants = check.get("variants") if isinstance(check.get("variants"), list) else []
    return {
        "consistent": bool(check.get("consistent")),
        "value": json_value(variants[0]) if len(variants) == 1 else json_value(variants),
    }


def review_measurement_change(
    item: Mapping[str, Any], state_consistency: bool
) -> dict[str, Any]:
    path = str(item.get("path") or "")
    physical_domain = cohort_measurement_physical_domain(path)
    status = str(item.get("status") or "not_comparable")
    change_class = str(item.get("cohort_change_class") or "")
    presentation_group, repeat_support = classify_change_review(
        physical_domain=physical_domain,
        status=status,
        change_class=change_class,
        state_consistency=state_consistency,
    )
    return {
        "change_id": path,
        "change_kind": item.get("change_kind"),
        "physical_domain": physical_domain,
        "presentation_group": presentation_group,
        "repeat_support": repeat_support,
        "comparison_status": status,
        "before_median": item.get("before_median"),
        "after_median": item.get("after_median"),
        "median_delta": item.get("median_delta"),
        "median_ratio_after_to_before": item.get("median_ratio_after_to_before"),
        "before_observed_summary": json_value(item.get("before_observed_summary")),
        "after_observed_summary": json_value(item.get("after_observed_summary")),
        "observed_range_overlap": json_value(item.get("observed_range_overlap")),
        "measurement_definition": json_value(item.get("measurement_definition")),
    }


def classify_change_review(
    *,
    physical_domain: str,
    status: str,
    change_class: str,
    state_consistency: bool,
) -> tuple[str, str]:
    complete = status == "comparable"
    separated = change_class == "shift_with_disjoint_observed_ranges"
    if status in {"not_comparable", "only_before", "only_after", "coverage_changed"}:
        presentation_group = "availability_and_comparability"
    elif physical_domain == "timing_and_scheduling":
        presentation_group = "timing_and_scheduling_context"
    elif complete and separated and state_consistency:
        presentation_group = "repeat_supported_physical_changes"
    else:
        presentation_group = "physical_changes_with_observed_variation"

    repeat_support = (
        "separated_observed_ranges"
        if separated
        else "overlapping_observed_ranges"
        if change_class == "shift_with_overlapping_observed_ranges"
        else "same_median_with_observed_variation"
        if change_class == "same_median_with_observed_variation"
        else "one_sided_availability"
        if status in {"only_before", "only_after"}
        else "bounded_or_not_comparable"
        if status != "comparable"
        else "observed_change"
    )
    return presentation_group, repeat_support


def cohort_measurement_physical_domain(path: str) -> str:
    if cohort_measurement_domain(path) == "timing_and_scheduling":
        return "timing_and_scheduling"
    if path.startswith("dataflow.") or any(
        token in path
        for token in (".input.rows", ".input.bytes", ".output.rows", ".region_to_gac.")
    ):
        return "dataflow"
    if path.startswith("materialization.") or any(
        token in path
        for token in (
            ".temp.",
            ".operators.external_sort",
            ".operators.max_sort",
            ".operators.max_hash",
            ".operators.multi_batch",
        )
    ):
        return "materialization"
    if path.startswith("distribution."):
        return "distribution"
    if path.startswith("structure.") or ".dispatch." in path or ".operators." in path:
        return "structure"
    return "structure"


def change_review_sort_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
    group_order = {name: index for index, name in enumerate(CHANGE_REVIEW_GROUPS)}
    domain = str(item.get("physical_domain") or "structure")
    return (
        group_order.get(str(item.get("presentation_group")), len(group_order)),
        PHYSICAL_DOMAIN_ORDER.get(domain, 10),
        str(item.get("change_id") or ""),
    )


def summarize_changes_by_ledger(
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        path = str(row.get("path") or "unknown")
        grouped[path.split(".", 1)[0]].append(row)
    result = {}
    for ledger, items in sorted(grouped.items()):
        result[ledger] = {
            "measurement_count": len(items),
            "changed_median_count": sum(
                1
                for item in items
                if item.get("change_kind") not in (None, "unchanged")
            ),
            "invariant_count": sum(
                1
                for item in items
                if item.get("cohort_change_class") == "invariant"
            ),
            "range_separated_count": sum(
                1
                for item in items
                if item.get("cohort_change_class")
                == "shift_with_disjoint_observed_ranges"
            ),
            "overlapping_range_change_count": sum(
                1
                for item in items
                if item.get("cohort_change_class")
                == "shift_with_overlapping_observed_ranges"
            ),
            "not_comparable_count": sum(
                1 for item in items if item.get("status") == "not_comparable"
            ),
            "only_before_count": sum(
                1 for item in items if item.get("status") == "only_before"
            ),
            "only_after_count": sum(
                1 for item in items if item.get("status") == "only_after"
            ),
        }
    return result


def summarize_changes_by_domain(
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Separate physical-account evidence from elapsed-time variation.

    The split is semantic, not a severity model. It prevents ordinary timing
    variation from being presented as a changed physical execution regime.
    """
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[cohort_measurement_domain(str(row.get("path") or ""))].append(row)

    result = {}
    for domain in ("physical_account", "timing_and_scheduling"):
        items = grouped.get(domain, [])
        result[domain] = {
            "measurement_count": len(items),
            "changed_median_count": sum(
                1
                for item in items
                if item.get("change_kind") not in (None, "unchanged")
            ),
            "range_separated_observed_change_count": sum(
                1
                for item in items
                if item.get("cohort_change_class")
                == "shift_with_disjoint_observed_ranges"
            ),
            "overlapping_observed_change_count": sum(
                1
                for item in items
                if item.get("cohort_change_class")
                == "shift_with_overlapping_observed_ranges"
            ),
            "invariant_count": sum(
                1
                for item in items
                if item.get("cohort_change_class") == "invariant"
            ),
            "not_comparable_count": sum(
                1 for item in items if item.get("status") == "not_comparable"
            ),
        }
    result["interpretation"] = {
        "physical_account": (
            "dataflow, materialization, structure, resource and workload-share "
            "measurements"
        ),
        "timing_and_scheduling": (
            "elapsed spans, occupied work, concurrency and duration-distribution "
            "measurements"
        ),
        "claim": (
            "observed cohort separation is descriptive and is not a causal or "
            "statistical significance verdict"
        ),
    }
    return result


def cohort_measurement_domain(path: str) -> str:
    if path.startswith(("wall_clock.", "elapsed_occupancy.")):
        return "timing_and_scheduling"
    if path.startswith("distribution.temporal_scopes."):
        return "timing_and_scheduling"
    if ".dimensions.duration_ms." in path:
        return "timing_and_scheduling"
    if path.startswith("distribution.values.regional_time_"):
        return "timing_and_scheduling"
    if path.endswith("statement_elapsed_ms") or ".elapsed_" in path:
        return "timing_and_scheduling"
    return "physical_account"


def cohort_range_overlap(
    before_min: float, before_max: float, after_min: float, after_max: float
) -> dict[str, Any]:
    lower = max(before_min, after_min)
    upper = min(before_max, after_max)
    return {
        "overlaps": lower <= upper,
        "overlap": max(0.0, upper - lower),
        "before_range": [before_min, before_max],
        "after_range": [after_min, after_max],
    }


def compare_runtime_summaries(
    before_state: Mapping[str, Any], after_state: Mapping[str, Any]
) -> dict[str, Any]:
    before = mapping(before_state.get("runtime"))
    after = mapping(after_state.get("runtime"))
    if before.get("median_ms") is None or after.get("median_ms") is None:
        return {
            "comparison_status": "not_comparable",
            "reason": "runtime_summary_unavailable_or_semantically_mixed",
        }
    if definition_key(mapping(before.get("measurement_definition"))) != definition_key(
        mapping(after.get("measurement_definition"))
    ):
        return {
            "comparison_status": "not_comparable",
            "reason": "measurement_semantics_changed",
            "before_definition": json_value(before.get("measurement_definition")),
            "after_definition": json_value(after.get("measurement_definition")),
        }

    before_median = float(before["median_ms"])
    after_median = float(after["median_ms"])
    overlap = range_overlap(
        float(before["minimum_ms"]),
        float(before["maximum_ms"]),
        float(after["minimum_ms"]),
        float(after["maximum_ms"]),
    )
    before_coverage = str(before.get("coverage_status") or "partial")
    after_coverage = str(after.get("coverage_status") or "partial")
    complete = before_coverage == "complete" and after_coverage == "complete"
    comparison_status = (
        "descriptive"
        if complete
        else "bounded"
        if before_coverage == after_coverage
        else "coverage_changed"
    )
    result = {
        "comparison_status": comparison_status,
        "before_median_ms": before_median,
        "after_median_ms": after_median,
        "median_delta_ms": after_median - before_median,
        "direction": direction(after_median - before_median),
        "observed_range_overlap": overlap,
        "claim_scope": "observed_cohort_runtime_change_not_stable_speedup",
    }
    if complete and before_median > 0 and after_median > 0:
        ratio = after_median / before_median
        result["median_ratio_after_to_before"] = ratio
        result["median_log2_ratio"] = math.log2(ratio)
    return result


def structural_invariants(
    executions: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    signatures = {
        "query_identity": [],
        "morphology": [],
        "boundary_mechanisms": [],
        "coordinator_regions": [],
    }
    for execution in executions:
        account = mapping(execution.get("account"))
        identity = mapping(execution.get("query_identity"))
        morphology = mapping(account.get("morphology"))
        ledgers = mapping(account.get("ledgers"))
        dataflow = mapping(ledgers.get("dataflow"))
        boundaries = mapping(dataflow.get("typed_boundaries"))
        coordinators = mapping(ledgers.get("coordinators"))
        signatures["query_identity"].append(
            {
                "normalized_sql_hash": identity.get("normalized_sql_hash"),
                "logical_question_id": identity.get("logical_question_id"),
            }
        )
        signatures["morphology"].append(
            {
                "mechanisms": sorted(morphology.get("mechanisms") or []),
                "semantic_scope": morphology.get("semantic_scope"),
            }
        )
        signatures["boundary_mechanisms"].append(
            sorted(str(key) for key in mapping(boundaries.get("rollups")))
        )
        signatures["coordinator_regions"].append(
            sorted(str(key) for key in mapping(coordinators.get("by_region")))
        )

    checks = {}
    for name, values in signatures.items():
        variants = unique_json_values(values)
        checks[name] = {
            "consistent": len(variants) <= 1,
            "variant_count": len(variants),
            "variants": variants,
        }
    return {
        "all_consistent": all(item["consistent"] for item in checks.values()),
        "checks": checks,
        "policy": "signature_consistency_within_state_not_graph_isomorphism",
    }


def runtime_measurement(execution: Mapping[str, Any]) -> Mapping[str, Any] | None:
    account = mapping(execution.get("account"))
    wall_clock = mapping(mapping(account.get("ledgers")).get("wall_clock"))
    value = mapping(wall_clock.get("end_to_end_ms"))
    number = value.get("value")
    if not isinstance(number, (int, float)) or isinstance(number, bool):
        return None
    return value


def definition_key(value: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(
        str(json_value(value.get(field)))
        for field in MEASUREMENT_COMPATIBILITY_FIELDS
    )


def cohort_coverage(observations: Sequence[Mapping[str, Any]], expected: int) -> str:
    if len(observations) != expected:
        return "partial"
    statuses = {str(item.get("coverage_status") or "complete") for item in observations}
    return "complete" if statuses == {"complete"} else "partial"


def range_overlap(
    before_min: float, before_max: float, after_min: float, after_max: float
) -> dict[str, Any]:
    lower = max(before_min, after_min)
    upper = min(before_max, after_max)
    overlap = max(0.0, upper - lower)
    return {
        "overlaps": lower <= upper,
        "overlap_ms": overlap,
        "before_range_ms": [before_min, before_max],
        "after_range_ms": [after_min, after_max],
    }


def direction(delta: float) -> str:
    if delta > 0:
        return "increased"
    if delta < 0:
        return "decreased"
    return "unchanged"


def numeric(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def unique_json_values(values: Sequence[Any]) -> list[Any]:
    result = []
    seen = set()
    for value in values:
        normalized = json_value(value)
        key = str(normalized)
        if key in seen:
            continue
        seen.add(key)
        result.append(normalized)
    return result


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
