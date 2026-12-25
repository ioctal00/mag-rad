from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from typing import Any

from citracer.analysis.metric_catalog import coverage_plan_properties

EVIDENCE_COVERAGE_SCHEMA_VERSION = "citracer-evidence-coverage-v1"


def build_evidence_coverage(
    logical: Mapping[str, Any],
    artifact_inventory: Mapping[str, Any],
    temporal: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    nodes = list(logical.get("nodes", []))
    edges = list(logical.get("edges", []))
    by_kind: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for node in nodes:
        by_kind[str(node.get("kind"))].append(node)
    relation_counts = Counter(str(edge.get("relation")) for edge in edges)

    layers: dict[str, Any] = {}
    for layer, kind in (
        ("gac", "gac_operator"),
        ("regional", "regional_operator"),
        ("worker", "worker_operator"),
    ):
        operators = by_kind[kind]
        layers[layer] = {
            "operator_count": len(operators),
            "metric_availability": metric_availability(operators),
        }

    task_count = len(by_kind["citus_task"])
    matched_tasks = relation_counts["actual_worker_execution"]
    group_scoped_workers = relation_counts["group_scoped_worker_execution"]
    coordinator_local_tasks = relation_counts["coordinator_local_execution"]
    repartition_stage_workers = relation_counts["repartition_stage_worker_execution"]
    nested_worker_executions = relation_counts["nested_worker_execution"]
    ambiguous_worker = (
        relation_counts["ambiguous_worker_evidence"]
        + relation_counts["unclassified_worker_evidence"]
    )
    unmatched_worker = relation_counts["unmatched_worker_evidence"]
    timing = timing_capability(by_kind, task_count=task_count, temporal=temporal)
    artifacts = list(artifact_inventory.get("artifacts", []))
    artifact_kinds = Counter(str(item.get("kind")) for item in artifacts)

    logical_coverage = logical.get("coverage", {})
    worker_coverage = logical_coverage.get("actual_worker_plans", {})
    unlisted_repartition = worker_coverage.get("unlisted_repartition_tasks", 0)
    resolved_repartition = worker_coverage.get("resolved_repartition_tasks", 0)
    unresolved_repartition = worker_coverage.get("unresolved_repartition_tasks", 0)
    missing_repartition_map_tasks = worker_coverage.get(
        "missing_repartition_map_tasks", 0
    )
    required_plan_layers = (
        "gac_plan",
        "fdw_dispatch",
        "regional_plan",
        "actual_worker_plans",
    )
    plans_status = (
        "complete"
        if all(
            isinstance(logical_coverage.get(layer), Mapping)
            and logical_coverage[layer].get("status")
            in {"complete", "not_applicable"}
            for layer in required_plan_layers
        )
        else "partial"
    )
    matched_fdw_dispatches = len(
        {
            str(edge.get("source"))
            for edge in edges
            if edge.get("relation") == "dispatches_to"
        }
    )
    matched_regional_targets = len(
        {
            str(edge.get("target"))
            for edge in edges
            if edge.get("relation") == "dispatches_to"
        }
    )
    unmatched_regional_executions = (
        max(len(by_kind["regional_execution"]) - matched_regional_targets, 0)
        if by_kind["fdw_dispatch"]
        else 0
    )
    exact_identity = (
        relation_counts["ambiguous_dispatch"] == 0
        and not unresolved_repartition
        and not missing_repartition_map_tasks
        and unmatched_regional_executions == 0
        and ambiguous_worker == 0
        and unmatched_worker == 0
        and max(
            task_count
            - matched_tasks
            - group_scoped_workers
            - coordinator_local_tasks,
            0,
        )
        == 0
    )
    identity_status = (
        "bounded" if exact_identity and group_scoped_workers else (
            "complete" if exact_identity else "partial"
        )
    )

    return {
        "schema_version": EVIDENCE_COVERAGE_SCHEMA_VERSION,
        "identity": {
            "status": identity_status,
            "fdw_dispatches": len(by_kind["fdw_dispatch"]),
            "matched_fdw_dispatches": matched_fdw_dispatches,
            "matched_regional_executions": relation_counts["dispatches_to"],
            "ambiguous_regional_dispatches": relation_counts["ambiguous_dispatch"],
            "citus_tasks": task_count,
            **({"unlisted_repartition_tasks": unlisted_repartition} if unlisted_repartition else {}),
            **({"resolved_repartition_tasks": resolved_repartition} if resolved_repartition else {}),
            **(
                {"unresolved_repartition_tasks": unresolved_repartition}
                if unresolved_repartition else {}
            ),
            **(
                {"missing_repartition_map_tasks": missing_repartition_map_tasks}
                if missing_repartition_map_tasks else {}
            ),
            "matched_worker_executions": matched_tasks,
            "group_scoped_worker_executions": group_scoped_workers,
            "coordinator_local_tasks": coordinator_local_tasks,
            "repartition_stage_worker_executions": repartition_stage_workers,
            "nested_worker_executions": nested_worker_executions,
            "missing_worker_executions": max(
                task_count
                - matched_tasks
                - group_scoped_workers
                - coordinator_local_tasks,
                0,
            ),
            "ambiguous_worker_executions": ambiguous_worker,
            "unmatched_worker_executions": unmatched_worker,
            "auxiliary_worker_executions": relation_counts["auxiliary_worker_evidence"],
            "attribution_status": (
                "partial_task_identity" if unresolved_repartition else
                "bounded_to_equivalent_execution_group"
                if group_scoped_workers
                else "repartition_partition_identity" if resolved_repartition
                else "exact"
            ),
        },
        "plans": {"status": plans_status, **layers},
        "timing": timing,
        "artifacts": {
            "status": "recorded" if artifacts else "unavailable",
            "artifact_count": len(artifacts),
            "by_kind": dict(sorted(artifact_kinds.items())),
            "embedded_payloads": sum("payload" in item for item in artifacts),
            "checksummed": sum(bool(item.get("sha256")) for item in artifacts),
        },
        "interpretation": {
            "no_scalar_score": True,
            "missing_metric": "not treated as zero",
            "critical_path": "reported only when task-relative timing is available",
            "ambient_host_metrics": "excluded from query-attributed coverage",
        },
    }


def metric_availability(operators: list[Mapping[str, Any]]) -> dict[str, Any]:
    metrics: dict[str, Any] = {}
    for metric in coverage_plan_properties():
        observed = 0
        for node in operators:
            properties = node.get("attributes", {}).get("properties", {})
            if isinstance(properties, Mapping) and properties.get(metric) is not None:
                observed += 1
        metrics[metric] = {
            "observed_operator_count": observed,
            "operator_count": len(operators),
            "status": "unavailable" if observed == 0 else (
                "complete" if observed == len(operators) else "partial"
            ),
        }
    return metrics


def timing_capability(
    by_kind: Mapping[str, list[Mapping[str, Any]]],
    *,
    task_count: int,
    temporal: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    layer_counts: dict[str, Any] = {}
    for layer, kind in (
        ("gac", "gac_operator"),
        ("regional", "regional_operator"),
        ("worker", "worker_operator"),
    ):
        operators = by_kind[kind]
        observed = sum(
            isinstance(node.get("attributes", {}).get("properties"), Mapping)
            and node["attributes"]["properties"].get("Actual Total Time") is not None
            for node in operators
        )
        layer_counts[layer] = {
            "timed_operators": observed,
            "operator_count": len(operators),
            "status": "unavailable" if observed == 0 else (
                "complete" if observed == len(operators) else "partial"
            ),
        }

    tasks_with_interval = sum(
        node.get("attributes", {}).get("started_at") is not None
        and node.get("attributes", {}).get("finished_at") is not None
        for node in by_kind["citus_task"]
    )
    critical_path = (
        temporal.get("critical_path")
        if isinstance(temporal, Mapping)
        and isinstance(temporal.get("critical_path"), Mapping)
        else {}
    )
    critical_status = str(critical_path.get("status") or "unavailable")
    has_timing = any(
        item["timed_operators"] > 0 for item in layer_counts.values()
    ) or tasks_with_interval > 0
    return {
        "status": "recorded" if has_timing else "unavailable",
        "operator_timing_by_layer": layer_counts,
        "task_intervals": {
            "observed": tasks_with_interval,
            "expected": task_count,
            "status": "unavailable" if tasks_with_interval == 0 else (
                "complete" if tasks_with_interval == task_count else "partial"
            ),
        },
        "critical_path": {
            "status": critical_status,
            "reason": (
                critical_path.get("reason")
                if critical_status == "unavailable"
                else None
            ),
            "critical_path_ref": "temporal_execution_view.critical_path",
        },
    }
