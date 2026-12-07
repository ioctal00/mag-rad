from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from citracer.core.model import digest

EVIDENCE_LEDGER_SCHEMA_VERSION = "citracer-evidence-ledger-v1"

MATCH_RELATIONS = {
    "dispatches_to": "matched",
    "actual_worker_execution": "matched",
    "group_scoped_worker_execution": "associated",
    "repartition_stage_worker_execution": "matched",
    "nested_worker_execution": "associated",
    "coordinator_local_execution": "matched",
    "ambiguous_dispatch": "ambiguous",
    "ambiguous_worker_evidence": "ambiguous",
    "unclassified_worker_evidence": "unmatched",
    "unmatched_worker_evidence": "unmatched",
}


def build_evidence_ledger(logical: Mapping[str, Any]) -> dict[str, Any]:
    """Expose correlation decisions without repeating plan or artifact payloads."""
    nodes = {str(node.get("id")): node for node in logical.get("nodes", [])}
    entries: list[dict[str, Any]] = []
    statuses: Counter[str] = Counter()
    scopes: Counter[str] = Counter()

    for edge in logical.get("edges", []):
        relation = str(edge.get("relation") or "")
        status = MATCH_RELATIONS.get(relation)
        if status is None:
            continue
        source_id = str(edge.get("source") or "")
        target_id = str(edge.get("target") or "")
        source = nodes.get(source_id, {})
        target = nodes.get(target_id, {})
        scope = correlation_scope(source, target, relation)
        attributes = edge.get("attributes")
        if not isinstance(attributes, Mapping):
            attributes = {}
        entry = {
            "ledger_entry_id": f"ledger:{digest([relation, source_id, target_id])}",
            "scope": scope,
            "status": status,
            "relation": relation,
            "left_ref": source_id,
            "right_ref": target_id,
            "method": attributes.get("correlation_method") or relation,
            "candidate_refs": sorted(
                str(value) for value in attributes.get("candidate_refs", [])
            ),
            "reason": attributes.get("reason"),
        }
        entries.append(entry)
        statuses[status] += 1
        scopes[scope] += 1

    return {
        "schema_version": EVIDENCE_LEDGER_SCHEMA_VERSION,
        "entries": sorted(entries, key=lambda item: item["ledger_entry_id"]),
        "summary": {
            "entry_count": len(entries),
            "by_status": dict(sorted(statuses.items())),
            "by_scope": dict(sorted(scopes.items())),
        },
        "interpretation": {
            "matched": "one correlation accepted by the reconstruction contract",
            "associated": "query-scoped nested execution associated with its regional statement",
            "ambiguous": "multiple or insufficiently discriminated candidates; no task-level attribution",
            "unmatched": "captured evidence could not be assigned to an expected execution",
        },
    }


def correlation_scope(
    source: Mapping[str, Any], target: Mapping[str, Any], relation: str
) -> str:
    if relation in {"dispatches_to", "ambiguous_dispatch"}:
        return "fdw_to_regional_execution"
    kinds = {str(source.get("kind") or ""), str(target.get("kind") or "")}
    if relation == "group_scoped_worker_execution":
        return "equivalent_regional_group_to_worker_execution"
    if "citus_task" in kinds or "worker_execution" in kinds:
        return "citus_task_to_worker_execution"
    return "execution_identity"
