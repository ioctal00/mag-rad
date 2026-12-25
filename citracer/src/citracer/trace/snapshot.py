from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from citracer.trace.context import context_reference
from citracer.core.model import digest, json_value

CANONICAL_SNAPSHOT_SCHEMA_VERSION = "citracer-canonical-snapshot-v1"


def build_canonical_snapshot(document: Mapping[str, Any]) -> dict[str, Any]:
    """Build the compact X=(I,G,E,T,M,C,R,P) contract for one execution."""
    state = mapping(document.get("execution_state"))
    coverage = mapping(document.get("evidence_coverage"))
    ledger = mapping(document.get("evidence_ledger"))
    temporal = mapping(document.get("temporal_execution_view"))
    regime = mapping(document.get("regime_characterization"))
    canonical_trace = mapping(document.get("canonical_trace"))

    metric_values = []
    for domain in regime.get("domains", []):
        if not isinstance(domain, Mapping):
            continue
        for signal in domain.get("signals", []):
            if not isinstance(signal, Mapping):
                continue
            metric_values.append(
                {
                    key: json_value(signal.get(key))
                    for key in (
                        "metric_id",
                        "value",
                        "unit",
                        "entity_id",
                        "scope",
                        "time_window",
                        "evidence_kind",
                        "measurement_kind",
                        "attribution",
                        "source",
                        "uncertainty",
                        "availability",
                        "reason_code",
                        "coverage",
                        "evidence_refs",
                        "evidence_ref_count",
                        "evidence_refs_sha256",
                        "evidence_refs_truncated",
                    )
                }
            )

    identity = {
        "trace_token": document.get("trace_token"),
        "query": json_value(state.get("query_identity") or {}),
        "correlation": json_value(coverage.get("identity") or {}),
        "evidence_ledger_ref": "evidence_ledger",
    }
    graph = {
        "canonical_trace_ref": "canonical_trace",
        "plan_graphs_ref": "canonical_trace.components.plan_graphs",
        "distributed_stage_graph_ref": (
            "canonical_trace.components.distributed_stage_graph"
        ),
        "artifact_lineage_graph_ref": (
            "canonical_trace.components.artifact_lineage_graph"
        ),
        "placement_graph_ref": "canonical_trace.components.placement_graph",
        "plan_template_view_ref": "plan_template_view",
        "distributed_stage_view_ref": "distributed_stage_view",
        "intermediate_result_graph_ref": "intermediate_result_graph",
        "summary": json_value(canonical_trace.get("summary") or {}),
    }
    evidence = {
        "ledger_ref": "evidence_ledger",
        "artifact_inventory_ref": "artifact_inventory",
        "summary": json_value(ledger.get("summary") or {}),
    }
    time = {
        "temporal_execution_view_ref": "temporal_execution_view",
        "timeline_id": temporal.get("timeline_id"),
        "coverage": json_value(temporal.get("coverage") or {}),
        "critical_path": json_value(temporal.get("critical_path") or {}),
    }
    metrics = {
        "metric_catalog_version": regime.get("metric_catalog_version"),
        "values": sorted(metric_values, key=lambda item: str(item.get("metric_id"))),
        "regime_characterization_ref": "regime_characterization",
        "diagnostic_metrics_ref": "diagnostic_metrics",
    }
    context = context_reference(mapping(document.get("context_snapshot")))
    results = {
        "outcomes": json_value(state.get("outcomes") or {}),
        "result_evidence": json_value(state.get("result_evidence") or {}),
    }
    quality = {
        "status": snapshot_quality(coverage),
        "evidence_coverage_ref": "evidence_coverage",
        "missing_is_zero": False,
    }
    snapshot = {
        "schema_version": CANONICAL_SNAPSHOT_SCHEMA_VERSION,
        "component_map": {
            "I": "identity",
            "G": "graph",
            "E": "evidence",
            "T": "time",
            "M": "metrics",
            "C": "context",
            "R": "results",
            "P": "quality",
        },
        "identity": identity,
        "graph": graph,
        "evidence": evidence,
        "time": time,
        "metrics": metrics,
        "context": context,
        "results": results,
        "quality": quality,
    }
    identity_payload = json_value(snapshot)
    for item in identity_payload["metrics"]["values"]:
        item.pop("evidence_refs", None)
        item.pop("evidence_refs_truncated", None)
    snapshot["snapshot_id"] = f"snapshot:{digest(identity_payload)}"
    return snapshot


def snapshot_quality(coverage: Mapping[str, Any]) -> str:
    identity = mapping(coverage.get("identity"))
    missing = int(identity.get("missing_worker_executions") or 0)
    ambiguous = int(identity.get("ambiguous_worker_executions") or 0)
    if missing or ambiguous:
        return "partial"
    if identity.get("status") == "bounded":
        return "bounded"
    return "complete"


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
