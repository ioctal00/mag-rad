from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from citracer.core.edge_semantics import (
    build_edge_semantics,
    relation_contract_inventory,
    validate_edge_semantics,
)
from citracer.core.model import (
    TraceContractError,
    canonical_json,
    digest,
    finalize_canonical_id,
    json_value,
)

CANONICAL_TRACE_SCHEMA_VERSION = "citracer-canonical-trace-v1"

PLAN_OWNER_RELATIONS = {
    "gac_plan",
    "regional_plan",
    "citus_internal_stage_plan",
    "actual_worker_plan",
    "coordinator_task_plan",
}


def build_canonical_trace(
    document: Mapping[str, Any],
    *,
    execution_context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Index the trace projections in one identity and evidence namespace.

    The result intentionally references the existing projections instead of
    copying them into a single oversized graph. Shared entity IDs and relation
    evidence are the contract between those projections.
    """
    operator_graph = mapping(document.get("operator_execution_graph"))
    placement_graph = mapping(document.get("runtime_placement_graph"))
    lineage_graph = mapping(document.get("intermediate_result_graph"))
    for graph_ref, graph in (
        ("operator_execution_graph", operator_graph),
        ("runtime_placement_graph", placement_graph),
        ("intermediate_result_graph", lineage_graph),
    ):
        validate_graph_relation_contracts(graph_ref, graph)
    plan_index = build_plan_scope_index(operator_graph)
    components = {
        "plan_graphs": component_ref(
            "operator_execution_graph",
            schema_version=operator_graph.get("schema_version"),
            entity_count=len(plan_index["operator_identities"]),
        ),
        "distributed_stage_graph": component_ref(
            "distributed_stage_view",
            schema_version=mapping(document.get("distributed_stage_view")).get(
                "schema_version"
            ),
        ),
        "artifact_lineage_graph": component_ref(
            "intermediate_result_graph",
            schema_version=lineage_graph.get("schema_version"),
            entity_count=len(lineage_graph.get("nodes", [])),
        ),
        "placement_graph": component_ref(
            "runtime_placement_graph",
            schema_version=placement_graph.get("schema_version"),
            entity_count=len(placement_graph.get("nodes", [])),
        ),
        "event_timeline": component_ref(
            "temporal_execution_view",
            schema_version=mapping(document.get("temporal_execution_view")).get(
                "schema_version"
            ),
        ),
        "evidence_store": component_ref(
            "evidence_ledger",
            schema_version=mapping(document.get("evidence_ledger")).get(
                "schema_version"
            ),
        ),
        "capability_manifest": component_ref("canonical_trace.capability_manifest"),
    }
    relation_evidence = collect_relation_evidence(
        {
            "operator_execution_graph": operator_graph,
            "runtime_placement_graph": placement_graph,
            "intermediate_result_graph": lineage_graph,
        }
    )
    capability_manifest = build_capability_manifest(execution_context or {})
    result = {
        "schema_version": CANONICAL_TRACE_SCHEMA_VERSION,
        "trace_token": document.get("trace_token"),
        "identity_contract": {
            "entity_id_scope": "trace_document",
            "shared_identity_rule": (
                "the same entity keeps the same ID in every projection; projections "
                "may omit entities but must not rename them"
            ),
            "plan_operator_identity_ref": "plan_scope_index.operator_identities",
        },
        "components": components,
        "plan_scope_index": plan_index,
        "relation_contract": {
            "direction_axes": ["hierarchy", "dependency_or_control", "data_or_artifact"],
            "relations": relation_contract_inventory(),
        },
        "relation_evidence": relation_evidence,
        "capability_manifest": capability_manifest,
        "issues": plan_index["issues"],
        "summary": {
            "plan_count": len(plan_index["plans"]),
            "plan_operator_count": len(plan_index["operator_identities"]),
            "relation_evidence_count": len(relation_evidence),
            "issue_count": len(plan_index["issues"]),
        },
        "interpretation": {
            "authority": (
                "canonical_trace defines shared identities and evidence semantics; "
                "the referenced projections remain authoritative for their own data"
            ),
            "plan_boundary": (
                "plan_child is valid only inside one PostgreSQL plan, statement, and backend"
            ),
            "citus_patch_required": False,
        },
    }
    finalize_canonical_id(result, "canonical_trace_id", "canonical-trace")
    return result


def build_plan_scope_index(operator_graph: Mapping[str, Any]) -> dict[str, Any]:
    nodes = {
        str(node.get("id")): node
        for node in operator_graph.get("nodes", [])
        if isinstance(node, Mapping) and node.get("id")
    }
    plan_children: dict[str, list[str]] = defaultdict(list)
    plan_edges: list[Mapping[str, Any]] = []
    owner_edges: list[Mapping[str, Any]] = []
    for edge in operator_graph.get("edges", []):
        if not isinstance(edge, Mapping):
            continue
        relation = str(edge.get("relation") or "")
        if relation == "plan_child":
            plan_edges.append(edge)
            plan_children[str(edge.get("source"))].append(str(edge.get("target")))
        elif relation in PLAN_OWNER_RELATIONS:
            owner_edges.append(edge)

    operator_identities: dict[str, dict[str, Any]] = {}
    plans: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    plan_roots = {str(edge.get("target") or "") for edge in owner_edges}
    for edge in sorted(owner_edges, key=lambda item: str(item.get("id") or "")):
        owner_id = str(edge.get("source") or "")
        root_id = str(edge.get("target") or "")
        relation = str(edge.get("relation") or "")
        owner = nodes.get(owner_id, {})
        owner_attributes = mapping(owner.get("attributes"))
        plan_id = f"postgres-plan:{digest([relation, owner_id, root_id])}"
        statement_id = owner_id
        backend_id = backend_identity(owner, owner_attributes, operator_graph)
        members = plan_descendants(root_id, plan_children, plan_roots)
        for operator_id in members:
            identity = {
                "operator_id": operator_id,
                "plan_id": plan_id,
                "statement_id": statement_id,
                "backend_id": backend_id,
                "root_operator_id": root_id,
            }
            previous = operator_identities.get(operator_id)
            if previous is not None and previous != identity:
                issues.append(
                    {
                        "code": "operator_assigned_to_multiple_plan_scopes",
                        "operator_node_id": operator_id,
                        "plan_ids": sorted({str(previous["plan_id"]), plan_id}),
                    }
                )
                continue
            operator_identities[operator_id] = identity
        plans.append(
            {
                "plan_id": plan_id,
                "owner_relation": relation,
                "owner_node_id": owner_id,
                "statement_id": statement_id,
                "backend_id": backend_id,
                "root_operator_id": root_id,
                "operator_count": len(members),
            }
        )

    for edge in plan_edges:
        source = str(edge.get("source") or "")
        target = str(edge.get("target") or "")
        source_identity = operator_identities.get(source)
        target_identity = operator_identities.get(target)
        if source_identity is None or target_identity is None:
            issues.append(
                {
                    "code": "unscoped_plan_child",
                    "edge_id": edge.get("id"),
                    "source": source,
                    "target": target,
                }
            )
            continue
        fields = ("plan_id", "statement_id", "backend_id")
        mismatches = [
            field
            for field in fields
            if source_identity[field] != target_identity[field]
        ]
        if mismatches:
            issues.append(
                {
                    "code": "plan_child_crosses_execution_scope",
                    "edge_id": edge.get("id"),
                    "source": source,
                    "target": target,
                    "mismatched_fields": mismatches,
                }
            )

    return {
        "invariant": (
            "plan_child(a,b) implies equal plan_id, statement_id, and backend_id"
        ),
        "plans": sorted(plans, key=lambda item: item["plan_id"]),
        "operator_identities": sorted(
            operator_identities.values(), key=lambda item: item["operator_id"]
        ),
        "issues": sorted(issues, key=lambda item: str(item)),
    }


def plan_descendants(
    root_id: str,
    children: Mapping[str, list[str]],
    plan_roots: set[str] | None = None,
) -> list[str]:
    result: list[str] = []
    stack = [root_id]
    seen: set[str] = set()
    while stack:
        node_id = stack.pop()
        if not node_id or node_id in seen:
            continue
        seen.add(node_id)
        result.append(node_id)
        stack.extend(
            child
            for child in reversed(children.get(node_id, []))
            if child == root_id or child not in (plan_roots or set())
        )
    return sorted(result)


def backend_identity(
    owner: Mapping[str, Any],
    attributes: Mapping[str, Any],
    operator_graph: Mapping[str, Any],
) -> str:
    kind = str(owner.get("kind") or "")
    if kind == "worker_execution":
        basis = [
            "worker",
            attributes.get("region"),
            attributes.get("worker_host") or attributes.get("worker_endpoint"),
            attributes.get("worker_pid"),
        ]
    elif kind == "coordinator_task_execution":
        basis = ["regional_task", attributes.get("region"),
                 attributes.get("coordinator_host") or attributes.get("coordinator_endpoint"),
                 attributes.get("coordinator_pid"), attributes.get("backend_lineage_id")]
    elif kind == "regional_execution":
        basis = [
            "regional",
            attributes.get("region"),
            attributes.get("coordinator_pid") or attributes.get("global_pid"),
        ]
    else:
        basis = ["gac", operator_graph.get("trace_token")]
    return f"postgres-backend:{digest(basis)}"


def collect_relation_evidence(
    graphs: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for graph_ref, graph in graphs.items():
        prefix = f"{graph_ref}.edges."
        for edge in graph.get("edges", []):
            if type(edge) is not dict and not isinstance(edge, Mapping):
                continue
            attributes = mapping(edge.get("attributes"))
            relation = str(edge.get("relation") or "")
            evidence_kind = str(attributes.get("evidence_kind") or "") or relation_kind(
                relation
            )
            availability = str(attributes.get("availability") or "") or (
                "ambiguous" if "ambiguous" in relation else "observed"
            )
            edge_id = edge.get("id")
            result.append(
                {
                    "relation_ref": f"{prefix}{edge_id}",
                    "edge_id": edge_id,
                    "relation": relation,
                    "source": edge.get("source"),
                    "target": edge.get("target"),
                    "semantics": mapping(edge.get("semantics")),
                    "evidence_kind": evidence_kind,
                    "availability": availability,
                    "evidence_refs": list(attributes.get("evidence_refs") or []),
                }
            )
    return sorted(result, key=lambda item: str(item["relation_ref"]))


def validate_graph_relation_contracts(
    graph_ref: str,
    graph: Mapping[str, Any],
) -> None:
    from citracer.core.edge_semantics import cached_edge_semantics

    nodes = {
        str(node.get("id")): node
        for node in graph.get("nodes", [])
        if (type(node) is dict or isinstance(node, Mapping)) and node.get("id")
    }
    for edge in graph.get("edges", []):
        if type(edge) is not dict and not isinstance(edge, Mapping):
            raise TraceContractError(f"{graph_ref} contains a non-object edge")
        edge_id = str(edge.get("id") or "")
        source = nodes.get(str(edge.get("source") or ""))
        target = nodes.get(str(edge.get("target") or ""))
        if source is None or target is None:
            raise TraceContractError(f"{graph_ref} edge {edge_id!r} has a missing endpoint")
        semantics = edge.get("semantics")
        if type(semantics) is not dict and not isinstance(semantics, Mapping):
            raise TraceContractError(
                f"{graph_ref} edge {edge_id!r} has no semantic contract"
            )
        validate_edge_semantics(semantics)
        expected = cached_edge_semantics(
            str(edge.get("relation") or ""),
            str(source.get("kind") or ""),
            str(target.get("kind") or ""),
        )
        if semantics != expected and canonical_json(semantics) != canonical_json(expected):
            raise TraceContractError(
                f"{graph_ref} edge {edge_id!r} does not match relation registry"
            )


def relation_kind(relation: str) -> str:
    if relation == "plan_child" or relation in PLAN_OWNER_RELATIONS:
        return "direct"
    if relation in {
        "contains_fragment",
        "transferred_by",
        "member_of_transfer_batch",
        "loaded_into_tuplestore",
        "referenced_by",
    }:
        return "sql_signature_inferred"
    if relation in {
        "materializes",
        "delivers_replica",
        "emits_function_scan_tuples",
    }:
        return "engine_contract"
    if "ambiguous" in relation:
        return "temporally_inferred"
    return "direct"


def build_capability_manifest(context: Mapping[str, Any]) -> dict[str, Any]:
    major = citus_major_version(context)
    known_v14 = major == 14
    capabilities = {
        "local_postgres_plan_hierarchy": capability("supported", "direct"),
        "citus_stage_summary": capability("supported", "sql_signature_inferred"),
        "intermediate_result_bindings": capability(
            "supported", "sql_signature_inferred"
        ),
        "task_attempt_history": capability(
            "unsupported", "unavailable", "citus_task_attempt_transitions_not_exposed"
        ),
        "producer_fragment_complete_inventory": capability(
            "partial",
            "sql_signature_inferred",
            "unfetched_or_empty_producer_fragments_may_be_absent",
        ),
        "per_item_fetch_completion": capability(
            "unsupported", "unavailable", "fetch_batch_has_no_item_completion_event"
        ),
        "parallel_worker_hook_events": capability(
            "unsupported", "unavailable", "postgres_hook_skips_parallel_workers"
        ),
    }
    if known_v14:
        capabilities["citus_adaptive_result_delivery"] = capability(
            "supported", "engine_contract", "citus_14_eager_tuplestore_materialization"
        )
        capabilities["sorted_merge_repartition"] = capability(
            "unsupported", "engine_contract", "not_present_in_supported_citus_14_path"
        )
    else:
        capabilities["citus_adaptive_result_delivery"] = capability(
            "unknown", "unavailable", "citus_major_version_not_declared_as_14"
        )
        capabilities["sorted_merge_repartition"] = capability(
            "unknown", "unavailable", "citus_major_version_not_declared_as_14"
        )
    return {
        "supported_citus_major": 14,
        "observed_citus_major": major,
        "citus_patch_enabled": False,
        "capabilities": capabilities,
    }


_CITUS_MAJOR_RE = re.compile(r"\b(\d{1,2})(?:\.\d+)?\b")
_SCALAR_TYPES = {str, int, float, bool, type(None)}


def citus_major_version(context: Mapping[str, Any]) -> int | None:
    scalars = _SCALAR_TYPES
    search = _CITUS_MAJOR_RE.search

    def visit(value: Any, has_citus: bool = False) -> int | None:
        value_type = type(value)
        if value_type is dict:
            for nested_key, nested_value in value.items():
                key_str = nested_key if type(nested_key) is str else str(nested_key)
                key_citus = "citus" in (key_str if key_str.islower() else key_str.lower())
                nested_type = type(nested_value)
                if nested_type in scalars:
                    if key_citus:
                        match = search(nested_value if nested_type is str else str(nested_value))
                        if match:
                            return int(match.group(1))
                else:
                    found = visit(nested_value, key_citus)
                    if found is not None:
                        return found
        elif value_type is list:
            for nested in value:
                nested_type = type(nested)
                if nested_type in scalars:
                    if has_citus:
                        match = search(nested if nested_type is str else str(nested))
                        if match:
                            return int(match.group(1))
                else:
                    found = visit(nested, has_citus)
                    if found is not None:
                        return found
        elif value_type in scalars:
            if has_citus:
                match = search(value if value_type is str else str(value))
                if match:
                    return int(match.group(1))
        elif isinstance(value, Mapping):
            for nested_key, nested_value in value.items():
                key_str = str(nested_key)
                key_citus = "citus" in key_str.lower()
                found = visit(nested_value, key_citus)
                if found is not None:
                    return found
        elif has_citus:
            match = search(str(value))
            if match:
                return int(match.group(1))
        return None

    return visit(context)


def capability(
    availability: str, evidence_kind: str, reason_code: str | None = None
) -> dict[str, Any]:
    return {
        "availability": availability,
        "evidence_kind": evidence_kind,
        "reason_code": reason_code,
    }


def component_ref(
    ref: str,
    *,
    schema_version: Any = None,
    entity_count: int | None = None,
) -> dict[str, Any]:
    result = {"ref": ref}
    if schema_version is not None:
        result["schema_version"] = schema_version
    if entity_count is not None:
        result["entity_count"] = entity_count
    return result


def mapping(value: Any) -> Mapping[str, Any]:
    if type(value) is dict:
        return value
    return value if isinstance(value, Mapping) else {}
