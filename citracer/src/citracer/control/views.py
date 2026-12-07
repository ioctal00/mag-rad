from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path
from typing import Any

from citracer.control.store import write_json_atomic


def write_frontend_views(
    run_dir: Path,
    trace: dict[str, Any],
    execution: dict[str, Any],
) -> dict[str, str]:
    views = run_dir / "views"
    views.mkdir(parents=True, exist_ok=True)
    documents = {
        "trace-document": trace,
        "diagnosis": trace["diagnosis_overview"],
        "execution-account": trace["execution_account"],
        "operator-graph": trace["operator_execution_graph"],
        "placement-graph": trace["runtime_placement_graph"],
        "timeline": trace["temporal_execution_view"],
        "plan-templates": trace["plan_template_view"],
        "distributed-stages": trace["distributed_stage_view"],
        "intermediate-results": trace["intermediate_result_graph"],
        "canonical-snapshot": trace["canonical_snapshot"],
        "context-snapshot": trace["context_snapshot"],
        "evidence-ledger": trace["evidence_ledger"],
        "diagnostic-metrics": trace["diagnostic_metrics"],
        "metrics": {
            "schema_version": "citracer-metric-view-v1",
            "trace_token": trace["trace_token"],
            "execution": execution,
            "execution_state": trace["execution_state"],
            "regime_characterization": trace["regime_characterization"],
            "diagnostic_metrics": trace["diagnostic_metrics"],
            "evidence_coverage": trace["evidence_coverage"],
            "correlation": trace["capture_context"].get("correlation", {}),
            "capture_diagnostics": trace["capture_context"].get("capture_diagnostics", {}),
        },
        "summary": summary_view(trace, execution),
    }
    paths: dict[str, str] = {}
    existing_trace_path = run_dir / "trace" / "trace-document.json"
    for name, document in documents.items():
        path = views / f"{name}.json"
        if name == "trace-document" and existing_trace_path.is_file():
            temporary = path.with_name(
                f".{path.name}.tmp-{os.getpid()}-{threading.get_ident()}"
            )
            shutil.copyfile(existing_trace_path, temporary)
            os.replace(temporary, path)
        else:
            write_json_atomic(path, document)
        paths[name] = path.relative_to(run_dir).as_posix()
    return paths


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
