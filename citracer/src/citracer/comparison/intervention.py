from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Mapping
from typing import Any

from citracer.trace.document import (
    get_operator_execution_graph,
    get_runtime_placement_graph,
    validate_trace_document,
)
from citracer.reconstruction.distributed_stages import build_distributed_stage_view
from citracer.core.evidence import OutputPolicy, collection_summary
from citracer.comparison.intervention_contract import (
    action_contract,
    intervention_identity,
    result_contract,
)
from citracer.analysis.metric_catalog import (
    comparison_plan_properties,
    metric_ids_for_view,
    plan_property_names_for_view,
)
from citracer.core.model import digest, json_value

INTERVENTION_RECORD_SCHEMA_VERSION = "citracer-intervention-record-v2"
SUPPORTED_INTERVENTION_RECORD_SCHEMA_VERSIONS = {
    "citracer-intervention-record-v1",
    INTERVENTION_RECORD_SCHEMA_VERSION,
}
OPERATOR_KINDS = {"gac_operator", "regional_operator", "worker_operator"}
LAYER_BY_KIND = {
    "gac_operator": "gac",
    "regional_operator": "regional",
    "worker_operator": "worker",
}


def build_intervention_record(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    manifest: Mapping[str, Any],
    *,
    output_policy: OutputPolicy | None = None,
) -> dict[str, Any]:
    policy = output_policy or OutputPolicy()
    before_validation = validate_trace_document(before)
    after_validation = validate_trace_document(after)
    identity = intervention_identity(manifest)
    result_equivalence = result_contract(manifest)
    runtime = runtime_delta(before, after)
    action = action_contract(manifest)
    graph_diff = compare_graphs(before, after)
    domain_deltas = compare_domains(before, after)
    structured_diff = build_structured_diff(
        before,
        after,
        graph_diff=graph_diff,
        domain_deltas=domain_deltas,
        result_equivalence=result_equivalence,
        runtime=runtime,
        output_policy=policy,
    )
    accepted = bool(
        before_validation["complete"]
        and after_validation["complete"]
        and result_equivalence["status"] == "equivalent"
    )
    acceptance_reasons = []
    if not before_validation["complete"]:
        acceptance_reasons.append("before_trace_incomplete")
    if not after_validation["complete"]:
        acceptance_reasons.append("after_trace_incomplete")
    if result_equivalence["status"] != "equivalent":
        acceptance_reasons.append("result_not_verified_equivalent")
    record = {
        "schema_version": INTERVENTION_RECORD_SCHEMA_VERSION,
        "identity": identity,
        "action": action,
        "before": trace_reference(before, before_validation),
        "after": trace_reference(after, after_validation),
        "result_equivalence": result_equivalence,
        "record_status": "accepted" if accepted else "retained_for_audit",
        "runtime_outcome": runtime,
        "episode": {
            "before_state_id": state_id(before),
            "action_id": action["action_id"],
            "after_state_id": state_id(after),
            "validation_status": "accepted" if accepted else "not_accepted",
            "acceptance_reasons": acceptance_reasons,
            "diff_contract": "citracer-structured-diff-v1",
        },
        "structured_diff": structured_diff,
        "interpretation": {
            "causal_attribution": "not_claimed",
            "action_semantics": "declared context, not required by the core diff engine",
            "operator_alignment": "conservative; unmatched operators are not force-paired",
            "domain_delta": "relative change in observed evidence, not a universal pressure score",
            "single_trace_pair": True,
            "detail_level": policy.detail_level,
        },
    }
    record["record_id"] = intervention_record_id(record)
    return record


def intervention_record_id(record: Mapping[str, Any]) -> str:
    """Identify the measured episode independently of compact/full detail."""
    identity = {
        "schema_version": record.get("schema_version"),
        "identity": record.get("identity"),
        "action": record.get("action"),
        "before_document_id": record.get("before", {}).get("document_id"),
        "after_document_id": record.get("after", {}).get("document_id"),
        "result_equivalence": record.get("result_equivalence"),
    }
    return f"intervention-record:{digest(identity)}"


def trace_reference(
    document: Mapping[str, Any], validation: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        "document_id": document.get("document_id"),
        "trace_token": document.get("trace_token"),
        "source_collected_at": document.get("source_collected_at"),
        "validation": json_value(validation),
        "evidence_coverage": json_value(document.get("evidence_coverage") or {}),
    }


def runtime_delta(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    before_ms = gac_runtime_ms(before)
    after_ms = gac_runtime_ms(after)
    gain = None
    if before_ms is not None and after_ms is not None and before_ms > 0 and after_ms > 0:
        gain = math.log2(before_ms / after_ms)
    if gain is None:
        direction = "unavailable"
    elif abs(gain) < 1e-12:
        direction = "unchanged"
    elif gain > 0:
        direction = "faster"
    else:
        direction = "slower"
    return {
        "before_ms": before_ms,
        "after_ms": after_ms,
        "log2_gain": gain,
        "direction": direction,
        "measurement_scope": "one traced execution per state",
    }


def gac_runtime_ms(document: Mapping[str, Any]) -> float | None:
    state_value = (
        document.get("execution_state", {})
        .get("outcomes", {})
        .get("gac_plan_runtime_ms")
    )
    state_runtime = finite_number(state_value)
    if state_runtime is not None:
        return state_runtime
    logical = get_operator_execution_graph(document)
    nodes = {str(node["id"]): node for node in logical.get("nodes", [])}
    for edge in logical.get("edges", []):
        if edge.get("relation") != "gac_plan":
            continue
        node = nodes.get(str(edge.get("target")), {})
        value = node.get("attributes", {}).get("properties", {}).get("Actual Total Time")
        return finite_number(value)
    return None


def compare_graphs(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    before_inventory = operator_inventory(before)
    after_inventory = operator_inventory(after)
    keys = sorted(set(before_inventory) | set(after_inventory))
    operator_deltas = [
        {
            "layer": layer,
            "operator_type": operator_type,
            "before": before_inventory.get((layer, operator_type), 0),
            "after": after_inventory.get((layer, operator_type), 0),
            "delta": after_inventory.get((layer, operator_type), 0)
            - before_inventory.get((layer, operator_type), 0),
        }
        for layer, operator_type in keys
        if before_inventory.get((layer, operator_type), 0)
        != after_inventory.get((layer, operator_type), 0)
    ]

    before_by_type = operator_layers(before_inventory)
    after_by_type = operator_layers(after_inventory)
    placement_changes = []
    for operator_type in sorted(set(before_by_type) | set(after_by_type)):
        if before_by_type.get(operator_type) == after_by_type.get(operator_type):
            continue
        placement_changes.append(
            {
                "operator_type": operator_type,
                "before": before_by_type.get(operator_type, {}),
                "after": after_by_type.get(operator_type, {}),
            }
        )

    return {
        "operator_count_deltas": operator_deltas,
        "operator_placement_changes": placement_changes,
        "boundary_count_deltas": counter_delta(
            boundary_inventory(before), boundary_inventory(after)
        ),
        "physical_role_count_deltas": counter_delta(
            physical_role_inventory(before), physical_role_inventory(after)
        ),
    }


def operator_inventory(document: Mapping[str, Any]) -> Counter[tuple[str, str]]:
    result: Counter[tuple[str, str]] = Counter()
    for node in get_operator_execution_graph(document).get("nodes", []):
        kind = str(node.get("kind"))
        if kind not in OPERATOR_KINDS:
            continue
        properties = node.get("attributes", {}).get("properties", {})
        operator_type = str(properties.get("Node Type") or "unknown")
        result[(LAYER_BY_KIND[kind], operator_type)] += 1
    return result


def operator_layers(
    inventory: Counter[tuple[str, str]],
) -> dict[str, dict[str, int]]:
    result: dict[str, dict[str, int]] = defaultdict(dict)
    for (layer, operator_type), count in inventory.items():
        result[operator_type][layer] = count
    return {key: dict(sorted(value.items())) for key, value in result.items()}


def boundary_inventory(document: Mapping[str, Any]) -> Counter[str]:
    tracked = {
        "fdw_dispatch",
        "dispatches_to",
        "citus_task",
        "actual_worker_execution",
        "group_scoped_worker_execution",
        "nested_worker_execution",
        "auxiliary_worker_evidence",
        "ambiguous_worker_evidence",
        "unmatched_worker_evidence",
    }
    return Counter(
        str(edge.get("relation"))
        for edge in get_operator_execution_graph(document).get("edges", [])
        if edge.get("relation") in tracked
    )


def physical_role_inventory(document: Mapping[str, Any]) -> Counter[str]:
    return Counter(
        str(node.get("attributes", {}).get("role") or "unknown")
        for node in get_runtime_placement_graph(document).get("nodes", [])
    )


def counter_delta(before: Counter[str], after: Counter[str]) -> list[dict[str, Any]]:
    return [
        {
            "name": key,
            "before": before.get(key, 0),
            "after": after.get(key, 0),
            "delta": after.get(key, 0) - before.get(key, 0),
        }
        for key in sorted(set(before) | set(after))
        if before.get(key, 0) != after.get(key, 0)
    ]


def state_id(document: Mapping[str, Any]) -> Any:
    return document.get("execution_state", {}).get("state_id") or document.get(
        "document_id"
    )


def build_structured_diff(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    *,
    graph_diff: Mapping[str, Any],
    domain_deltas: list[dict[str, Any]],
    result_equivalence: Mapping[str, Any],
    runtime: Mapping[str, Any],
    output_policy: OutputPolicy,
) -> dict[str, Any]:
    alignment = align_operators(before, after)
    resource_property_names = plan_property_names_for_view("resources")
    resource_operator_changes = []
    for pair in alignment["matched_operators"]:
        changes = [
            value
            for value in pair["property_deltas"]
            if value["property"] in resource_property_names
        ]
        if changes:
            resource_operator_changes.append(
                {
                    "before_id": pair["before_id"],
                    "after_id": pair["after_id"],
                    "confidence": pair["confidence"],
                    "operator": pair["after_operator"],
                    "property_deltas": changes,
                }
            )

    alignment_output = summarized_alignment(alignment, output_policy)
    resource_output = named_collection(
        "operator_property_deltas", resource_operator_changes, output_policy
    )
    return {
        "schema_version": "citracer-structured-diff-v1",
        "temporal": compare_temporal_execution(before, after),
        "structural": {
            "operator_alignment": alignment_output,
            "operator_count_deltas": json_value(
                graph_diff.get("operator_count_deltas") or []
            ),
        },
        "data_flow": {
            "distributed_stage_diff": compare_distributed_stages(before, after),
            "signal_deltas": select_signal_deltas(
                domain_deltas, metric_ids_for_view("data_flow")
            ),
        },
        "placement": {
            "operator_placement_changes": json_value(
                graph_diff.get("operator_placement_changes") or []
            ),
            "boundary_count_deltas": json_value(
                graph_diff.get("boundary_count_deltas") or []
            ),
            "runtime_role_count_deltas": json_value(
                graph_diff.get("physical_role_count_deltas") or []
            ),
            "task_placement_diff": compare_task_placements(
                before, after, output_policy=output_policy
            ),
            "signal_deltas": select_signal_deltas(
                domain_deltas, metric_ids_for_view("placement")
            ),
        },
        "resources": {
            **resource_output,
            "signal_deltas": select_signal_deltas(
                domain_deltas, metric_ids_for_view("resources")
            ),
            "scope_note": (
                "Only plan/task metrics attributed to this query are treated as "
                "resource evidence; host-window observations remain context."
            ),
        },
        "outcome_context": {
            "runtime": json_value(runtime),
            "result_equivalence": json_value(result_equivalence),
            "context_changes": compare_context(before, after),
        },
        "regime": {
            "domain_deltas": json_value(domain_deltas),
            "interpretation": (
                "Domain changes summarize observed evidence and do not isolate "
                "causal or elapsed-time contributions."
            ),
        },
    }


def compare_distributed_stages(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    """Compare stable stage/worker/phase summaries rather than renderer nodes."""
    before_stages = indexed_distributed_stages(before)
    after_stages = indexed_distributed_stages(after)
    matched: list[dict[str, Any]] = []
    matched_before: set[str] = set()
    matched_after: set[str] = set()
    for key in sorted(set(before_stages) & set(after_stages)):
        matched.append(
            compared_stage(
                key,
                before_stages[key],
                after_stages[key],
                alignment="exact_stage_role",
            )
        )
        matched_before.add(key)
        matched_after.add(key)

    remaining_before = set(before_stages) - matched_before
    remaining_after = set(after_stages) - matched_after
    before_semantic = semantic_stage_index(before_stages, remaining_before)
    after_semantic = semantic_stage_index(after_stages, remaining_after)
    for semantic_key in sorted(set(before_semantic) & set(after_semantic)):
        left_keys = before_semantic[semantic_key]
        right_keys = after_semantic[semantic_key]
        if len(left_keys) != 1 or len(right_keys) != 1:
            continue
        left_key = left_keys[0]
        right_key = right_keys[0]
        matched.append(
            compared_stage(
                semantic_key,
                before_stages[left_key],
                after_stages[right_key],
                alignment="semantic_stage",
                before_comparison_key=left_key,
                after_comparison_key=right_key,
            )
        )
        matched_before.add(left_key)
        matched_after.add(right_key)

    removed = sorted(set(before_stages) - matched_before)
    added = sorted(set(after_stages) - matched_after)
    alignment_counts = Counter(item["alignment"] for item in matched)
    return {
        "availability": "complete" if before_stages or after_stages else "not_applicable",
        "matched_stage_count": len(matched),
        "exact_stage_match_count": alignment_counts["exact_stage_role"],
        "semantic_stage_match_count": alignment_counts["semantic_stage"],
        "matched_stages": matched,
        "removed_stage_keys": removed,
        "added_stage_keys": added,
        "interpretation": (
            "stage and phase values retain their original units and scope; regional byte "
            "aggregates are not converted into per-worker transfer estimates"
        ),
    }


def compared_stage(
    comparison_key: str,
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    *,
    alignment: str,
    before_comparison_key: str | None = None,
    after_comparison_key: str | None = None,
) -> dict[str, Any]:
    return {
        "comparison_key": comparison_key,
        "before_comparison_key": before_comparison_key or comparison_key,
        "after_comparison_key": after_comparison_key or comparison_key,
        "alignment": alignment,
        "before_stage_id": before.get("stage_id"),
        "after_stage_id": after.get("stage_id"),
        "stage_metric_deltas": numeric_deltas(
            stage_diff_metrics(before),
            stage_diff_metrics(after),
            scope="regional_stage",
        ),
        "exchange_channel_diff": compare_exchange_channels(before, after),
        "worker_pipeline_diff": compare_worker_pipelines(before, after),
    }


def semantic_stage_index(
    stages: Mapping[str, Mapping[str, Any]], keys: set[str]
) -> dict[str, list[str]]:
    result: dict[str, list[str]] = defaultdict(list)
    for key in keys:
        stage = stages[key]
        semantic_key = "/".join(
            (
                f"region:{stage.get('region') or 'unknown'}",
                f"kind:{stage.get('kind') or 'unknown'}",
                f"level:{stage.get('citus_nesting_level', 'unknown')}",
            )
        )
        result[semantic_key].append(key)
    return result


def indexed_distributed_stages(document: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    view = document.get("distributed_stage_view")
    if not isinstance(view, Mapping) or not isinstance(view.get("stages"), list):
        view = build_distributed_stage_view(get_operator_execution_graph(document))
    stages = view.get("stages") if isinstance(view, Mapping) else []
    if not isinstance(stages, list):
        return {}
    result = {}
    for stage in stages:
        if not isinstance(stage, Mapping):
            continue
        key = str(
            stage.get("comparison_key")
            or (
                f"region:{stage.get('region') or 'unknown'}/"
                f"kind:{stage.get('kind') or 'unknown'}/"
                f"ordinal:{stage.get('citus_stage_ordinal', 'unknown')}/"
                f"level:{stage.get('citus_nesting_level', 'unknown')}"
            )
        )
        if key in result:
            suffix = 2
            while f"{key}/occurrence:{suffix}" in result:
                suffix += 1
            key = f"{key}/occurrence:{suffix}"
        result[key] = stage
    return result


def compare_worker_pipelines(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    left = pipeline_index(before)
    right = pipeline_index(after)
    matched = []
    for key in sorted(set(left) & set(right)):
        before_pipeline = left[key]
        after_pipeline = right[key]
        before_phases = phase_index(before_pipeline)
        after_phases = phase_index(after_pipeline)
        phase_diffs = []
        for phase_kind in sorted(set(before_phases) & set(after_phases)):
            phase_diffs.append(
                {
                    "phase_kind": phase_kind,
                    "metric_deltas": numeric_deltas(
                        phase_diff_metrics(before_phases[phase_kind]),
                        phase_diff_metrics(after_phases[phase_kind]),
                        scope=f"worker_phase:{phase_kind}",
                    ),
                }
            )
        matched.append(
            {
                "comparison_key": key,
                "before_pipeline_id": before_pipeline.get("worker_pipeline_id"),
                "after_pipeline_id": after_pipeline.get("worker_pipeline_id"),
                "metric_deltas": numeric_deltas(
                    pipeline_diff_metrics(before_pipeline),
                    pipeline_diff_metrics(after_pipeline),
                    scope="worker_pipeline",
                ),
                "phase_diffs": phase_diffs,
                "removed_phase_kinds": sorted(set(before_phases) - set(after_phases)),
                "added_phase_kinds": sorted(set(after_phases) - set(before_phases)),
            }
        )
    return {
        "matched_pipeline_count": len(matched),
        "matched_pipelines": matched,
        "removed_pipeline_keys": sorted(set(left) - set(right)),
        "added_pipeline_keys": sorted(set(right) - set(left)),
    }


def pipeline_index(stage: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    pipelines = stage.get("worker_pipelines")
    if not isinstance(pipelines, list):
        return {}
    return {
        str(pipeline.get("comparison_key") or pipeline.get("worker_host")): pipeline
        for pipeline in pipelines
        if isinstance(pipeline, Mapping)
    }


def phase_index(pipeline: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    phases = pipeline.get("phases")
    if not isinstance(phases, list):
        return {}
    return {
        str(phase.get("kind")): phase
        for phase in phases
        if isinstance(phase, Mapping) and phase.get("kind")
    }


def compare_exchange_channels(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    left = exchange_channel_index(before)
    right = exchange_channel_index(after)
    matched = []
    for key in sorted(set(left) & set(right)):
        matched.append(
            {
                "comparison_key": key,
                "before_channel_id": left[key].get("channel_id"),
                "after_channel_id": right[key].get("channel_id"),
                "metric_deltas": numeric_deltas(
                    exchange_channel_metrics(left[key]),
                    exchange_channel_metrics(right[key]),
                    scope="partition_exchange_channel",
                ),
            }
        )
    return {
        "matched_channel_count": len(matched),
        "matched_channels": matched,
        "removed_channel_keys": sorted(set(left) - set(right)),
        "added_channel_keys": sorted(set(right) - set(left)),
        "identity_basis": (
            "input_family_destination_partition_and_target_worker"
        ),
    }


def exchange_channel_index(stage: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    result = {}
    phases = stage.get("phases")
    if not isinstance(phases, list):
        return result
    for phase in phases:
        if not isinstance(phase, Mapping) or phase.get("kind") != "partition_exchange":
            continue
        channels = phase.get("exchange_channels")
        if not isinstance(channels, list):
            continue
        for channel in channels:
            if not isinstance(channel, Mapping):
                continue
            key = str(channel.get("comparison_key") or channel.get("channel_id") or "")
            if key:
                result[key] = channel
    return result


def exchange_channel_metrics(channel: Mapping[str, Any]) -> dict[str, float]:
    lifecycle = mapping_value(channel.get("artifact_lifecycle"))
    replicas = mapping_value(lifecycle.get("target_local_replicas"))
    return compact_numeric_mapping(
        {
            "source_fragment_count": channel.get("source_partition_count"),
            "consumer_execution_count": len(channel.get("consumer_execution_node_ids") or []),
            "reader_operator_count": len(channel.get("reader_operator_node_ids") or []),
            "target_replica_batch_count": len(replicas.get("transfer_batch_ids") or []),
            "fetch_event_count": replicas.get("fetch_event_count"),
        }
    )


def stage_diff_metrics(stage: Mapping[str, Any]) -> dict[str, float]:
    movement = mapping_value(stage.get("data_movement"))
    return compact_numeric_mapping(
        {
            "observed_worker_execution_count": stage.get("observed_worker_execution_count"),
            "materialized_intermediate_bytes": nested_value(
                movement, "materialized_intermediate_result", "value"
            ),
            "tuple_data_received_bytes": nested_value(
                movement, "tuple_data_received_from_nodes", "value"
            ),
            "stage_output_rows": nested_value(movement, "stage_output_rows", "value"),
        }
    )


def pipeline_diff_metrics(pipeline: Mapping[str, Any]) -> dict[str, float]:
    timing = mapping_value(pipeline.get("timing"))
    return compact_numeric_mapping(
        {
            "execution_count": pipeline.get("execution_count"),
            "backend_session_count": pipeline.get("backend_session_count"),
            "wall_span_ms": timing.get("wall_span_ms"),
            "summed_execution_ms": timing.get("summed_execution_ms"),
            "peak_concurrency": timing.get("peak_concurrency"),
        }
    )


def phase_diff_metrics(phase: Mapping[str, Any]) -> dict[str, float]:
    timing = mapping_value(phase.get("timing"))
    output = mapping_value(phase.get("output"))
    return compact_numeric_mapping(
        {
            "execution_count": phase.get("execution_count"),
            "control_execution_count": phase.get("control_execution_count"),
            "result_set_count": phase.get("result_set_count"),
            "wall_span_ms": timing.get("wall_span_ms"),
            "bounded_window_ms": timing.get("window_ms"),
            "summed_execution_ms": timing.get("summed_execution_ms"),
            "peak_concurrency": timing.get("peak_concurrency"),
            "actual_rows_sum": output.get("actual_rows_sum"),
        }
    )


def numeric_deltas(
    before: Mapping[str, float],
    after: Mapping[str, float],
    *,
    scope: str,
) -> list[dict[str, float | str]]:
    result = []
    for name in sorted(set(before) & set(after)):
        left = before[name]
        right = after[name]
        result.append(
            {
                "property": name,
                "unit": diff_metric_unit(name),
                "scope": scope,
                "before": left,
                "after": right,
                "delta": right - left,
            }
        )
    return result


def diff_metric_unit(name: str) -> str:
    if name.endswith("_bytes"):
        return "bytes"
    if name.endswith("_rows") or name == "actual_rows_sum":
        return "rows"
    if name.endswith("_ms"):
        return "milliseconds"
    if name in {"average_concurrency", "peak_concurrency"}:
        return "concurrent_statements"
    return "count"


def compact_numeric_mapping(values: Mapping[str, Any]) -> dict[str, float]:
    return {
        key: number
        for key, value in values.items()
        if (number := finite_number(value)) is not None
    }


def mapping_value(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def nested_value(value: Mapping[str, Any], first: str, second: str) -> Any:
    nested = value.get(first)
    return nested.get(second) if isinstance(nested, Mapping) else None


def compare_temporal_execution(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    before_summary = temporal_summary(before)
    after_summary = temporal_summary(after)
    deltas = []
    for name in (
        "gac_duration_ms",
        "distributed_execution_span_lower_estimate_ms",
        "distributed_execution_span_upper_estimate_ms",
        "max_clock_uncertainty_ms",
        "planner_async_capable_count",
        "regional_overlap_ms",
        "minimum_concurrent_regional_time_ms",
        "max_regional_concurrency",
        "max_worker_task_concurrency",
        "max_tasks_in_single_region",
        "max_tasks_on_single_worker",
        "task_gather_node_count",
        "task_parallel_workers_launched",
    ):
        before_value = finite_number(before_summary.get(name))
        after_value = finite_number(after_summary.get(name))
        if before_value is None or after_value is None:
            continue
        deltas.append(
            {
                "property": name,
                "before": before_value,
                "after": after_value,
                "delta": after_value - before_value,
            }
        )
    return {
        "before": before_summary,
        "after": after_summary,
        "deltas": deltas,
        "completion_chain_change": {
            "before_status": before_summary.get("completion_chain_status"),
            "after_status": after_summary.get("completion_chain_status"),
            "before_selected_region": before_summary.get(
                "completion_chain_selected_region"
            ),
            "after_selected_region": after_summary.get(
                "completion_chain_selected_region"
            ),
            "before_selected_task_interval_id": before_summary.get(
                "completion_chain_selected_task_interval_id"
            ),
            "after_selected_task_interval_id": after_summary.get(
                "completion_chain_selected_task_interval_id"
            ),
            "before_selected_task_identity": before_summary.get(
                "completion_chain_selected_task_identity"
            ),
            "after_selected_task_identity": after_summary.get(
                "completion_chain_selected_task_identity"
            ),
        },
        "interpretation": (
            "Wall-clock overlap describes observed concurrency. EXPLAIN operator "
            "times remain inclusive and are not summed as independent costs."
        ),
    }


def temporal_summary(document: Mapping[str, Any]) -> dict[str, Any]:
    view = document.get("temporal_execution_view")
    if not isinstance(view, Mapping):
        return {"status": "unavailable"}
    async_execution = view.get("async_execution")
    if not isinstance(async_execution, Mapping):
        async_execution = {}
    duration_evidence = async_execution.get("duration_evidence")
    if not isinstance(duration_evidence, Mapping):
        duration_evidence = {}
    concurrency = view.get("concurrency")
    if not isinstance(concurrency, Mapping):
        concurrency = {}
    regional = concurrency.get("regional")
    if not isinstance(regional, Mapping):
        regional = {}
    worker_tasks = concurrency.get("worker_tasks")
    if not isinstance(worker_tasks, Mapping):
        worker_tasks = {}
    coverage = view.get("coverage")
    if not isinstance(coverage, Mapping):
        coverage = {}
    task_coverage = coverage.get("task_wall_clock")
    if not isinstance(task_coverage, Mapping):
        task_coverage = {}
    parallelism = view.get("parallelism_layers")
    if not isinstance(parallelism, Mapping):
        parallelism = {}
    regional_tasks = parallelism.get("regional_coordinator_to_tasks")
    if not isinstance(regional_tasks, Mapping):
        regional_tasks = {}
    worker_parallelism = parallelism.get("concurrent_tasks_on_workers")
    if not isinstance(worker_parallelism, Mapping):
        worker_parallelism = {}
    task_parallelism = parallelism.get("postgresql_parallel_query_inside_task")
    if not isinstance(task_parallelism, Mapping):
        task_parallelism = {}
    overlaps = async_execution.get("observed_cross_region_overlaps")
    if not isinstance(overlaps, list):
        overlaps = []
    critical_path = view.get("critical_path")
    if not isinstance(critical_path, Mapping):
        critical_path = {}
    duration_bounds = critical_path.get("duration_bounds_ms")
    if not isinstance(duration_bounds, Mapping):
        duration_bounds = {}
    intervals = view.get("wall_clock_intervals")
    if not isinstance(intervals, list):
        intervals = []
    clock_uncertainties = [
        value
        for item in intervals
        if isinstance(item, Mapping)
        if (value := finite_number(item.get("clock_uncertainty_ms"))) is not None
    ]
    selected_task_interval_id = critical_path.get("selected_task_interval_id")
    selected_task_interval = next(
        (
            item
            for item in intervals
            if isinstance(item, Mapping)
            and item.get("interval_id") == selected_task_interval_id
        ),
        {},
    )
    return {
        "status": "available",
        "timeline_id": view.get("timeline_id"),
        "gac_duration_ms": duration_evidence.get("gac_duration_ms"),
        "completion_chain_status": critical_path.get("status") or "unavailable",
        "distributed_execution_span_lower_estimate_ms": duration_bounds.get("lower_ms"),
        "distributed_execution_span_upper_estimate_ms": duration_bounds.get("upper_ms"),
        "distributed_execution_span_relation_to_wall_clock": (
            "overlaps_with_clock_uncertainty"
            if any(clock_uncertainties)
            else "same_runtime_boundary"
        ),
        "completion_chain_selected_region": critical_path.get("selected_region"),
        "completion_chain_selected_task_interval_id": critical_path.get(
            "selected_task_interval_id"
        ),
        "completion_chain_selected_task_identity": "|".join(
            str(selected_task_interval.get(name) or "")
            for name in ("region", "task_id", "shard_id", "worker_endpoint")
        ),
        "max_clock_uncertainty_ms": (
            max(clock_uncertainties) if clock_uncertainties else None
        ),
        "planner_async_capable_count": async_execution.get(
            "planner_async_capable_count"
        ),
        "regional_overlap_ms": sum(
            value
            for item in overlaps
            if isinstance(item, Mapping)
            if (value := finite_number(item.get("overlap_ms"))) is not None
        ),
        "minimum_concurrent_regional_time_ms": duration_evidence.get(
            "regional_concurrency_excess_lower_bound_ms"
        ),
        "max_regional_concurrency": regional.get("max_observed_concurrency"),
        "max_worker_task_concurrency": worker_tasks.get(
            "max_observed_concurrency"
        ),
        "max_tasks_in_single_region": maximum_group_concurrency(
            regional_tasks.get("by_region")
        ),
        "max_tasks_on_single_worker": maximum_group_concurrency(
            worker_parallelism.get("by_worker")
        ),
        "task_gather_node_count": task_parallelism.get("gather_node_count"),
        "task_parallel_workers_launched": task_parallelism.get(
            "workers_launched_total"
        ),
        "task_intervals_observed": task_coverage.get("observed"),
        "task_intervals_expected": task_coverage.get("expected"),
    }


def maximum_group_concurrency(value: Any) -> int | None:
    if not isinstance(value, list):
        return None
    observed = [
        int(item.get("max_observed_concurrency") or 0)
        for item in value
        if isinstance(item, Mapping)
    ]
    return max(observed) if observed else 0


def named_collection(
    name: str, items: list[dict[str, Any]], policy: OutputPolicy
) -> dict[str, Any]:
    summary = collection_summary(items, policy)
    return {
        name: summary["items"],
        f"{name}_count": summary["item_count"],
        f"{name}_sha256": summary["items_sha256"],
        f"{name}_truncated": summary["items_truncated"],
    }


def summarized_alignment(
    alignment: Mapping[str, Any], policy: OutputPolicy
) -> dict[str, Any]:
    return {
        "summary": json_value(alignment.get("summary") or {}),
        **named_collection(
            "matched_operators",
            list(alignment.get("matched_operators") or []),
            policy,
        ),
        **named_collection(
            "removed_operators",
            list(alignment.get("removed_operators") or []),
            policy,
        ),
        **named_collection(
            "added_operators",
            list(alignment.get("added_operators") or []),
            policy,
        ),
        "interpretation": json_value(alignment.get("interpretation") or {}),
    }


def align_operators(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    before_nodes = operator_nodes(before)
    after_nodes = operator_nodes(after)
    before_contexts = operator_contexts(before)
    after_contexts = operator_contexts(after)
    matched: list[dict[str, Any]] = []
    remaining_before = set(before_nodes)
    remaining_after = set(after_nodes)

    for node_id in sorted(remaining_before & remaining_after):
        left = before_nodes[node_id]
        right = after_nodes[node_id]
        if operator_kind_type(left) != operator_kind_type(right):
            continue
        matched.append(operator_pair(left, right, "identity_exact"))
        remaining_before.remove(node_id)
        remaining_after.remove(node_id)

    before_by_key = structural_operator_index(
        before_nodes, remaining_before, before_contexts, include_plan_path=True
    )
    after_by_key = structural_operator_index(
        after_nodes, remaining_after, after_contexts, include_plan_path=True
    )
    for key in sorted(set(before_by_key) & set(after_by_key), key=str):
        left_ids = before_by_key[key]
        right_ids = after_by_key[key]
        if len(left_ids) != 1 or len(right_ids) != 1:
            continue
        left_id = left_ids[0]
        right_id = right_ids[0]
        matched.append(
            operator_pair(
                before_nodes[left_id], after_nodes[right_id], "path_exact"
            )
        )
        remaining_before.remove(left_id)
        remaining_after.remove(right_id)

    before_by_key = structural_operator_index(
        before_nodes, remaining_before, before_contexts, include_plan_path=False
    )
    after_by_key = structural_operator_index(
        after_nodes, remaining_after, after_contexts, include_plan_path=False
    )
    for key in sorted(set(before_by_key) & set(after_by_key), key=str):
        left_ids = before_by_key[key]
        right_ids = after_by_key[key]
        if len(left_ids) != 1 or len(right_ids) != 1:
            continue
        left_id = left_ids[0]
        right_id = right_ids[0]
        matched.append(
            operator_pair(before_nodes[left_id], after_nodes[right_id], "structural")
        )
        remaining_before.remove(left_id)
        remaining_after.remove(right_id)

    confidence_counts = Counter(pair["confidence"] for pair in matched)
    changed_count = sum(bool(pair["property_deltas"]) for pair in matched)
    return {
        "summary": {
            "before_operator_count": len(before_nodes),
            "after_operator_count": len(after_nodes),
            "identity_exact_match_count": confidence_counts["identity_exact"],
            "path_exact_match_count": confidence_counts["path_exact"],
            "structural_match_count": confidence_counts["structural"],
            "matched_with_metric_change_count": changed_count,
            "removed_operator_count": len(remaining_before),
            "added_operator_count": len(remaining_after),
            "domain_only_fallback": bool(remaining_before or remaining_after),
        },
        "matched_operators": sorted(
            matched, key=lambda value: (value["confidence"], value["before_id"])
        ),
        "removed_operators": [
            operator_summary(before_nodes[node_id])
            for node_id in sorted(remaining_before)
        ],
        "added_operators": [
            operator_summary(after_nodes[node_id]) for node_id in sorted(remaining_after)
        ],
        "interpretation": {
            "identity_exact": "same canonical operator identity and operator type",
            "path_exact": (
                "same normalized plan fingerprint, backend scope, and plan path"
            ),
            "structural": (
                "unique match by layer, operator type, relation/index, join role, "
                "and normalized predicate"
            ),
            "domain_only": (
                "unmatched operators are compared only through aggregate flow and "
                "regime evidence"
            ),
        },
    }


def operator_nodes(document: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    graph = get_operator_execution_graph(document)
    nodes = {
        str(node["id"]): node
        for node in graph.get("nodes", [])
        if str(node.get("kind")) in OPERATOR_KINDS
    }
    task_bound_workers = task_bound_worker_operators(graph)
    if not task_bound_workers:
        return nodes
    return {
        node_id: node
        for node_id, node in nodes.items()
        if node.get("kind") != "worker_operator" or node_id in task_bound_workers
    }


def task_bound_worker_operators(graph: Mapping[str, Any]) -> set[str]:
    edges = list(graph.get("edges", []))
    task_bound_executions = {
        str(edge.get("target"))
        for edge in edges
        if edge.get("relation") in {
            "actual_worker_execution",
            "group_scoped_worker_execution",
        }
    }
    roots = {
        str(edge.get("target"))
        for edge in edges
        if edge.get("relation") == "actual_worker_plan"
        and str(edge.get("source")) in task_bound_executions
    }
    children: dict[str, list[str]] = defaultdict(list)
    for edge in edges:
        if edge.get("relation") == "plan_child":
            children[str(edge.get("source"))].append(str(edge.get("target")))
    result: set[str] = set()
    stack = list(roots)
    while stack:
        node_id = stack.pop()
        if node_id in result:
            continue
        result.add(node_id)
        stack.extend(children.get(node_id, []))
    return result


def operator_contexts(document: Mapping[str, Any]) -> dict[str, str]:
    graph = get_operator_execution_graph(document)
    nodes = {str(node["id"]): node for node in graph.get("nodes", [])}
    edges = list(graph.get("edges", []))
    contexts: dict[str, str] = {}

    inventory = document.get("artifact_inventory")
    if not isinstance(inventory, Mapping):
        inventory = {}
    artifact_sessions = {
        str(item.get("artifact_id")): item.get("session_identity", {})
        for item in inventory.get("artifacts", [])
        if isinstance(item, Mapping)
    }
    for node_id, node in nodes.items():
        if node.get("kind") != "regional_operator":
            continue
        artifact_id = str(
            node.get("attributes", {}).get("evidence_artifact_id") or ""
        )
        session = artifact_sessions.get(artifact_id, {})
        if isinstance(session, Mapping):
            contexts[node_id] = f"region:{session.get('region') or ''}"

    task_by_execution = {
        str(edge.get("target")): nodes.get(str(edge.get("source")), {})
        for edge in edges
        if edge.get("relation") in {
            "actual_worker_execution",
            "group_scoped_worker_execution",
        }
    }
    children: dict[str, list[str]] = defaultdict(list)
    for edge in edges:
        if edge.get("relation") == "plan_child":
            children[str(edge.get("source"))].append(str(edge.get("target")))
    for edge in edges:
        if edge.get("relation") != "actual_worker_plan":
            continue
        execution_id = str(edge.get("source"))
        task = task_by_execution.get(execution_id)
        if not isinstance(task, Mapping):
            continue
        attrs = task.get("attributes", {})
        if not isinstance(attrs, Mapping):
            continue
        relations = attrs.get("physical_relations") or attrs.get(
            "inferred_shard_ids"
        ) or []
        if not isinstance(relations, list):
            relations = [relations]
        context = "|".join(
            (
                f"region:{attrs.get('region') or ''}",
                f"query:{attrs.get('normalized_query_hash') or ''}",
                "relations:" + ",".join(sorted(str(value) for value in relations)),
            )
        )
        stack = [str(edge.get("target"))]
        while stack:
            operator_id = stack.pop()
            if operator_id in contexts:
                continue
            contexts[operator_id] = context
            stack.extend(children.get(operator_id, []))
    return contexts


def operator_kind_type(node: Mapping[str, Any]) -> tuple[str, str]:
    return (
        str(node.get("kind") or "unknown"),
        str(
            node.get("attributes", {})
            .get("properties", {})
            .get("Node Type")
            or "unknown"
        ),
    )


def structural_operator_index(
    nodes: Mapping[str, Mapping[str, Any]],
    node_ids: set[str],
    contexts: Mapping[str, str] | None = None,
    *,
    include_plan_path: bool,
) -> dict[tuple[str, ...], list[str]]:
    result: dict[tuple[str, ...], list[str]] = defaultdict(list)
    contexts = contexts or {}
    for node_id in node_ids:
        node = nodes[node_id]
        attrs = node.get("attributes", {})
        props = attrs.get("properties", {})
        predicate = first_operator_value(
            props, "Hash Cond", "Merge Cond", "Join Filter", "Index Cond", "Filter"
        )
        key = (
            str(node.get("kind") or ""),
            str(props.get("Node Type") or ""),
            normalized_relation(props.get("Relation Name")),
            normalized_relation(props.get("Index Name")),
            str(props.get("Join Type") or ""),
            str(props.get("Parent Relationship") or ""),
            normalize_expression(predicate),
            str(contexts.get(node_id) or ""),
            (
                "/".join(str(value) for value in attrs.get("plan_path") or [])
                if include_plan_path
                else ""
            ),
        )
        result[key].append(node_id)
    return result


def operator_pair(
    before: Mapping[str, Any], after: Mapping[str, Any], confidence: str
) -> dict[str, Any]:
    before_props = before.get("attributes", {}).get("properties", {})
    after_props = after.get("attributes", {}).get("properties", {})
    deltas = []
    for name in comparison_plan_properties():
        before_value = before_props.get(name)
        after_value = after_props.get(name)
        direction = value_direction(before_value, after_value)
        if direction in {"unchanged", "unavailable"}:
            continue
        deltas.append(
            {
                "property": name,
                "before": before_value,
                "after": after_value,
                "delta": numeric_delta(before_value, after_value),
                "direction": direction,
            }
        )
    return {
        "before_id": str(before["id"]),
        "after_id": str(after["id"]),
        "confidence": confidence,
        "before_operator": operator_summary(before),
        "after_operator": operator_summary(after),
        "property_deltas": deltas,
    }


def operator_summary(node: Mapping[str, Any]) -> dict[str, Any]:
    attrs = node.get("attributes", {})
    props = attrs.get("properties", {})
    return {
        "id": str(node.get("id") or ""),
        "layer": LAYER_BY_KIND.get(str(node.get("kind")), "unknown"),
        "operator_type": props.get("Node Type"),
        "relation": props.get("Relation Name"),
        "index": props.get("Index Name"),
        "plan_path": json_value(attrs.get("plan_path") or []),
    }


def first_operator_value(properties: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if properties.get(name) is not None:
            return properties.get(name)
    return None


def normalized_relation(value: Any) -> str:
    return re.sub(r"_\d+$", "_<shard>", str(value or "").strip().lower())


def normalize_expression(value: Any) -> str:
    text = " ".join(str(value or "").lower().split())
    text = re.sub(r"'[^']*'", "?", text)
    return re.sub(r"\b\d+(?:\.\d+)?\b", "?", text)


def select_signal_deltas(
    domain_deltas: list[dict[str, Any]], names: set[str]
) -> list[dict[str, Any]]:
    return [
        {"domain_id": domain["domain_id"], **json_value(signal)}
        for domain in domain_deltas
        for signal in domain.get("signals", [])
        if signal.get("name") in names
    ]


def compare_context(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> list[dict[str, Any]]:
    left = flatten_context(before.get("execution_state", {}).get("context", {}))
    right = flatten_context(after.get("execution_state", {}).get("context", {}))
    return [
        {
            "path": path,
            "before": left.get(path),
            "after": right.get(path),
        }
        for path in sorted(set(left) | set(right))
        if left.get(path) != right.get(path)
    ]


def flatten_context(value: Any, prefix: str = "") -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {prefix or "$": json_value(value)}
    result: dict[str, Any] = {}
    for key, item in value.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(item, Mapping):
            result.update(flatten_context(item, path))
        else:
            result[path] = json_value(item)
    return result


def compare_task_placements(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    *,
    output_policy: OutputPolicy,
) -> dict[str, Any]:
    left = task_placements(before)
    right = task_placements(after)
    common = sorted(set(left) & set(right))
    moved = [
        {
            "task_identity": key,
            "before_worker": left[key]["worker_endpoint"],
            "after_worker": right[key]["worker_endpoint"],
        }
        for key in common
        if left[key]["worker_endpoint"] != right[key]["worker_endpoint"]
    ]
    removed = [left[key] for key in sorted(set(left) - set(right))]
    added = [right[key] for key in sorted(set(right) - set(left))]
    return {
        "summary": {
            "before_task_count": len(left),
            "after_task_count": len(right),
            "matched_task_identity_count": len(common),
            "moved_task_count": len(moved),
            "removed_task_count": len(removed),
            "added_task_count": len(added),
        },
        "worker_task_counts_before": task_count_by_worker(left),
        "worker_task_counts_after": task_count_by_worker(right),
        **named_collection("moved_tasks", moved, output_policy),
        **named_collection("removed_tasks", removed, output_policy),
        **named_collection("added_tasks", added, output_policy),
        "identity_note": (
            "Uses declared task/shard identity when available; otherwise it uses "
            "region, normalized task SQL, and inferred physical shard identity."
        ),
    }


def task_placements(document: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    duplicates: Counter[str] = Counter()
    for node in get_operator_execution_graph(document).get("nodes", []):
        if node.get("kind") != "citus_task":
            continue
        attrs = node.get("attributes", {})
        identity = task_placement_identity(attrs)
        duplicates[identity] += 1
        unique_identity = (
            identity if duplicates[identity] == 1 else f"{identity}#{duplicates[identity]}"
        )
        result[unique_identity] = {
            "task_identity": unique_identity,
            "region": attrs.get("region"),
            "task_id": attrs.get("task_id") or None,
            "shard_id": attrs.get("shard_id") or None,
            "inferred_shard_ids": json_value(attrs.get("inferred_shard_ids") or []),
            "physical_relations": json_value(attrs.get("physical_relations") or []),
            "worker_endpoint": attrs.get("worker_endpoint") or attrs.get("worker"),
        }
    return result


def task_placement_identity(attributes: Mapping[str, Any]) -> str:
    region = str(attributes.get("region") or "unknown")
    task_id = str(attributes.get("task_id") or "")
    shard_id = str(attributes.get("shard_id") or "")
    if task_id or shard_id:
        return f"{region}:task={task_id or '?'}:shard={shard_id or '?'}"
    shards = ",".join(str(value) for value in attributes.get("inferred_shard_ids") or [])
    query_hash = str(attributes.get("normalized_query_hash") or "unknown")
    return f"{region}:sql={query_hash}:shards={shards or '?'}"


def task_count_by_worker(
    placements: Mapping[str, Mapping[str, Any]],
) -> dict[str, int]:
    counts = Counter(
        str(value.get("worker_endpoint") or "unknown") for value in placements.values()
    )
    return dict(sorted(counts.items()))


def compare_domains(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> list[dict[str, Any]]:
    before_domains = domain_index(before)
    after_domains = domain_index(after)
    result: list[dict[str, Any]] = []
    for domain_id in sorted(set(before_domains) | set(after_domains)):
        before_domain = before_domains.get(domain_id, {})
        after_domain = after_domains.get(domain_id, {})
        before_signals = signal_index(before_domain)
        after_signals = signal_index(after_domain)
        signal_deltas = []
        for name in sorted(set(before_signals) | set(after_signals)):
            left = before_signals.get(name, {})
            right = after_signals.get(name, {})
            before_value = left.get("value")
            after_value = right.get("value")
            delta = numeric_delta(before_value, after_value)
            signal_deltas.append(
                {
                    "name": name,
                    "unit": right.get("unit") or left.get("unit"),
                    "before": before_value,
                    "after": after_value,
                    "delta": delta,
                    "direction": value_direction(before_value, after_value),
                    "before_availability": left.get("availability", "unavailable"),
                    "after_availability": right.get("availability", "unavailable"),
                }
            )
        result.append(
            {
                "domain_id": domain_id,
                "before_evidence_status": before_domain.get("evidence_status", "unavailable"),
                "after_evidence_status": after_domain.get("evidence_status", "unavailable"),
                "signals": signal_deltas,
            }
        )
    return result


def domain_index(document: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {
        str(domain.get("domain_id")): domain
        for domain in document.get("regime_characterization", {}).get("domains", [])
    }


def signal_index(domain: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {str(item.get("name")): item for item in domain.get("signals", [])}


def numeric_delta(before: Any, after: Any) -> float | None:
    left = finite_number(before)
    right = finite_number(after)
    if left is None or right is None:
        return None
    return right - left


def value_direction(before: Any, after: Any) -> str:
    if before is None or after is None:
        return "unavailable"
    if before == after:
        return "unchanged"
    left = finite_number(before)
    right = finite_number(after)
    if left is None or right is None:
        return "changed"
    return "increased" if right > left else "decreased"


def finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    numeric = float(value)
    return numeric if math.isfinite(numeric) else None


def is_intervention_record(value: Mapping[str, Any]) -> bool:
    return value.get("schema_version") in SUPPORTED_INTERVENTION_RECORD_SCHEMA_VERSIONS
