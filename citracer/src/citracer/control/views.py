from __future__ import annotations

from pathlib import Path
from typing import Any

from citracer.control.store import write_json_atomic

FRONTEND_VIEW_NAMES: tuple[str, ...] = (
    "trace-document",
    "diagnosis",
    "execution-account",
    "operator-graph",
    "placement-graph",
    "timeline",
    "plan-templates",
    "distributed-stages",
    "intermediate-results",
    "canonical-snapshot",
    "context-snapshot",
    "evidence-ledger",
    "diagnostic-metrics",
    "metrics",
    "summary",
)

_TRACE_KEY_VIEWS: dict[str, str] = {
    "diagnosis": "diagnosis_overview",
    "execution-account": "execution_account",
    "operator-graph": "operator_execution_graph",
    "placement-graph": "runtime_placement_graph",
    "timeline": "temporal_execution_view",
    "plan-templates": "plan_template_view",
    "distributed-stages": "distributed_stage_view",
    "intermediate-results": "intermediate_result_graph",
    "canonical-snapshot": "canonical_snapshot",
    "context-snapshot": "context_snapshot",
    "evidence-ledger": "evidence_ledger",
    "diagnostic-metrics": "diagnostic_metrics",
}


def project_frontend_view(
    name: str,
    trace: dict[str, Any],
    execution: dict[str, Any],
) -> dict[str, Any]:
    if name == "trace-document":
        result: Any = trace
    elif name in _TRACE_KEY_VIEWS:
        result = trace[_TRACE_KEY_VIEWS[name]]
    elif name == "metrics":
        result = {
            "schema_version": "citracer-metric-view-v1",
            "trace_token": trace["trace_token"],
            "execution": execution,
            "execution_state": trace["execution_state"],
            "regime_characterization": trace["regime_characterization"],
            "diagnostic_metrics": trace["diagnostic_metrics"],
            "evidence_coverage": trace["evidence_coverage"],
            "correlation": trace["capture_context"].get("correlation", {}),
            "capture_diagnostics": trace["capture_context"].get("capture_diagnostics", {}),
        }
    elif name == "summary":
        result = summary_view(trace, execution)
    else:
        raise KeyError(f"unknown frontend view: {name}")
    if not isinstance(result, dict):
        raise ValueError(f"invalid frontend view: {name}")
    return result


def write_frontend_views(
    run_dir: Path,
    trace: dict[str, Any],
    execution: dict[str, Any],
) -> dict[str, str]:
    views = run_dir / "views"
    views.mkdir(parents=True, exist_ok=True)
    summary_path = views / "summary.json"
    write_json_atomic(summary_path, project_frontend_view("summary", trace, execution))
    return {"summary": summary_path.relative_to(run_dir).as_posix()}


def summary_view(trace: dict[str, Any], execution: dict[str, Any]) -> dict[str, Any]:
    operator = trace["operator_execution_graph"]
    placement = trace["runtime_placement_graph"]
    timeline = trace["temporal_execution_view"]
    domains = trace["regime_characterization"].get("domains", [])
    diagnostics = trace.get("diagnostic_metrics", {})
    return {
        "schema_version": "citracer-run-summary-v1",
        "trace_token": trace["trace_token"],
        "document_id": trace["document_id"],
        "execution": execution,
        "validation": trace["validation"],
        "correlation": trace["capture_context"].get("correlation", {}),
        "capture_diagnostics": trace["capture_context"].get("capture_diagnostics", {}),
        "graph_counts": {
            "operator_nodes": len(operator.get("nodes", [])),
            "operator_edges": len(operator.get("edges", [])),
            "placement_nodes": len(placement.get("nodes", [])),
            "placement_edges": len(placement.get("edges", [])),
        },
        "timeline": {
            "interval_count": len(timeline.get("wall_clock_intervals", [])),
            "operator_timing_count": len(timeline.get("operator_timings", [])),
            "coverage": timeline.get("coverage", {}),
            "parallelism_layers": timeline.get("parallelism_layers", {}),
            "async_execution": timeline.get("async_execution", {}),
            "critical_path": timeline.get("critical_path", {}),
        },
        "diagnosis": {
            "finding_count": len(trace.get("diagnosis_overview", {}).get("findings", [])),
            "summary": trace.get("diagnosis_overview", {}).get("summary", {}),
        },
        "execution_account": {
            "account_id": trace.get("execution_account", {}).get("account_id"),
            "semantic_scope": trace.get("execution_account", {})
            .get("morphology", {})
            .get("semantic_scope"),
            "mechanisms": trace.get("execution_account", {})
            .get("morphology", {})
            .get("mechanisms", []),
        },
        "diagnostic_metrics": {
            "cardinality_operator_count": diagnostics.get("cardinality_estimation", {}).get(
                "operator_count", 0
            ),
            "row_flow_boundary_count": diagnostics.get("row_flow", {}).get("boundary_count", 0),
            "task_group_count": len(diagnostics.get("task_distribution", {}).get("groups", [])),
            "critical_path_status": diagnostics.get("critical_path", {}).get(
                "status", "unavailable"
            ),
        },
        "plan_templates": {
            "template_count": trace.get("plan_template_view", {}).get("template_count", 0),
            "instance_count": trace.get("plan_template_view", {}).get("instance_count", 0),
        },
        "distributed_stages": {
            "stage_count": trace.get("distributed_stage_view", {}).get("stage_count", 0),
            "view_id": trace.get("distributed_stage_view", {}).get("view_id"),
        },
        "domains": [
            {
                "domain_id": item.get("domain_id"),
                "evidence_status": item.get("evidence_status"),
                "patterns": item.get("patterns", []),
            }
            for item in domains
        ],
    }
