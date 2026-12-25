from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from citracer.analysis.accounting import build_execution_account
from citracer.analysis.boundary_accounting import summarize_boundary_records
from citracer.analysis.boundary_contract import BOUNDARY_ALIGNMENT_LEVELS
from citracer.analysis.measurement_contract import with_measurement_definition
from citracer.comparison.episode import execution_by_reference, transition_path_between
from citracer.core.model import TraceContractError, digest, json_value

ACCOUNT_DIFF_SCHEMA = "citracer-account-diff"
DIFF_WORKBENCH_SCHEMA = "citracer-diff-workbench-v1"

MEASUREMENT_COMPATIBILITY_FIELDS = (
    "metric_definition_id",
    "formula_version",
    "unit",
    "scope_semantics",
    "payload_semantics",
    "aggregation_law",
    "measurement_kind",
)


def build_account_diff(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    before_ledgers = mapping(before.get("ledgers"))
    after_ledgers = mapping(after.get("ledgers"))
    ledger_names = sorted(set(before_ledgers) | set(after_ledgers))
    ledgers = {}
    total_changes = 0
    total_not_comparable = 0
    for name in ledger_names:
        comparison = compare_ledger(
            mapping(before_ledgers.get(name)), mapping(after_ledgers.get(name))
        )
        ledgers[name] = comparison
        total_changes += comparison["change_count"]
        total_not_comparable += comparison["not_comparable_count"]

    morphology = compare_morphology(
        mapping(before.get("morphology")), mapping(after.get("morphology"))
    )
    boundary_diff = compare_boundary_ledgers(
        mapping(mapping(before_ledgers.get("dataflow")).get("typed_boundaries")),
        mapping(mapping(after_ledgers.get("dataflow")).get("typed_boundaries")),
    )
    coordinator_diff = compare_coordinator_ledgers(
        mapping(before_ledgers.get("coordinators")),
        mapping(after_ledgers.get("coordinators")),
    )
    distribution_diff = compare_distribution_groups(
        mapping(before_ledgers.get("distribution")),
        mapping(after_ledgers.get("distribution")),
    )
    result = {
        "schema": ACCOUNT_DIFF_SCHEMA,
        "contract_status": "evolving",
        "before_account_id": before.get("account_id"),
        "after_account_id": after.get("account_id"),
        "morphology": morphology,
        "ledgers": ledgers,
        "typed_boundaries": boundary_diff,
        "coordinators": coordinator_diff,
        "distributions": distribution_diff,
        "summary": {
            "changed_value_count": total_changes,
            "not_comparable_value_count": total_not_comparable,
            "morphology_changed": morphology["changed"],
            "changed_boundary_exact_count": boundary_level_changed_count(
                boundary_diff, "exact_entity"
            ),
            "changed_boundary_branch_scope_count": boundary_level_changed_count(
                boundary_diff, "branch_scope"
            ),
            "changed_boundary_semantic_scope_count": boundary_level_changed_count(
                boundary_diff, "semantic_scope"
            ),
            "changed_boundary_rollup_scope_count": boundary_level_changed_count(
                boundary_diff, "rollup_scope"
            ),
            "changed_boundary_mechanism_count": boundary_level_changed_count(
                boundary_diff, "mechanism_only"
            ),
            "changed_coordinator_scope_count": coordinator_diff["changed_scope_count"],
            "shifted_distribution_count": distribution_diff["shifted_group_count"],
        },
        "interpretation": {
            "causal_attribution": "not_claimed",
            "missing_values": "not_converted_to_zero",
            "ratios": (
                "reported only when metric definition, formula version, unit, scope, "
                "payload semantics, aggregation law, measurement kind, and complete "
                "coverage are compatible"
            ),
            "zero_values": "reported as introduced or removed without an arbitrary epsilon",
            "graph_alignment": "not_required_for_accounting_diff",
        },
    }
    result["workbench"] = build_diff_workbench(result)
    result["observations"] = build_account_observations(result)
    result["account_diff_id"] = f"account-diff:{digest(result)}"
    return result


def build_trace_account_diff(
    before_document: Mapping[str, Any], after_document: Mapping[str, Any]
) -> dict[str, Any]:
    return build_account_diff(
        build_execution_account(before_document),
        build_execution_account(after_document),
    )


def build_episode_account_diff(
    episode: Mapping[str, Any], before_ref: str, after_ref: str
) -> dict[str, Any]:
    before = execution_by_reference(episode, before_ref)
    after = execution_by_reference(episode, after_ref)
    before_account = mapping(before.get("account"))
    after_account = mapping(after.get("account"))
    if not before_account or not after_account:
        raise TraceContractError("episode executions must embed execution accounts")
    result = build_account_diff(before_account, after_account)
    before_state_id = str(before.get("state_id"))
    after_state_id = str(after.get("state_id"))
    transition_path = transition_path_between(
        episode, before_state_id, after_state_id
    )
    direct_action = None
    if (
        transition_path["direction"] == "forward"
        and transition_path["transition_count"] == 1
    ):
        direct_action = transition_path["transitions"][0].get("declared_action")
    result["episode"] = {
        "episode_id": episode.get("episode_id"),
        "logical_question_id": episode.get("logical_question_id"),
        "before_state_id": before_state_id,
        "after_state_id": after_state_id,
        "before_execution_id": before.get("execution_id"),
        "after_execution_id": after.get("execution_id"),
        "before_episode_sequence": before.get("episode_sequence"),
        "after_episode_sequence": after.get("episode_sequence"),
        "comparison_kind": episode_comparison_kind(transition_path),
        "declared_action": json_value(direct_action),
        "transition_path": transition_path,
    }
    result["account_diff_id"] = f"account-diff:{digest(result)}"
    return result


def episode_comparison_kind(transition_path: Mapping[str, Any]) -> str:
    count = int(transition_path.get("transition_count") or 0)
    if count == 0:
        return "same_state_repetition"
    if count == 1:
        return "direct_transition"
    return "multi_transition_span"


def compare_ledger(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    before_values = typed_values(before)
    after_values = typed_values(after)
    common = sorted(set(before_values) & set(after_values))
    changes = []
    not_comparable = []
    unchanged_count = 0
    for path in common:
        left = before_values[path]
        right = after_values[path]
        semantics_change = measurement_semantics_change(path, left, right)
        if semantics_change is not None:
            not_comparable.append(semantics_change)
            continue
        change = compare_value(path, left, right)
        if change is None:
            unchanged_count += 1
        else:
            changes.append(change)

    only_before = sorted(set(before_values) - set(after_values))
    only_after = sorted(set(after_values) - set(before_values))
    return {
        "measurements": compare_measurement_matrix(before_values, after_values),
        "changes": changes,
        "change_count": len(changes),
        "unchanged_value_count": unchanged_count,
        "not_comparable": not_comparable,
        "not_comparable_count": len(not_comparable),
        "only_before": only_before,
        "only_after": only_after,
    }


def compare_value(
    path: str, before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any] | None:
    left = before.get("value")
    right = after.get("value")
    before_coverage = str(before.get("coverage_status") or "complete")
    after_coverage = str(after.get("coverage_status") or "complete")
    coverage_comparison = measurement_coverage_comparison(
        before_coverage, after_coverage
    )
    if left == right and coverage_comparison != "coverage_changed":
        return None
    change = {
        "path": path,
        "unit": before.get("unit"),
        "before": json_value(left),
        "after": json_value(right),
        "before_measurement_kind": before.get("measurement_kind"),
        "after_measurement_kind": after.get("measurement_kind"),
        "metric_definition_id": before.get("metric_definition_id"),
        "formula_version": before.get("formula_version"),
        "scope_semantics": json_value(before.get("scope_semantics")),
        "payload_semantics": before.get("payload_semantics"),
        "aggregation_law": before.get("aggregation_law"),
        "before_coverage_status": before_coverage,
        "after_coverage_status": after_coverage,
        "comparison_status": coverage_comparison,
    }
    if left == right:
        change.update(
            {
                "direction": "unchanged",
                "change_kind": "coverage_changed",
            }
        )
        return change
    if numeric(left) and numeric(right):
        left_number = float(left)
        right_number = float(right)
        change["direction"] = "increased" if right_number > left_number else "decreased"
        change["absolute_delta"] = right_number - left_number
        if left_number == 0 and right_number > 0:
            change["change_kind"] = (
                "introduced" if before_coverage == "complete" else change["direction"]
            )
        elif left_number > 0 and right_number == 0:
            change["change_kind"] = (
                "removed" if after_coverage == "complete" else change["direction"]
            )
        elif (
            left_number > 0
            and right_number > 0
            and coverage_comparison == "comparable"
        ):
            change["change_kind"] = change["direction"]
            ratio = right_number / left_number
            change["ratio_after_to_before"] = ratio
            change["log2_ratio"] = math.log2(ratio)
        else:
            change["change_kind"] = change["direction"]
    else:
        change["direction"] = "changed"
        change["change_kind"] = "changed"
    return change


def measurement_semantics_change(
    path: str, before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any] | None:
    changed_fields = [
        field
        for field in MEASUREMENT_COMPATIBILITY_FIELDS
        if json_value(before.get(field)) != json_value(after.get(field))
    ]
    if not changed_fields:
        return None
    return {
        "path": path,
        "reason": "measurement_semantics_changed",
        "change_kind": "measurement_semantics_changed",
        "changed_fields": changed_fields,
        "before": measurement_definition(before),
        "after": measurement_definition(after),
    }


def measurement_definition(measurement: Mapping[str, Any]) -> dict[str, Any]:
    return {
        field: json_value(measurement.get(field))
        for field in MEASUREMENT_COMPATIBILITY_FIELDS
    }


def measurement_coverage_comparison(before: str, after: str) -> str:
    if before != after:
        return "coverage_changed"
    if before != "complete":
        return "bounded"
    return "comparable"


def compare_morphology(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    before_mechanisms = {str(item) for item in before.get("mechanisms", [])}
    after_mechanisms = {str(item) for item in after.get("mechanisms", [])}
    before_scope = before.get("semantic_scope")
    after_scope = after.get("semantic_scope")
    return {
        "changed": before_mechanisms != after_mechanisms or before_scope != after_scope,
        "before_mechanisms": sorted(before_mechanisms),
        "after_mechanisms": sorted(after_mechanisms),
        "added_mechanisms": sorted(after_mechanisms - before_mechanisms),
        "removed_mechanisms": sorted(before_mechanisms - after_mechanisms),
        "semantic_scope_before": before_scope,
        "semantic_scope_after": after_scope,
    }


def typed_values(value: Mapping[str, Any], prefix: str = "") -> dict[str, Mapping[str, Any]]:
    result = {}
    for key, nested in value.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(nested, Mapping) and "value" in nested and "unit" in nested:
            if nested.get("availability") in (None, "observed", "partial"):
                result[path] = normalized_measurement(path, nested)
            continue
        if isinstance(nested, Mapping):
            result.update(typed_values(nested, path))
    return result


def compare_boundary_ledgers(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    levels = {
        level: compare_boundary_level(before, after, level)
        for level in BOUNDARY_ALIGNMENT_LEVELS
    }
    return {
        "alignment": "hierarchical_boundary_accounting",
        "levels": levels,
        "semantics": (
            "Alignment levels are alternative projections of the same boundary "
            "records and must not be added together. Use the strongest level that "
            "remains comparable for the question being asked."
        ),
    }


def compare_boundary_level(
    before: Mapping[str, Any], after: Mapping[str, Any], level: str
) -> dict[str, Any]:
    before_groups = boundary_comparison_groups(before, level)
    after_groups = boundary_comparison_groups(after, level)
    common = sorted(set(before_groups) & set(after_groups))
    matched = []
    changed_scope_count = 0
    for key in common:
        left = before_groups[key]
        right = after_groups[key]
        comparison = compare_flat_values(
            boundary_group_values(left), boundary_group_values(right)
        )
        item = {
            "comparison_key": key,
            "alignment_level": level,
            "boundary_kind": right.get("boundary_kind") or left.get("boundary_kind"),
            "comparison_identity": json_value(
                right.get("comparison_identity") or left.get("comparison_identity")
            ),
            "before_record_count": left.get("record_count"),
            "after_record_count": right.get("record_count"),
            "scope_interpretation": boundary_scope_interpretation(level),
            "measurements": compare_measurement_matrix(
                boundary_group_values(left), boundary_group_values(right)
            ),
            **comparison,
        }
        if comparison["change_count"]:
            changed_scope_count += 1
        matched.append(item)
    return {
        "alignment_level": level,
        "scope_interpretation": boundary_scope_interpretation(level),
        "matched_scopes": matched,
        "matched_scope_count": len(matched),
        "changed_scope_count": changed_scope_count,
        "only_before": [
            boundary_group_descriptor(before_groups[key], availability="only_before")
            for key in sorted(set(before_groups) - set(after_groups))
        ],
        "only_after": [
            boundary_group_descriptor(after_groups[key], availability="only_after")
            for key in sorted(set(after_groups) - set(before_groups))
        ],
    }


def boundary_scope_interpretation(level: str) -> dict[str, Any]:
    if level == "exact_entity":
        attribution = "exact_boundary_identity_preserved"
    else:
        attribution = "individual_boundary_attribution_not_established"
    return {
        "individual_attribution": attribution,
        "unchanged_means": "no_change_in_compatible_measurements_at_this_scope",
        "trace_equality_implied": False,
        "note": (
            "An unchanged aggregate at this alignment level does not imply equal "
            "traces or unchanged lower-level records."
        ),
    }


def boundary_comparison_groups(
    ledger: Mapping[str, Any], level: str
) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for record in ledger.get("records", []):
        if not isinstance(record, Mapping):
            continue
        key = str(mapping(record.get("comparison_keys")).get(level) or "")
        if key:
            groups[key].append(record)
    result = {}
    for key, records in sorted(groups.items()):
        first = records[0]
        result[key] = {
            "comparison_key": key,
            "boundary_kind": first.get("boundary_kind"),
            "comparison_identity": json_value(
                mapping(first.get("comparison_identities")).get(level)
            ),
            **summarize_boundary_records(records),
        }
    return result


def boundary_group_values(group: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    values = typed_values(mapping(group.get("dimensions")), "dimensions")
    values["record_count"] = typed_count(group.get("record_count"))
    for name, value in mapping(group.get("counts")).items():
        values[f"counts.{name}"] = typed_count(value)
    return values


def boundary_group_descriptor(
    group: Mapping[str, Any], *, availability: str
) -> dict[str, Any]:
    values = boundary_group_values(group)
    return {
        "comparison_key": group.get("comparison_key"),
        "boundary_kind": group.get("boundary_kind"),
        "comparison_identity": json_value(group.get("comparison_identity")),
        "record_count": group.get("record_count"),
        "availability": availability,
        "measurements": compare_measurement_matrix(
            values if availability == "only_before" else {},
            values if availability == "only_after" else {},
        ),
    }


def boundary_level_changed_count(diff: Mapping[str, Any], level: str) -> int:
    level_diff = mapping(mapping(diff.get("levels")).get(level))
    only_before = level_diff.get("only_before")
    only_after = level_diff.get("only_after")
    return (
        int(level_diff.get("changed_scope_count") or 0)
        + len(only_before if isinstance(only_before, list) else [])
        + len(only_after if isinstance(only_after, list) else [])
    )


def compare_coordinator_ledgers(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    gac = compare_optional_coordinator_scope(
        mapping(before.get("gac")), mapping(after.get("gac")), role="gac"
    )
    regional_rollups = compare_coordinator_rollups(before, after)
    local_tasks = compare_coordinator_local_tasks(before, after)
    statement_levels = {
        level: compare_regional_statement_level(before, after, level)
        for level in ("exact_entity", "semantic_scope")
    }
    return {
        "alignment": "hierarchical_coordinator_accounting",
        "gac": gac,
        "statement_levels": statement_levels,
        "regional_rollups": regional_rollups,
        "local_tasks": local_tasks,
        "changed_scope_count": int(bool(gac.get("change_count")))
        + int(regional_rollups.get("changed_scope_count") or 0)
        + local_tasks["changed_scope_count"],
        "semantics": (
            "Regional statements are compared individually only when a comparison "
            "key resolves to one statement on each side. Non-unique matches remain "
            "ambiguous and comparison degrades to the regional rollup."
        ),
    }


def compare_coordinator_local_tasks(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    """Compare observed local-root maxima by region, never backend identities or sums."""
    sides = []
    for ledger in (before, after):
        groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for execution_id, entry in sorted(mapping(ledger.get("coordinator_tasks")).items()):
            if isinstance(entry, Mapping):
                region = str(mapping(entry.get("identity")).get("region") or "unknown")
                groups[region].append({**entry, "execution_id": execution_id})
        sides.append(groups)
    left, right = sides
    scopes = []
    for region in sorted(set(left) | set(right)):
        before_roots, after_roots = left[region], right[region]
        before_values = coordinator_local_task_values(before_roots)
        after_values = coordinator_local_task_values(after_roots)
        comparison = compare_flat_values(before_values, after_values)
        scopes.append({
            "scope": f"coordinator_local_tasks:region:{region}",
            "region": region,
            "alignment_level": "rollup_scope",
            "entity_alignment": "not_attempted",
            "availability": "matched" if before_roots and after_roots else "only_before" if before_roots else "only_after",
            "before_root_count": len(before_roots),
            "after_root_count": len(after_roots),
            "before_roots": json_value(before_roots),
            "after_roots": json_value(after_roots),
            "root_count_changed": len(before_roots) != len(after_roots),
            "measurements": compare_measurement_matrix(before_values, after_values),
            **comparison,
        })
    return {
        "alignment": "observed_coordinator_local_task_roots_by_region",
        "scopes": scopes,
        "changed_scope_count": sum(bool(s["change_count"] or s["root_count_changed"]) for s in scopes),
        "total_nonoverlap": None,
        "total_nonoverlap_reason": "Native account lacks interval/disjointness proof; do not sum task roots or add them to regional roots",
        "semantics": (
            "Per-root resources are retained without cross-execution PID or plan-ID matching. "
            "Maxima compare only the recorded local-task root scope in each region, not an "
            "individual task, all coordinator activity, or an additive temp total. Complete "
            "coverage here means all recorded roots supply compatible attributable counters. "
            "Missing local-task sections are not evidence of zero work."
        ),
    }


def coordinator_local_task_values(
    roots: list[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    if not roots:
        return {}
    values = {}
    for field, path in (("root_temp_written_blocks", "local_tasks.temp.written_blocks_max"),
                        ("root_temp_read_blocks", "local_tasks.temp.read_blocks_max")):
        measurements = [mapping(mapping(root.get("plan")).get(field)) for root in roots]
        definitions = {digest(measurement_definition(item)) for item in measurements}
        complete = len(definitions) == 1 and all(
            root.get("ownership_status") == "unique" and root.get("regional_execution_id")
            and mapping(root.get("identity")).get("region")
            and item.get("coverage_status") == "complete"
            and item.get("availability") == "observed"
            and item.get("metric_definition_id") and item.get("formula_version")
            and item.get("unit") == "blocks" and item.get("scope_semantics")
            and item.get("aggregation_law") == "nonadditive"
            and numeric(item.get("value")) and math.isfinite(item["value"]) and item["value"] >= 0
            for root, item in zip(roots, measurements)
        )
        # Retain the input definition discriminator so a formula/unit change cannot
        # be hidden by the regional maximum's stable output definition.
        values[path] = with_measurement_definition(
            {
                "value": max(item["value"] for item in measurements) if complete else None,
                "unit": "blocks", "measurement_kind": "derived",
                "availability": "observed" if complete else "missing",
                "coverage_status": "complete" if complete else "partial",
                "coverage_scope": "all_recorded_coordinator_local_task_roots_in_region",
                "source_count": len(roots),
                "source_execution_ids": [root.get("execution_id") for root in roots],
            },
            metric_definition_id=f"coordinator.local_tasks.{field}.maximum.v1",
            scope_semantics="observed_coordinator_local_task_roots_by_region",
            payload_semantics="plan_root_buffer_counter_definitions:" + ",".join(sorted(definitions)),
            aggregation_law="maximum_not_sum",
        )
    return values


def compare_optional_coordinator_scope(
    before: Mapping[str, Any], after: Mapping[str, Any], *, role: str
) -> dict[str, Any]:
    if not before and not after:
        return {
            "availability": "not_applicable",
            "measurements": [],
            "change_count": 0,
        }
    if not before:
        values = coordinator_values(after, role=role)
        return {
            "availability": "only_after",
            "measurements": compare_measurement_matrix({}, values),
            "change_count": len(values),
        }
    if not after:
        values = coordinator_values(before, role=role)
        return {
            "availability": "only_before",
            "measurements": compare_measurement_matrix(values, {}),
            "change_count": len(values),
        }
    return {
        "availability": "matched",
        "measurements": compare_measurement_matrix(
            coordinator_values(before, role=role),
            coordinator_values(after, role=role),
        ),
        **compare_flat_values(
            coordinator_values(before, role=role),
            coordinator_values(after, role=role),
        ),
    }


def compare_coordinator_rollups(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    before_scopes = {
        f"region:{region}": coordinator_values(entry, role="region_rollup")
        for region, entry in sorted(mapping(before.get("by_region")).items())
        if isinstance(entry, Mapping)
    }
    after_scopes = {
        f"region:{region}": coordinator_values(entry, role="region_rollup")
        for region, entry in sorted(mapping(after.get("by_region")).items())
        if isinstance(entry, Mapping)
    }
    matched = []
    changed_scope_count = 0
    for scope in sorted(set(before_scopes) & set(after_scopes)):
        comparison = compare_flat_values(before_scopes[scope], after_scopes[scope])
        changed_scope_count += int(bool(comparison["change_count"]))
        matched.append(
            {
                "scope": scope,
                "measurements": compare_measurement_matrix(
                    before_scopes[scope], after_scopes[scope]
                ),
                **comparison,
            }
        )
    return {
        "alignment_level": "rollup_scope",
        "matched_scopes": matched,
        "matched_scope_count": len(matched),
        "changed_scope_count": changed_scope_count,
        "only_before": [
            coordinator_rollup_descriptor(
                scope, before_scopes[scope], availability="only_before"
            )
            for scope in sorted(set(before_scopes) - set(after_scopes))
        ],
        "only_after": [
            coordinator_rollup_descriptor(
                scope, after_scopes[scope], availability="only_after"
            )
            for scope in sorted(set(after_scopes) - set(before_scopes))
        ],
    }


def coordinator_rollup_descriptor(
    scope: str,
    values: Mapping[str, Mapping[str, Any]],
    *,
    availability: str,
) -> dict[str, Any]:
    return {
        "scope": scope,
        "availability": availability,
        "measurements": compare_measurement_matrix(
            values if availability == "only_before" else {},
            values if availability == "only_after" else {},
        ),
    }


def compare_regional_statement_level(
    before: Mapping[str, Any], after: Mapping[str, Any], level: str
) -> dict[str, Any]:
    before_groups = regional_statement_groups(before, level)
    after_groups = regional_statement_groups(after, level)
    matched = []
    ambiguous = []
    changed_scope_count = 0
    for key in sorted(set(before_groups) & set(after_groups)):
        left = before_groups[key]
        right = after_groups[key]
        if len(left) != 1 or len(right) != 1:
            ambiguous.append(
                {
                    "comparison_key": key,
                    "alignment_level": level,
                    "before_statement_count": len(left),
                    "after_statement_count": len(right),
                    "reason": "non_unique_regional_statement_scope",
                    "fallback_alignment": "rollup_scope",
                }
            )
            continue
        comparison = compare_flat_values(
            coordinator_values(left[0], role="regional_statement"),
            coordinator_values(right[0], role="regional_statement"),
        )
        changed_scope_count += int(bool(comparison["change_count"]))
        matched.append(
            {
                "comparison_key": key,
                "alignment_level": level,
                "comparison_identity": json_value(
                    mapping(right[0].get("comparison_identities")).get(level)
                    or mapping(left[0].get("comparison_identities")).get(level)
                ),
                "before_execution_id": left[0].get("execution_id"),
                "after_execution_id": right[0].get("execution_id"),
                "measurements": compare_measurement_matrix(
                    coordinator_values(left[0], role="regional_statement"),
                    coordinator_values(right[0], role="regional_statement"),
                ),
                **comparison,
            }
        )
    return {
        "alignment_level": level,
        "matched_statements": matched,
        "matched_statement_count": len(matched),
        "changed_statement_count": changed_scope_count,
        "ambiguous": ambiguous,
        "ambiguous_count": len(ambiguous),
        "only_before": [
            regional_statement_group_descriptor(key, before_groups[key], level)
            for key in sorted(set(before_groups) - set(after_groups))
        ],
        "only_after": [
            regional_statement_group_descriptor(key, after_groups[key], level)
            for key in sorted(set(after_groups) - set(before_groups))
        ],
    }


def regional_statement_groups(
    ledger: Mapping[str, Any], level: str
) -> dict[str, list[Mapping[str, Any]]]:
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for entry in mapping(ledger.get("regional")).values():
        if not isinstance(entry, Mapping):
            continue
        key = str(mapping(entry.get("comparison_keys")).get(level) or "")
        if key:
            groups[key].append(entry)
    return dict(groups)


def regional_statement_group_descriptor(
    key: str, entries: list[Mapping[str, Any]], level: str
) -> dict[str, Any]:
    first = entries[0]
    return {
        "comparison_key": key,
        "alignment_level": level,
        "comparison_identity": json_value(
            mapping(first.get("comparison_identities")).get(level)
        ),
        "statement_count": len(entries),
    }


def coordinator_values(
    scope: Mapping[str, Any], *, role: str
) -> dict[str, Mapping[str, Any]]:
    values: dict[str, Mapping[str, Any]] = {}
    incoming_name = (
        "incoming_region_boundaries"
        if role == "gac"
        else "incoming_task_boundaries"
    )
    incoming = mapping(scope.get(incoming_name))
    outgoing = mapping(scope.get("outgoing_gac_boundaries"))
    copy_measurement(values, "input.rows", incoming, "dimensions", "rows")
    copy_measurement(values, "input.bytes", incoming, "dimensions", "bytes")
    copy_measurement(values, "output.rows", scope, "root_output_rows")
    if outgoing:
        copy_measurement(values, "region_to_gac.rows", outgoing, "dimensions", "rows")
        copy_measurement(values, "region_to_gac.bytes", outgoing, "dimensions", "bytes")
    all_roots = mapping(scope.get("coordinator_plan_root_resources"))
    if role != "gac" and all_roots:
        # Regional coordinator: the headline temp value covers every local plan
        # root (outer, Citus internal stages, local tasks); components stay visible.
        copy_measurement(values, "temp.written_blocks", all_roots, "temp_written_blocks")
        copy_measurement(values, "temp.read_blocks", all_roots, "temp_read_blocks")
        components = mapping(all_roots.get("components"))
        for component, prefix in (
            ("outer_plans", "temp.outer"),
            ("internal_stages", "temp.internal_stages"),
            ("local_tasks", "temp.local_tasks"),
        ):
            copy_measurement(
                values,
                f"{prefix}.written_blocks",
                mapping(components.get(component)),
                "temp_written_blocks",
            )
    else:
        copy_measurement(
            values,
            "temp.written_blocks",
            mapping(scope.get("statement_root_resources")),
            "temp_written_blocks",
        )
        copy_measurement(
            values,
            "temp.read_blocks",
            mapping(scope.get("statement_root_resources")),
            "temp_read_blocks",
        )

    if role == "gac":
        copy_measurement(values, "elapsed_ms", scope, "statement_elapsed_ms")
        values["dispatch.fdw_branch_count"] = typed_count(scope.get("fdw_branch_count"))
    elif role == "region_rollup":
        elapsed = mapping(scope.get("statement_elapsed_distribution_ms"))
        if numeric(elapsed.get("p50")):
            values["elapsed_p50_ms"] = typed_measurement(
                elapsed.get("p50"), "milliseconds", "derived"
            )
        if numeric(elapsed.get("maximum")):
            values["elapsed_max_ms"] = typed_measurement(
                elapsed.get("maximum"), "milliseconds", "derived"
            )
        values["dispatch.planned_task_count"] = typed_count(scope.get("planned_task_count"))
        values["dispatch.observed_task_count"] = typed_count(
            scope.get("observed_task_boundary_count")
        )
    else:
        copy_measurement(values, "elapsed_ms", scope, "statement_elapsed_ms")
        values["dispatch.planned_task_count"] = typed_count(
            scope.get("planned_task_count")
        )
        values["dispatch.observed_task_count"] = typed_count(
            scope.get("observed_task_boundary_count")
        )

    evidence = mapping(scope.get("operator_evidence"))
    for name in (
        "sort_operator_count",
        "external_sort_operator_count",
        "hash_operator_count",
        "multi_batch_hash_operator_count",
        "candidate_blocking_operator_count",
    ):
        values[f"operators.{name}"] = typed_count(evidence.get(name))
    for name in ("max_sort_space_kb", "max_hash_batches", "max_hash_memory_kb"):
        copy_measurement(values, f"operators.{name}", evidence, name)
    return {key: value for key, value in values.items() if value.get("value") is not None}


def copy_measurement(
    output: dict[str, Mapping[str, Any]],
    path: str,
    source: Mapping[str, Any],
    *nested_path: str,
) -> None:
    value: Any = source
    for name in nested_path:
        value = mapping(value).get(name)
    measurement = mapping(value)
    if measurement.get("value") is not None and measurement.get("unit"):
        output[path] = measurement


def compare_distribution_groups(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    before_groups = comparison_group_index(before)
    after_groups = comparison_group_index(after)
    common = sorted(set(before_groups) & set(after_groups))
    matched = []
    shifted = 0
    for comparison_id in common:
        left = before_groups[comparison_id]
        right = after_groups[comparison_id]
        scalar = compare_flat_values(
            typed_values(mapping(left.get("dimensions"))),
            typed_values(mapping(right.get("dimensions"))),
        )
        share_changes = distribution_share_changes(left, right)
        is_shifted = any(
            numeric(item.get("total_variation_distance"))
            and float(item["total_variation_distance"]) > 1e-12
            for item in share_changes
        )
        if is_shifted:
            shifted += 1
        matched.append(
            {
                "comparison_id": comparison_id,
                "comparison_kind": right.get("comparison_kind") or left.get("comparison_kind"),
                "scope": json_value(right.get("scope") or left.get("scope")),
                "entity_set": distribution_entity_set_comparison(left, right),
                "summary_changes": scalar["changes"],
                "summary_change_count": scalar["change_count"],
                "share_changes": share_changes,
                "shifted": is_shifted,
            }
        )
    return {
        "alignment": "operationally_comparable_sibling_groups",
        "matched_groups": matched,
        "matched_group_count": len(matched),
        "shifted_group_count": shifted,
        "only_before": [
            distribution_group_descriptor(
                before_groups[comparison_id], availability="only_before"
            )
            for comparison_id in sorted(set(before_groups) - set(after_groups))
        ],
        "only_after": [
            distribution_group_descriptor(
                after_groups[comparison_id], availability="only_after"
            )
            for comparison_id in sorted(set(after_groups) - set(before_groups))
        ],
    }


def comparison_group_index(ledger: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {
        str(item.get("comparison_id")): item
        for item in ledger.get("comparison_groups", [])
        if isinstance(item, Mapping) and item.get("comparison_id")
    }


def distribution_group_descriptor(
    group: Mapping[str, Any], *, availability: str
) -> dict[str, Any]:
    return {
        "comparison_id": group.get("comparison_id"),
        "comparison_kind": group.get("comparison_kind"),
        "scope": json_value(group.get("scope")),
        "availability": availability,
        "entity_count": len(mapping(group.get("entities"))),
        "coverage_status": group.get("coverage_status"),
    }


def distribution_share_changes(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> list[dict[str, Any]]:
    left_entities = mapping(before.get("entities"))
    right_entities = mapping(after.get("entities"))
    entity_union = sorted(set(left_entities) | set(right_entities))
    dimensions = sorted(
        {
            str(name)
            for entity in [*left_entities.values(), *right_entities.values()]
            if isinstance(entity, Mapping)
            for name in mapping(entity.get("dimensions"))
        }
    )
    result = []
    for dimension in dimensions:
        left = entity_dimension_values(left_entities, dimension)
        right = entity_dimension_values(right_entities, dimension)
        if left is None or right is None:
            continue
        before_coverage = distribution_dimension_coverage(before, dimension)
        after_coverage = distribution_dimension_coverage(after, dimension)
        left_total = sum(left.values())
        right_total = sum(right.values())
        base = {
            "dimension": dimension,
            "before_total": left_total,
            "after_total": right_total,
            "absolute_total_delta": right_total - left_total,
            "before_coverage_status": before_coverage,
            "after_coverage_status": after_coverage,
        }
        if before_coverage != "complete" or after_coverage != "complete":
            result.append(
                {
                    **base,
                    "comparison_status": "evidence_incomplete",
                    "total_variation_distance": None,
                }
            )
            continue
        if left_total <= 0 or right_total <= 0:
            result.append(
                {
                    **base,
                    "comparison_status": "undefined_zero_total",
                    "total_variation_distance": None,
                }
            )
            continue
        left_shares = {key: left.get(key, 0.0) / left_total for key in entity_union}
        right_shares = {key: right.get(key, 0.0) / right_total for key in entity_union}
        distance = 0.5 * sum(
            abs(left_shares[key] - right_shares[key]) for key in entity_union
        )
        result.append(
            {
                **base,
                "comparison_status": "comparable",
                "total_ratio": right_total / left_total,
                "total_variation_distance": distance,
                "largest_share_change": max(
                    (
                        {
                            "entity_id": key,
                            "before_share": left_shares[key],
                            "after_share": right_shares[key],
                            "absolute_share_delta": right_shares[key] - left_shares[key],
                        }
                        for key in entity_union
                    ),
                    key=lambda item: abs(item["absolute_share_delta"]),
                ),
            }
        )
    return result


def distribution_entity_set_comparison(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    left = set(mapping(before.get("entities")))
    right = set(mapping(after.get("entities")))
    complete = (
        before.get("coverage_status") == "complete"
        and after.get("coverage_status") == "complete"
    )
    union = left | right
    return {
        "status": "same" if left == right else "changed" if complete else "evidence_incomplete",
        "before_count": len(left),
        "after_count": len(right),
        "only_before": sorted(left - right),
        "only_after": sorted(right - left),
        "jaccard": (
            len(left & right) / len(union) if complete and union else 1.0 if complete else None
        ),
        "interpretation": (
            "placement_changed"
            if complete and left != right
            else "placement_unchanged"
            if complete
            else "placement_evidence_incomplete"
        ),
    }


def distribution_dimension_coverage(group: Mapping[str, Any], dimension: str) -> str:
    if group.get("coverage_status") != "complete":
        return str(group.get("coverage_status") or "partial")
    summary = mapping(mapping(group.get("dimensions")).get(dimension))
    values = mapping(summary.get("values"))
    total = mapping(values.get("sum"))
    return str(total.get("coverage_status") or group.get("coverage_status") or "partial")


def entity_dimension_values(
    entities: Mapping[str, Any], dimension: str
) -> dict[str, float] | None:
    result = {}
    for entity_id, entity in entities.items():
        measurement = mapping(mapping(entity).get("dimensions")).get(dimension)
        value = mapping(measurement).get("value")
        if not numeric(value) or float(value) < 0:
            return None
        result[str(entity_id)] = float(value)
    return result


def compare_flat_values(
    before: Mapping[str, Mapping[str, Any]],
    after: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    before = normalized_measurement_map(before)
    after = normalized_measurement_map(after)
    changes = []
    not_comparable = []
    unchanged = 0
    for path in sorted(set(before) & set(after)):
        left = before[path]
        right = after[path]
        semantics_change = measurement_semantics_change(path, left, right)
        if semantics_change is not None:
            not_comparable.append(semantics_change)
            continue
        change = compare_value(path, left, right)
        if change is None:
            unchanged += 1
        else:
            changes.append(change)
    return {
        "changes": changes,
        "change_count": len(changes),
        "unchanged_value_count": unchanged,
        "not_comparable": not_comparable,
        "not_comparable_count": len(not_comparable),
        "only_before": sorted(set(before) - set(after)),
        "only_after": sorted(set(after) - set(before)),
    }


def compare_measurement_matrix(
    before: Mapping[str, Mapping[str, Any]],
    after: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Return every measurement slot, including unchanged and unavailable peers."""
    before = normalized_measurement_map(before)
    after = normalized_measurement_map(after)
    rows = []
    for path in sorted(set(before) | set(after)):
        left = before.get(path)
        right = after.get(path)
        if left is None:
            rows.append(
                {
                    "path": path,
                    "slot_id": f"execution-account-slot:{path}",
                    "status": "only_after",
                    "before": None,
                    "after": json_value(mapping(right).get("value")),
                    "unit": mapping(right).get("unit"),
                    "metric_definition_id": mapping(right).get("metric_definition_id"),
                    "after_definition": measurement_definition(mapping(right)),
                    "after_coverage_status": mapping(right).get("coverage_status"),
                }
            )
            continue
        if right is None:
            rows.append(
                {
                    "path": path,
                    "slot_id": f"execution-account-slot:{path}",
                    "status": "only_before",
                    "before": json_value(mapping(left).get("value")),
                    "after": None,
                    "unit": mapping(left).get("unit"),
                    "metric_definition_id": mapping(left).get("metric_definition_id"),
                    "before_definition": measurement_definition(mapping(left)),
                    "before_coverage_status": mapping(left).get("coverage_status"),
                }
            )
            continue
        semantics_change = measurement_semantics_change(path, left, right)
        if semantics_change is not None:
            rows.append(
                {
                    "path": path,
                    "slot_id": f"execution-account-slot:{path}",
                    "status": "not_comparable",
                    "before": json_value(left.get("value")),
                    "after": json_value(right.get("value")),
                    "unit": left.get("unit"),
                    "reason": semantics_change.get("reason"),
                    "change_kind": semantics_change.get("change_kind"),
                    "changed_fields": json_value(
                        semantics_change.get("changed_fields") or []
                    ),
                    "before_definition": json_value(
                        semantics_change.get("before") or {}
                    ),
                    "after_definition": json_value(
                        semantics_change.get("after") or {}
                    ),
                }
            )
            continue
        change = compare_value(path, left, right)
        if change is None:
            before_coverage = str(left.get("coverage_status") or "complete")
            after_coverage = str(right.get("coverage_status") or "complete")
            rows.append(
                {
                    "path": path,
                    "slot_id": f"execution-account-slot:{path}",
                    "status": "unchanged",
                    "before": json_value(left.get("value")),
                    "after": json_value(right.get("value")),
                    "unit": left.get("unit"),
                    "metric_definition_id": left.get("metric_definition_id"),
                    "before_coverage_status": before_coverage,
                    "after_coverage_status": after_coverage,
                    "comparison_status": measurement_coverage_comparison(
                        before_coverage, after_coverage
                    ),
                }
            )
        else:
            rows.append(
                {
                    "slot_id": f"execution-account-slot:{path}",
                    "status": "changed",
                    **change,
                }
            )
    return [with_workbench_display_name(row) for row in rows]


WORKBENCH_MEASUREMENT_LABELS = {
    "end_to_end_ms": "End-to-end runtime",
    "envelope_span_ms": "Wall-clock envelope",
    "occupied_span_ms": "Occupied wall-clock span",
    "overlapped_occupied_span_ms": "Overlapped wall-clock span",
    "summed_statement_elapsed_ms": "Summed statement elapsed",
    "average_live_statement_concurrency": "Average live statements",
    "peak_overlapping_statements": "Peak overlapping statements",
    "input.rows": "Input rows",
    "input.bytes": "Input payload",
    "output.rows": "Final output rows",
    "region_to_gac.rows": "Rows sent to GAC",
    "region_to_gac.bytes": "Payload sent to GAC",
    "temp.written_blocks": "Temp blocks written",
    "temp.read_blocks": "Temp blocks read",
    "local_tasks.temp.written_blocks_max": "Coordinator-local task root temp writes (maximum)",
    "local_tasks.temp.read_blocks_max": "Coordinator-local task root temp reads (maximum)",
    "elapsed_ms": "Statement elapsed",
    "elapsed_p50_ms": "Typical statement elapsed (p50)",
    "elapsed_max_ms": "Longest statement elapsed",
    "dispatch.fdw_branch_count": "FDW branches",
    "dispatch.planned_task_count": "Planned Citus tasks",
    "dispatch.observed_task_count": "Observed Citus task results",
    "statement_temp_written_blocks_max": "Maximum statement temp writes",
    "statement_temp_read_blocks_max": "Maximum statement temp reads",
    "statement_spill_count": "Statements with temp I/O",
    "spill_operator_count": "Operators with spill evidence",
    "max_operator_temp_written_blocks": "Maximum operator temp writes",
    "external_sort_operator_count": "External sort operators",
    "multi_batch_hash_operator_count": "Multi-batch hash operators",
    "candidate_blocking_operator_count": "Candidate blocking operators",
    "sort_operator_count": "Sort operators",
    "hash_operator_count": "Hash operators",
    "max_sort_space_kb": "Maximum sort space",
    "max_hash_batches": "Maximum hash batches",
    "max_hash_memory_kb": "Maximum hash memory",
    "bytes": "Payload bytes",
    "rows": "Rows",
    "counts.fdw_branch_count": "FDW branches",
    "counts.task_result_count": "Citus task results",
    "record_count": "Boundary records",
}


def with_workbench_display_name(row: Mapping[str, Any]) -> dict[str, Any]:
    result = dict(row)
    path = str(result.get("path") or "measurement")
    if result.get("metric_definition_id") == (
        "fdw.application_stream_received_bytes.v1"
    ):
        result["display_name"] = "Application-stream bytes"
    else:
        result["display_name"] = workbench_measurement_label(path)
    return result


def workbench_measurement_label(path: str) -> str:
    normalized = path.removeprefix("dimensions.").removeprefix("values.")
    scoped_labels = {
        "scopes.regional.": "Regional",
        "scopes.worker_tasks.": "Worker-task",
    }
    scope_prefix = next(
        (prefix for prefix in scoped_labels if normalized.startswith(prefix)),
        None,
    )
    scope_label = scoped_labels.get(scope_prefix or "")
    direct = WORKBENCH_MEASUREMENT_LABELS.get(normalized)
    if direct:
        return direct
    leaf = normalized.rsplit(".", 1)[-1]
    direct = WORKBENCH_MEASUREMENT_LABELS.get(leaf)
    if direct:
        return f"{scope_label} {direct.lower()}" if scope_label else direct
    words = leaf.replace("_", " ").split()
    acronyms = {"fdw": "FDW", "gac": "GAC", "tcp": "TCP", "io": "I/O"}
    return " ".join(acronyms.get(word.lower(), word.capitalize()) for word in words)


def normalized_measurement_map(
    values: Mapping[str, Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    return {
        str(path): normalized_measurement(str(path), mapping(value))
        for path, value in values.items()
    }


def normalized_measurement(
    path: str, measurement: Mapping[str, Any]
) -> dict[str, Any]:
    """Supply a stable definition for accounting fields that predate the catalog."""
    result = dict(measurement)
    result.setdefault("metric_definition_id", f"execution_account.{path}.v1")
    result.setdefault("formula_version", "v1")
    return result


def build_diff_workbench(diff: Mapping[str, Any]) -> dict[str, Any]:
    """Project accounting diff into fixed, non-narrative workbench sections."""
    ledgers = mapping(diff.get("ledgers"))
    morphology = mapping(diff.get("morphology"))
    before_mechanisms = {str(item) for item in morphology.get("before_mechanisms", [])}
    after_mechanisms = {str(item) for item in morphology.get("after_mechanisms", [])}
    mechanism_rows = [
        {
            "mechanism_id": mechanism,
            "before": mechanism in before_mechanisms,
            "after": mechanism in after_mechanisms,
            "status": (
                "unchanged"
                if (mechanism in before_mechanisms) == (mechanism in after_mechanisms)
                else "introduced"
                if mechanism in after_mechanisms
                else "removed"
            ),
        }
        for mechanism in sorted(before_mechanisms | after_mechanisms)
    ]

    boundary_diff = mapping(diff.get("typed_boundaries"))
    boundary_levels = mapping(boundary_diff.get("levels"))
    boundary_level_name = next(
        (
            name
            for name in ("semantic_scope", "rollup_scope", "mechanism_only", "exact_entity")
            if boundary_level_has_scopes(mapping(boundary_levels.get(name)))
        ),
        "semantic_scope",
    )
    boundary_level = mapping(boundary_levels.get(boundary_level_name))

    coordinators = mapping(diff.get("coordinators"))
    coordinator_scopes = []
    gac = mapping(coordinators.get("gac"))
    if gac.get("availability") != "not_applicable":
        coordinator_scopes.append(
            {
                "scope_id": "gac",
                "scope_kind": "gac",
                "availability": gac.get("availability"),
                "measurements": json_value(gac.get("measurements") or []),
            }
        )
    for scope in mapping(coordinators.get("regional_rollups")).get("matched_scopes", []):
        if isinstance(scope, Mapping):
            coordinator_scopes.append(
                {
                    "scope_id": scope.get("scope"),
                    "scope_kind": "regional_rollup",
                    "availability": "matched",
                    "measurements": json_value(scope.get("measurements") or []),
                }
            )
    for availability in ("only_before", "only_after"):
        for scope in mapping(coordinators.get("regional_rollups")).get(
            availability, []
        ):
            if isinstance(scope, Mapping):
                coordinator_scopes.append(
                    {
                        "scope_id": scope.get("scope"),
                        "scope_kind": "regional_rollup",
                        "availability": availability,
                        "measurements": json_value(scope.get("measurements") or []),
                    }
                )

    for scope in mapping(coordinators.get("local_tasks")).get("scopes", []):
        coordinator_scopes.append({
            **json_value(scope),
            "scope_id": scope.get("scope"),
            "scope_kind": "coordinator_local_tasks",
        })

    workbench = {
        "schema": DIFF_WORKBENCH_SCHEMA,
        "section_order": [
            "mechanisms",
            "boundaries",
            "materialization",
            "distribution",
            "coordinators",
            "outcome",
            "elapsed_occupancy",
        ],
        "sections": {
            "outcome": {
                "kind": "measurement_matrix",
                "measurements": json_value(
                    mapping(ledgers.get("wall_clock")).get("measurements") or []
                ),
            },
            "elapsed_occupancy": {
                "kind": "measurement_matrix",
                "measurements": json_value(
                    mapping(ledgers.get("elapsed_occupancy")).get("measurements") or []
                ),
            },
            "mechanisms": {"kind": "enum_matrix", "rows": mechanism_rows},
            "boundaries": {
                "kind": "scoped_measurement_matrix",
                "alignment_level": boundary_level_name,
                "scopes": json_value(
                    [
                        *(boundary_level.get("matched_scopes") or []),
                        *(boundary_level.get("only_before") or []),
                        *(boundary_level.get("only_after") or []),
                    ]
                ),
                "only_before": json_value(boundary_level.get("only_before") or []),
                "only_after": json_value(boundary_level.get("only_after") or []),
            },
            "coordinators": {
                "kind": "scoped_measurement_matrix",
                "scopes": coordinator_scopes,
            },
            "distribution": {
                "kind": "distribution_matrix",
                "groups": json_value(
                    mapping(diff.get("distributions")).get("matched_groups") or []
                ),
                "only_before": json_value(
                    mapping(diff.get("distributions")).get("only_before") or []
                ),
                "only_after": json_value(
                    mapping(diff.get("distributions")).get("only_after") or []
                ),
            },
            "materialization": {
                "kind": "measurement_matrix",
                "measurements": json_value(
                    mapping(ledgers.get("materialization")).get("measurements") or []
                ),
            },
        },
        "interpretation": {
            "layout": "fixed_sections",
            "review_order": "physical_account_before_timing_context",
            "repeat_support": "unavailable_for_single_execution_pair",
            "narrative_observations": "not_used",
            "missing_values": "not_converted_to_zero",
        },
    }
    workbench["headline"] = build_workbench_headline(workbench, diff)
    workbench["summary"] = diff_workbench_summary(workbench)
    return workbench


def build_workbench_headline(
    workbench: Mapping[str, Any], diff: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Select four stable, non-causal comparison summaries.

    A missing source remains unavailable. Temp I/O deliberately reports the
    largest changed statement-root scope instead of adding inclusive operator
    values. Region-to-GAC bytes come from the mechanism-level typed graph cut.
    """
    sections = mapping(workbench.get("sections"))
    runtime = first_measurement(
        mapping(sections.get("outcome")).get("measurements", []),
        "end_to_end_ms",
    )

    temp_candidates: list[tuple[str, Mapping[str, Any]]] = []
    for scope in mapping(sections.get("coordinators")).get("scopes", []):
        if not isinstance(scope, Mapping):
            continue
        row = first_measurement(scope.get("measurements", []), "temp.written_blocks")
        if row:
            temp_candidates.append((str(scope.get("scope_id") or "coordinator"), row))
    materialization_temp = first_measurement(
        mapping(sections.get("materialization")).get("measurements", []),
        "values.statement_temp_written_blocks_max",
    )
    if materialization_temp:
        temp_candidates.append(
            ("all captured statement roots", materialization_temp)
        )
    temp_scope, temp = preferred_changed_measurement(temp_candidates)

    region_to_gac = mechanism_boundary_measurement(diff, "region_to_gac", "dimensions.bytes")
    distribution = largest_distribution_shift(diff)
    temp_detail = temp_measurement_detail(temp_scope, temp)
    return [
        headline_measurement(
            "region_to_gac_bytes",
            "Region → GAC stream bytes",
            region_to_gac,
            detail=(
                "Observed PostgreSQL application-stream bytes, including protocol "
                "and TLS framing"
            ),
        ),
        headline_measurement(
            "temp_writes",
            "Statement temp writes",
            temp,
            detail=temp_detail,
        ),
        distribution,
        headline_measurement(
            "runtime",
            "End-to-end runtime",
            runtime,
            detail="Observed outcome for this captured pair; repeat range unavailable",
        ),
    ]


def temp_measurement_detail(
    scope: str | None, measurement: Mapping[str, Any] | None
) -> str:
    if not measurement or not scope:
        return "Statement-root temp-write evidence unavailable"
    before = measurement.get("before")
    after = measurement.get("after")
    if measurement.get("status") != "unchanged":
        return f"Largest changed statement-root scope: {scope}"
    if numeric(before) and numeric(after) and float(before) == 0 and float(after) == 0:
        return "No statement-root temp writes observed in either execution"
    return f"Statement-root temp writes unchanged at scope: {scope}"


def headline_measurement(
    headline_id: str,
    label: str,
    measurement: Mapping[str, Any] | None,
    *,
    detail: str,
) -> dict[str, Any]:
    if not measurement:
        return {
            "headline_id": headline_id,
            "label": label,
            "status": "unavailable",
            "detail": detail,
        }
    return {
        "headline_id": headline_id,
        "label": label,
        "status": measurement.get("status") or "unchanged",
        "before": json_value(measurement.get("before")),
        "after": json_value(measurement.get("after")),
        "unit": measurement.get("unit"),
        "absolute_delta": json_value(measurement.get("absolute_delta")),
        "ratio_after_to_before": json_value(
            measurement.get("ratio_after_to_before")
        ),
        "change_kind": measurement.get("change_kind"),
        "comparison_status": measurement.get("comparison_status"),
        "detail": detail,
        "source_slot_id": measurement.get("slot_id"),
    }


def first_measurement(
    measurements: Any, path: str
) -> Mapping[str, Any] | None:
    return next(
        (
            item
            for item in measurements or []
            if isinstance(item, Mapping) and item.get("path") == path
        ),
        None,
    )


def preferred_changed_measurement(
    candidates: list[tuple[str, Mapping[str, Any]]],
) -> tuple[str | None, Mapping[str, Any] | None]:
    if not candidates:
        return None, None
    changed = [item for item in candidates if item[1].get("status") != "unchanged"]
    pool = changed or candidates
    return max(
        pool,
        key=lambda item: abs(float(item[1].get("absolute_delta") or 0))
        if numeric(item[1].get("absolute_delta"))
        else max(
            float(item[1].get("before") or 0),
            float(item[1].get("after") or 0),
        ),
    )


def mechanism_boundary_measurement(
    diff: Mapping[str, Any], boundary_kind: str, path: str
) -> Mapping[str, Any] | None:
    level = mapping(
        mapping(mapping(diff.get("typed_boundaries")).get("levels")).get(
            "mechanism_only"
        )
    )
    for scope in [
        *(level.get("matched_scopes") or []),
        *(level.get("only_before") or []),
        *(level.get("only_after") or []),
    ]:
        if isinstance(scope, Mapping) and scope.get("boundary_kind") == boundary_kind:
            return first_measurement(scope.get("measurements", []), path)
    return None


def largest_distribution_shift(diff: Mapping[str, Any]) -> dict[str, Any]:
    workload_dimensions = {
        "input_rows",
        "output_rows",
        "transferred_bytes",
        "temp_bytes",
    }
    candidates = []
    for group in mapping(diff.get("distributions")).get("matched_groups", []):
        if not isinstance(group, Mapping):
            continue
        for change in group.get("share_changes", []):
            if not isinstance(change, Mapping):
                continue
            if change.get("dimension") not in workload_dimensions:
                continue
            if change.get("comparison_status") != "comparable":
                continue
            distance = change.get("total_variation_distance")
            if numeric(distance):
                candidates.append((float(distance), group, change))
    if not candidates:
        return {
            "headline_id": "distribution_shift",
            "label": "Largest workload share shift",
            "status": "unavailable",
            "detail": "No complete comparable sibling distribution",
        }
    distance, group, change = max(candidates, key=lambda item: item[0])
    return {
        "headline_id": "distribution_shift",
        "label": "Largest workload share shift",
        "status": "changed" if distance > 1e-12 else "unchanged",
        "value": distance,
        "unit": "ratio",
        "detail": " · ".join(
            filter(
                None,
                (
                    str(mapping(group.get("scope")).get("region") or "").upper(),
                    str(group.get("comparison_kind") or "").replace("_", " "),
                    str(change.get("dimension") or "").replace("_", " "),
                ),
            )
        ),
        "comparison_status": change.get("comparison_status"),
        "source_comparison_id": group.get("comparison_id"),
    }


def diff_workbench_summary(workbench: Mapping[str, Any]) -> dict[str, int]:
    sections = mapping(workbench.get("sections"))
    measurements: list[Mapping[str, Any]] = []
    for section_name in ("outcome", "elapsed_occupancy", "materialization"):
        measurements.extend(
            item
            for item in mapping(sections.get(section_name)).get("measurements", [])
            if isinstance(item, Mapping)
        )
    for section_name in ("boundaries", "coordinators"):
        for scope in mapping(sections.get(section_name)).get("scopes", []):
            if not isinstance(scope, Mapping):
                continue
            measurements.extend(
                item
                for item in scope.get("measurements", [])
                if isinstance(item, Mapping)
            )
    mechanisms = [
        item
        for item in mapping(sections.get("mechanisms")).get("rows", [])
        if isinstance(item, Mapping)
    ]
    distributions = [
        item
        for item in mapping(sections.get("distribution")).get("groups", [])
        if isinstance(item, Mapping)
    ]
    return {
        "measurement_slot_count": len(measurements),
        "changed_measurement_slot_count": sum(
            item.get("status") != "unchanged" for item in measurements
        ),
        "not_comparable_measurement_slot_count": sum(
            item.get("status") == "not_comparable" for item in measurements
        ),
        "mechanism_slot_count": len(mechanisms),
        "changed_mechanism_slot_count": sum(
            item.get("status") != "unchanged" for item in mechanisms
        ),
        "distribution_group_count": len(distributions),
        "shifted_distribution_group_count": sum(
            bool(item.get("shifted")) for item in distributions
        ),
    }


def boundary_level_has_scopes(level: Mapping[str, Any]) -> bool:
    return bool(
        level.get("matched_scope_count")
        or level.get("only_before")
        or level.get("only_after")
    )


def boundary_alignment_summary(level: Mapping[str, Any]) -> dict[str, int]:
    return {
        "matched": int(level.get("matched_scope_count") or 0),
        "changed": int(level.get("changed_scope_count") or 0),
        "introduced": len(level.get("only_after", [])),
        "removed": len(level.get("only_before", [])),
    }


def build_account_observations(diff: Mapping[str, Any]) -> list[dict[str, Any]]:
    observations: list[dict[str, Any]] = []
    morphology = mapping(diff.get("morphology"))
    if morphology.get("changed"):
        observations.append(
            account_observation(
                "ACCOUNT-MECHANISM-CHANGE-v1",
                "mechanism_changed",
                "distributed_execution",
                {
                    "added": morphology.get("added_mechanisms"),
                    "removed": morphology.get("removed_mechanisms"),
                },
            )
        )

    boundary_diff = mapping(diff.get("typed_boundaries"))
    boundary_levels = mapping(boundary_diff.get("levels"))
    boundary_alignment = {
        level: boundary_alignment_summary(mapping(boundary_levels.get(level)))
        for level in BOUNDARY_ALIGNMENT_LEVELS
    }
    batching_change = fdw_batching_change(boundary_levels)
    if batching_change:
        observations.append(
            account_observation(
                "ACCOUNT-FDW-BATCHING-CHANGE-v1",
                "fdw_fetch_batching_changed",
                "region_to_gac",
                batching_change,
            )
        )
    strongest_boundary_level = next(
        (
            level
            for level in BOUNDARY_ALIGNMENT_LEVELS
            if boundary_alignment[level]["changed"]
        ),
        None,
    )
    if strongest_boundary_level is None:
        strongest_boundary_level = next(
            (
                level
                for level in BOUNDARY_ALIGNMENT_LEVELS
                if boundary_alignment[level]["introduced"]
                or boundary_alignment[level]["removed"]
            ),
            None,
        )
    if strongest_boundary_level:
        strongest = mapping(boundary_levels.get(strongest_boundary_level))
        boundary_changes = [
            item
            for item in strongest.get("matched_scopes", [])
            if isinstance(item, Mapping) and item.get("change_count")
        ]
        boundary_before = strongest.get("only_before", [])
        boundary_after = strongest.get("only_after", [])
        observations.append(
            account_observation(
                "ACCOUNT-BOUNDARY-FLOW-CHANGE-v1",
                "boundary_flow_measurements_changed",
                "distributed_boundaries",
                {
                    "alignment_level": strongest_boundary_level,
                    "alignment_summary": boundary_alignment,
                    "changed_scope_count": len(boundary_changes),
                    "introduced_scope_count": len(boundary_after),
                    "removed_scope_count": len(boundary_before),
                    "boundary_kinds": sorted(
                        {
                            str(item.get("boundary_kind"))
                            for item in [*boundary_changes, *boundary_before, *boundary_after]
                        }
                    ),
                    "largest_relative_changes": largest_relative_changes(
                        [
                            *(
                                {
                                    **item,
                                    "boundary_scope": item.get("comparison_identity"),
                                }
                                for item in boundary_changes
                            ),
                        ],
                        scope_name="boundary_scope",
                    ),
                },
            )
        )

    coordinator_diff = mapping(diff.get("coordinators"))
    coordinator_rollups = mapping(coordinator_diff.get("regional_rollups"))
    coordinator_changes = [
        item
        for item in coordinator_rollups.get("matched_scopes", [])
        if isinstance(item, Mapping) and item.get("change_count")
    ]
    coordinator_changes.extend(
        item for item in mapping(coordinator_diff.get("local_tasks")).get("scopes", [])
        if isinstance(item, Mapping) and (item.get("change_count") or item.get("root_count_changed"))
    )
    gac_change = mapping(coordinator_diff.get("gac"))
    if gac_change.get("change_count"):
        coordinator_changes.insert(0, {"scope": "gac", **gac_change})
    statement_levels = mapping(coordinator_diff.get("statement_levels"))
    exact_statements = mapping(statement_levels.get("exact_entity"))
    semantic_statements = mapping(statement_levels.get("semantic_scope"))
    statement_changes = [
        item
        for item in exact_statements.get("matched_statements", [])
        if isinstance(item, Mapping) and item.get("change_count")
    ]
    if not statement_changes:
        statement_changes = [
            item
            for item in semantic_statements.get("matched_statements", [])
            if isinstance(item, Mapping) and item.get("change_count")
        ]
    if coordinator_changes or statement_changes:
        observations.append(
            account_observation(
                "ACCOUNT-COORDINATOR-WORK-CHANGE-v1",
                "coordinator_measurements_changed",
                "coordinators",
                {
                    "changed_scopes": [str(item.get("scope")) for item in coordinator_changes],
                    "changed_regional_statement_count": len(statement_changes),
                    "ambiguous_regional_statement_count": int(
                        exact_statements.get("ambiguous_count") or 0
                    ),
                    "largest_relative_changes": largest_relative_changes(
                        [
                            *coordinator_changes,
                            *(
                                {
                                    **item,
                                    "scope": item.get("comparison_identity"),
                                }
                                for item in statement_changes
                            ),
                        ],
                        scope_name="scope",
                    ),
                },
            )
        )

    shifted = [
        item
        for item in mapping(diff.get("distributions")).get("matched_groups", [])
        if isinstance(item, Mapping) and item.get("shifted")
    ]
    if shifted:
        observations.append(
            account_observation(
                "ACCOUNT-WORK-DISTRIBUTION-SHIFT-v1",
                "sibling_entity_share_distribution_changed",
                "comparable_sibling_groups",
                {
                    "groups": [
                        {
                            "comparison_id": item.get("comparison_id"),
                            "scope": item.get("scope"),
                            "share_changes": [
                                change
                                for change in item.get("share_changes", [])
                                if float(change.get("total_variation_distance") or 0) > 1e-12
                            ],
                        }
                        for item in shifted
                    ]
                },
            )
        )

    materialization = mapping(mapping(diff.get("ledgers")).get("materialization"))
    if materialization.get("change_count"):
        observations.append(
            account_observation(
                "ACCOUNT-MATERIALIZATION-CHANGE-v1",
                "observed_materialization_measurements_changed",
                "statement_roots_and_operator_evidence",
                {
                    "changed_value_count": materialization.get("change_count"),
                    "largest_relative_changes": largest_relative_changes(
                        [
                            {
                                "scope": "materialization",
                                "changes": materialization.get("changes", []),
                            }
                        ],
                        scope_name="scope",
                    ),
                },
            )
        )

    wall = mapping(mapping(diff.get("ledgers")).get("wall_clock"))
    runtime = next(
        (
            item
            for item in wall.get("changes", [])
            if isinstance(item, Mapping) and item.get("path") == "end_to_end_ms"
        ),
        None,
    )
    if runtime:
        observations.append(
            account_observation(
                "ACCOUNT-OUTCOME-RUNTIME-CHANGE-v1",
                "observed_runtime_changed",
                "end_to_end",
                {"change": runtime, "causal_attribution": "not_claimed"},
            )
        )
    return observations


def fdw_batching_change(
    boundary_levels: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Describe changed fetch batching when the logical row flow is unchanged."""
    mechanism = mapping(boundary_levels.get("mechanism_only"))
    boundary = next(
        (
            item
            for item in mechanism.get("matched_scopes", [])
            if isinstance(item, Mapping)
            and item.get("boundary_kind") == "region_to_gac"
        ),
        None,
    )
    if not boundary:
        return None
    changes = {
        str(item.get("path")): item
        for item in boundary.get("changes", [])
        if isinstance(item, Mapping)
    }
    batches = changes.get("dimensions.fetch_batches")
    rows_per_batch = changes.get("dimensions.rows_per_fetch_batch")
    measurements = {
        str(item.get("path")): item
        for item in boundary.get("measurements", [])
        if isinstance(item, Mapping)
    }
    rows = measurements.get("dimensions.rows")
    if (
        not batches
        or not rows_per_batch
        or not rows
        or rows.get("status") != "unchanged"
        or rows.get("comparison_status") != "comparable"
    ):
        return None
    stream_bytes = measurements.get("dimensions.bytes")
    bytes_per_batch = measurements.get(
        "dimensions.application_stream_bytes_per_fetch_batch"
    )
    return {
        "row_flow_status": "unchanged",
        "rows": json_value(rows.get("before")),
        "fetch_batches": before_after_values(batches),
        "rows_per_fetch_batch": before_after_values(rows_per_batch),
        "application_stream_bytes": before_after_values(stream_bytes),
        "application_stream_bytes_per_fetch_batch": before_after_values(
            bytes_per_batch
        ),
        "byte_semantics": "postgres_stream_including_tls_framing",
        "causal_attribution": "not_claimed",
    }


def before_after_values(measurement: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not measurement:
        return None
    return {
        "before": json_value(measurement.get("before")),
        "after": json_value(measurement.get("after")),
        "unit": measurement.get("unit"),
        "change_kind": measurement.get("change_kind"),
        "comparison_status": measurement.get("comparison_status"),
    }


def largest_relative_changes(
    scopes: list[Mapping[str, Any]], *, scope_name: str, limit: int = 6
) -> list[dict[str, Any]]:
    candidates = []
    for scope in scopes:
        for change in scope.get("changes", []):
            if not isinstance(change, Mapping):
                continue
            if change.get("path") == "operators.candidate_blocking_operator_count":
                continue
            magnitude = (
                1e9
                if change.get("change_kind") in {"introduced", "removed"}
                else abs(float(change.get("log2_ratio") or 0))
            )
            candidates.append(
                {
                    "scope": json_value(scope.get(scope_name)),
                    "path": change.get("path"),
                    "before": change.get("before"),
                    "after": change.get("after"),
                    "unit": change.get("unit"),
                    "change_kind": change.get("change_kind"),
                    "log2_ratio": change.get("log2_ratio"),
                    "_magnitude": magnitude,
                }
            )
    candidates.sort(
        key=lambda item: (
            -float(item["_magnitude"]),
            str(item.get("scope")),
            str(item.get("path")),
        )
    )
    return [
        {key: value for key, value in item.items() if key != "_magnitude"}
        for item in candidates[:limit]
    ]


def account_observation(
    rule_id: str, phenomenon: str, scope: str, detail: Mapping[str, Any]
) -> dict[str, Any]:
    result = {
        "rule_id": rule_id,
        "phenomenon": phenomenon,
        "scope": scope,
        "detail": json_value(detail),
        "interpretation": "relative_change_not_root_cause",
    }
    result["observation_id"] = f"account-observation:{digest(result)}"
    return result


def typed_count(value: Any) -> dict[str, Any]:
    return typed_measurement(value, "count", "observed")


def typed_measurement(value: Any, unit: str, kind: str) -> dict[str, Any]:
    return {
        "value": value if numeric(value) else None,
        "unit": unit,
        "measurement_kind": kind,
        "availability": "observed" if numeric(value) else "missing",
    }


def numeric(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
