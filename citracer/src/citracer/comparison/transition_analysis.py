from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from citracer.core.model import digest, json_value

TRANSITION_ANALYSIS_SCHEMA_VERSION = "citracer-transition-analysis-v1"


RULE_VERSIONS = {
    "OBS-OUTCOME-RUNTIME-CHANGE": "v1",
    "OBS-CONTEXT-CHANGE": "v1",
    "OBS-PLAN-STRUCTURE-CHANGE": "v1",
    "OBS-PLACEMENT-OPERATOR-LAYER": "v1",
    "OBS-PLACEMENT-BOUNDARY-FANOUT": "v1",
    "OBS-PLACEMENT-TASK-SET": "v1",
    "OBS-DATAFLOW-DOMAIN-CHANGE": "v1",
    "OBS-RESOURCE-DOMAIN-CHANGE": "v1",
    "OBS-TEMPORAL-METRIC-CHANGE": "v1",
    "OBS-TEMPORAL-COMPLETION-CHAIN-SELECTION": "v1",
    "OBS-DISTRIBUTED-STAGE-CHANGE": "v1",
}


def build_transition_analysis(
    *,
    alignment: Mapping[str, Any],
    context_diff: Mapping[str, Any],
    runtime: Mapping[str, Any],
    changes: list[Mapping[str, Any]],
) -> dict[str, Any]:
    """Collapse atomic deltas into a small set of deterministic observations."""
    observations: list[dict[str, Any]] = []
    changes_by_type = grouped_changes(changes, "type")

    append_runtime_observation(observations, runtime, changes_by_type)
    append_context_observation(observations, context_diff, changes_by_type)
    append_structural_observation(observations, alignment, changes_by_type)
    append_placement_observations(observations, changes_by_type)
    append_metric_observations(observations, changes_by_type)
    append_stage_observation(observations, changes_by_type)

    observations.sort(
        key=lambda item: (
            -int(item["priority"]),
            str(item["category"]),
            str(item["phenomenon"]),
        )
    )
    quantitative_entries = []
    for observation in observations:
        for entry in observation.pop("_quantitative_entries", []):
            quantitative_entries.append(
                {
                    "phenomenon": observation["phenomenon"],
                    "scope": observation["scope"],
                    **entry,
                }
            )
        observation["observation_id"] = f"observation:{digest(observation)}"
    qualitative_tokens = transition_signature_tokens(observations)
    quantitative_entries.sort(
        key=lambda item: tuple(str(item[key]) for key in sorted(item))
    )
    analysis = {
        "schema_version": TRANSITION_ANALYSIS_SCHEMA_VERSION,
        "observations": observations,
        "observation_count": len(observations),
        "qualitative_transition_signature": {
            "signature_id": f"qualitative-transition:{digest(qualitative_tokens)}",
            "tokens": qualitative_tokens,
        },
        "quantitative_transition_vector": {
            "vector_id": f"quantitative-transition:{digest(quantitative_entries)}",
            "entries": quantitative_entries,
        },
    }
    analysis["analysis_id"] = f"transition-analysis:{digest(analysis)}"
    return analysis


def append_runtime_observation(
    output: list[dict[str, Any]],
    runtime: Mapping[str, Any],
    changes_by_type: Mapping[str, list[Mapping[str, Any]]],
) -> None:
    direction = str(runtime.get("direction") or "unavailable")
    if direction in {"unavailable", "unchanged"}:
        return
    append_observation(
        output,
        rule_id="OBS-OUTCOME-RUNTIME-CHANGE",
        category="outcome",
        phenomenon="runtime_changed",
        scope="global_outcome",
        priority=100,
        direction=direction,
        alignment_level="identity_exact",
        summary={
            "before_ms": runtime.get("before_ms"),
            "after_ms": runtime.get("after_ms"),
            "log2_gain": runtime.get("log2_gain"),
            "measurement_scope": runtime.get("measurement_scope"),
        },
        source_changes=changes_by_type.get("runtime_changed", []),
    )


def append_context_observation(
    output: list[dict[str, Any]],
    context_diff: Mapping[str, Any],
    changes_by_type: Mapping[str, list[Mapping[str, Any]]],
) -> None:
    changes = list(context_diff.get("changes") or [])
    if not changes:
        return
    append_observation(
        output,
        rule_id="OBS-CONTEXT-CHANGE",
        category="context",
        phenomenon="execution_context_changed",
        scope="execution_context",
        priority=95,
        direction="changed",
        alignment_level="path_exact",
        summary={
            "change_count": len(changes),
            "categories": sorted({str(item.get("category")) for item in changes}),
            "paths": [str(item.get("path")) for item in changes],
        },
        source_changes=changes_by_type.get("context_changed", []),
    )


def append_structural_observation(
    output: list[dict[str, Any]],
    alignment: Mapping[str, Any],
    changes_by_type: Mapping[str, list[Mapping[str, Any]]],
) -> None:
    added = changes_by_type.get("operator_added", [])
    removed = changes_by_type.get("operator_removed", [])
    if not added and not removed:
        return
    summary = mapping(alignment.get("operator_summary"))
    append_observation(
        output,
        rule_id="OBS-PLAN-STRUCTURE-CHANGE",
        category="structure",
        phenomenon="plan_structure_changed",
        scope="postgres_plan_forest",
        priority=65,
        direction="changed",
        alignment_level=str(
            mapping(mapping(alignment.get("scopes")).get("operators")).get("level")
            or "unmatched"
        ),
        summary={
            "added_operator_count": len(added),
            "removed_operator_count": len(removed),
            "matched_operator_count": int(summary.get("identity_exact_match_count") or 0)
            + int(summary.get("path_exact_match_count") or 0)
            + int(summary.get("structural_match_count") or 0),
            "added_by_layer": count_operator_layers(added),
            "removed_by_layer": count_operator_layers(removed),
        },
        source_changes=[*added, *removed],
    )


def append_placement_observations(
    output: list[dict[str, Any]],
    changes_by_type: Mapping[str, list[Mapping[str, Any]]],
) -> None:
    layer_changes = changes_by_type.get("operator_layer_distribution_changed", [])
    if layer_changes:
        append_observation(
            output,
            rule_id="OBS-PLACEMENT-OPERATOR-LAYER",
            category="placement",
            phenomenon="operator_layer_distribution_changed",
            scope="execution_layers",
            priority=75,
            direction="changed",
            alignment_level="mechanism",
            summary={
                "operator_type_count": len(layer_changes),
                "operator_types": sorted(
                    str(mapping(item.get("detail")).get("operator_type"))
                    for item in layer_changes
                ),
                "deltas": [json_value(item.get("detail")) for item in layer_changes],
            },
            source_changes=layer_changes,
        )

    boundary_changes = changes_by_type.get("execution_boundary_count_changed", [])
    if boundary_changes:
        append_observation(
            output,
            rule_id="OBS-PLACEMENT-BOUNDARY-FANOUT",
            category="placement",
            phenomenon="distributed_boundary_fanout_changed",
            scope="distributed_boundaries",
            priority=78,
            direction="changed",
            alignment_level="mechanism",
            summary={
                "boundaries": [json_value(item.get("detail")) for item in boundary_changes]
            },
            source_changes=boundary_changes,
        )

    task_changes = [
        *changes_by_type.get("task_moved", []),
        *changes_by_type.get("task_added", []),
        *changes_by_type.get("task_removed", []),
    ]
    if task_changes:
        append_observation(
            output,
            rule_id="OBS-PLACEMENT-TASK-SET",
            category="placement",
            phenomenon="task_set_or_placement_changed",
            scope="citus_tasks",
            priority=70,
            direction="changed",
            alignment_level="unmatched",
            summary={
                "moved": len(changes_by_type.get("task_moved", [])),
                "added": len(changes_by_type.get("task_added", [])),
                "removed": len(changes_by_type.get("task_removed", [])),
            },
            source_changes=task_changes,
        )


def append_metric_observations(
    output: list[dict[str, Any]],
    changes_by_type: Mapping[str, list[Mapping[str, Any]]],
) -> None:
    append_domain_metric_groups(
        output,
        changes_by_type.get("dataflow_metric_changed", []),
        category="data_flow",
        phenomenon_suffix="dataflow_changed",
        priority=85,
    )
    append_domain_metric_groups(
        output,
        changes_by_type.get("resource_metric_changed", []),
        category="resources",
        phenomenon_suffix="resource_signals_changed",
        priority=82,
    )

    temporal = changes_by_type.get("temporal_metric_changed", [])
    temporal_groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in temporal:
        name = str(mapping(item.get("detail")).get("property") or "unknown")
        temporal_groups[temporal_family(name)].append(item)
    for family, items in sorted(temporal_groups.items()):
        append_observation(
            output,
            rule_id="OBS-TEMPORAL-METRIC-CHANGE",
            category="temporal",
            phenomenon=f"{family}_changed",
            scope=family,
            priority=88 if family == "regional_parallelism" else 72,
            direction=common_direction(items),
            alignment_level="mechanism",
            summary={"metrics": [json_value(item.get("detail")) for item in items]},
            source_changes=items,
        )

    completion_chain = changes_by_type.get("completion_chain_selection_changed", [])
    if completion_chain:
        append_observation(
            output,
            rule_id="OBS-TEMPORAL-COMPLETION-CHAIN-SELECTION",
            category="temporal",
            phenomenon="completion_chain_selection_changed",
            scope="distributed_runtime_chain",
            priority=76,
            direction="changed",
            alignment_level="mechanism",
            summary={"changes": [json_value(item.get("detail")) for item in completion_chain]},
            source_changes=completion_chain,
        )


def append_domain_metric_groups(
    output: list[dict[str, Any]],
    changes: list[Mapping[str, Any]],
    *,
    category: str,
    phenomenon_suffix: str,
    priority: int,
) -> None:
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in changes:
        domain = str(mapping(item.get("detail")).get("domain_id") or "unclassified")
        groups[domain].append(item)
    for domain, items in sorted(groups.items()):
        append_observation(
            output,
            rule_id=(
                "OBS-DATAFLOW-DOMAIN-CHANGE"
                if category == "data_flow"
                else "OBS-RESOURCE-DOMAIN-CHANGE"
            ),
            category=category,
            phenomenon=f"{domain}_{phenomenon_suffix}",
            scope=domain,
            priority=priority,
            direction=common_direction(items),
            alignment_level="mechanism",
            summary={
                "domain_id": domain,
                "metrics": [json_value(item.get("detail")) for item in items],
            },
            source_changes=items,
        )


def append_stage_observation(
    output: list[dict[str, Any]],
    changes_by_type: Mapping[str, list[Mapping[str, Any]]],
) -> None:
    stage_types = (
        "distributed_stage_added",
        "distributed_stage_removed",
        "distributed_stage_metric_changed",
        "worker_pipeline_added",
        "worker_pipeline_removed",
        "worker_pipeline_metric_changed",
        "worker_phase_added",
        "worker_phase_removed",
        "worker_phase_metric_changed",
        "exchange_channel_added",
        "exchange_channel_removed",
        "exchange_channel_metric_changed",
    )
    items = [item for name in stage_types for item in changes_by_type.get(name, [])]
    if not items:
        return
    append_observation(
        output,
        rule_id="OBS-DISTRIBUTED-STAGE-CHANGE",
        category="distributed_stage",
        phenomenon="distributed_stage_lifecycle_changed",
        scope="distributed_stage_graph",
        priority=86,
        direction="changed",
        alignment_level="semantic_stage",
        summary={
            "change_count": len(items),
            "change_types": {
                name: len(changes_by_type.get(name, []))
                for name in stage_types
                if changes_by_type.get(name)
            },
        },
        source_changes=items,
    )


def build_comparability(
    *,
    transition: Mapping[str, Any],
    construction_status: Mapping[str, Any],
    alignment: Mapping[str, Any],
    before_context: Mapping[str, Any],
    after_context: Mapping[str, Any],
) -> dict[str, Any]:
    result_status = str(mapping(transition.get("result_contract")).get("status") or "not_checked")
    limitations: list[str] = []
    if construction_status.get("status") != "complete":
        limitations.append("trace_reconstruction_partial")
    if result_status != "equivalent":
        limitations.append(f"result_contract_{result_status}")
    if alignment.get("level") == "unmatched":
        limitations.append("execution_alignment_unavailable")
    context_status = paired_context_availability(before_context, after_context)
    if context_status != "observed":
        limitations.append(f"execution_context_{context_status}")

    performance_comparable = (
        construction_status.get("status") == "complete" and result_status == "equivalent"
    )
    mechanism_comparable = alignment.get("level") != "unmatched"
    level = comparability_level(alignment, performance_comparable)
    return {
        "level": level,
        "performance_comparable": performance_comparable,
        "mechanism_comparable": mechanism_comparable,
        "context_availability": context_status,
        "limitations": limitations,
    }


def append_observation(
    output: list[dict[str, Any]],
    *,
    rule_id: str,
    category: str,
    phenomenon: str,
    scope: str,
    priority: int,
    direction: str,
    alignment_level: str,
    summary: Mapping[str, Any],
    source_changes: list[Mapping[str, Any]],
) -> None:
    change_refs = sorted(
        str(item.get("change_id"))
        for item in source_changes
        if item.get("change_id")
    )
    output.append(
        {
            "rule_id": rule_id,
            "rule_version": RULE_VERSIONS[rule_id],
            "category": category,
            "phenomenon": phenomenon,
            "scope": scope,
            "priority": priority,
            "direction": direction,
            "alignment_level": alignment_level,
            "supporting_change_ids": change_refs,
            "summary": json_value(summary),
            "_quantitative_entries": quantitative_entries(source_changes),
        }
    )


def quantitative_entries(
    source_changes: list[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for index, item in enumerate(source_changes):
        detail = mapping(item.get("detail"))
        property_delta = mapping(item.get("property_delta"))
        key = str(
            detail.get("property")
            or detail.get("name")
            or property_delta.get("property")
            or item.get("path")
            or item.get("type")
            or index
        )
        left = first_present(item, detail, property_delta, names=("before", "before_ms"))
        right = first_present(item, detail, property_delta, names=("after", "after_ms"))
        before_number = finite_number(left)
        after_number = finite_number(right)
        if before_number is None or after_number is None or before_number == after_number:
            continue
        result.append(
            {
                "metric_id": key,
                "direction": "increased" if after_number > before_number else "decreased",
                "magnitude_class": log2_ratio_bin(before_number, after_number),
            }
        )
    return result


def first_present(*values: Mapping[str, Any], names: tuple[str, ...]) -> Any:
    for value in values:
        for name in names:
            if name in value:
                return value.get(name)
    return None


def log2_ratio_bin(before: float, after: float) -> str:
    if before == 0 and after != 0:
        return "introduced_from_zero"
    if after == 0 and before != 0:
        return "removed_to_zero"
    ratio = max(abs(before), abs(after)) / max(min(abs(before), abs(after)), 1e-12)
    log2_ratio = math.log2(max(ratio, 1.0))
    if log2_ratio < math.log2(1.25):
        return "negligible_lt_1_25"
    if log2_ratio < 1.0:
        return "small_1_25_to_2"
    if log2_ratio < 3.0:
        return "material_2_to_8"
    return "dramatic_8_plus"


def finite_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return float(value)
    return None


def comparability_level(
    alignment: Mapping[str, Any], performance_comparable: bool
) -> str:
    if not performance_comparable:
        return "outcome_only"
    level = str(alignment.get("level") or "unmatched")
    if level in {"identity_exact", "path_exact", "exact"}:
        return "exact"
    if level in {"structural", "semantic_stage", "mechanism"}:
        return level
    return "outcome_only"


def transition_signature_tokens(
    observations: list[Mapping[str, Any]],
) -> list[str]:
    tokens = [
        f"observation:{item.get('rule_id')}:{item.get('rule_version')}:"
        f"{item.get('phenomenon')}:{item.get('scope')}:"
        f"{item.get('direction')}:{item.get('alignment_level')}"
        for item in observations
    ]
    return sorted(tokens)


def grouped_changes(
    changes: list[Mapping[str, Any]], key: str
) -> dict[str, list[Mapping[str, Any]]]:
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in changes:
        grouped[str(item.get(key) or "unknown")].append(item)
    return grouped


def common_direction(items: list[Mapping[str, Any]]) -> str:
    directions = {
        str(mapping(item.get("detail")).get("direction") or "changed") for item in items
    }
    return next(iter(directions)) if len(directions) == 1 else "mixed"


def temporal_family(name: str) -> str:
    if name in {
        "planner_async_capable_count",
        "regional_overlap_ms",
        "minimum_concurrent_regional_time_ms",
        "max_regional_concurrency",
    }:
        return "regional_parallelism"
    if name.startswith("distributed_execution_span_"):
        return "distributed_execution_span"
    if "worker" in name or "tasks_" in name:
        return "worker_parallelism"
    return "temporal_signals"


def count_operator_layers(items: list[Mapping[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for item in items:
        operator = mapping(item.get("operator"))
        counts[str(operator.get("layer") or "unknown")] += 1
    return dict(sorted(counts.items()))


def context_availability(context: Mapping[str, Any]) -> str:
    collection = mapping(context.get("collection"))
    statuses = [
        str(mapping(value).get("availability") or "unavailable")
        for value in collection.values()
    ]
    if statuses and all(value == "observed" for value in statuses):
        return "observed"
    if any(value in {"observed", "partial"} for value in statuses):
        return "partial"
    return "unavailable"


def paired_context_availability(
    before_context: Mapping[str, Any], after_context: Mapping[str, Any]
) -> str:
    values = {context_availability(before_context), context_availability(after_context)}
    if values == {"observed"}:
        return "observed"
    if "partial" in values or "observed" in values:
        return "partial"
    return "unavailable"


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
