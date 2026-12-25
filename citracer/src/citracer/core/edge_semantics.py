from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from citracer.core.model import TraceContractError, json_value


def channel(
    kind: str,
    direction: str,
    *,
    measurement_ref: str | None = None,
) -> dict[str, str]:
    result = {"kind": kind, "direction": direction}
    if measurement_ref:
        result["measurement_ref"] = measurement_ref
    return result


# Relations are code-level contracts, not query-dependent values. A new SQL shape may
# create more edges, but it must not invent an untyped relation. Keeping this registry
# closed makes new Citus/PostgreSQL cases fail during development instead of producing
# a graph whose arrows silently acquire meaning in the UI.
RELATION_CONTRACTS: dict[str, dict[str, Any]] = {
    "plan_child": {
        "source_roles": ["*_operator"],
        "target_roles": ["*_operator"],
        "family": "plan_structure",
        "hierarchy": "source_parent",
        "layout_role": "primary",
        "scope_transition": "within_postgres_plan",
        "channels": [
            channel("dependency", "source_to_target"),
            channel(
                "tuple_flow",
                "target_to_source",
                measurement_ref="attributes.data_flow",
            ),
        ],
    },
    **{
        relation: {
            "source_roles": [source_role],
            "target_roles": [target_role],
            "family": "plan_ownership",
            "hierarchy": "source_parent",
            "layout_role": "primary",
            "scope_transition": "statement_to_postgres_plan",
            "channels": [channel("ownership", "source_to_target")],
        }
        for relation, source_role, target_role in (
            ("gac_plan", "trace", "gac_operator"),
            ("regional_plan", "regional_execution", "regional_operator"),
            (
                "citus_internal_stage_plan",
                "regional_execution",
                "regional_operator",
            ),
            ("actual_worker_plan", "worker_execution", "worker_operator"),
            ("coordinator_task_plan", "coordinator_task_execution", "regional_operator"),
        )
    },
    "fdw_dispatch": {
        "source_roles": ["gac_operator"],
        "target_roles": ["fdw_dispatch"],
        "family": "remote_boundary",
        "hierarchy": "source_parent",
        "layout_role": "primary",
        "scope_transition": "postgres_plan_to_fdw_call",
        "channels": [channel("remote_request", "source_to_target")],
    },
    "dispatches_to": {
        "source_roles": ["fdw_dispatch"],
        "target_roles": ["regional_execution"],
        "family": "remote_boundary",
        "hierarchy": "source_parent",
        "layout_role": "primary",
        "scope_transition": "gac_to_regional_coordinator",
        "channels": [
            channel("remote_request", "source_to_target"),
            channel(
                "tuple_flow",
                "target_to_source",
                measurement_ref="attributes.data_flow",
            ),
        ],
    },
    "citus_task": {
        "source_roles": ["regional_operator"],
        "target_roles": ["citus_task"],
        "family": "distributed_execution",
        "hierarchy": "source_parent",
        "layout_role": "primary",
        "scope_transition": "regional_plan_to_citus_task",
        "channels": [
            channel("task_dispatch", "source_to_target"),
            channel(
                "tuple_flow",
                "target_to_source",
                measurement_ref="attributes.data_flow",
            ),
        ],
    },
    "actual_worker_execution": {
        "source_roles": ["citus_task"],
        "target_roles": ["worker_execution"],
        "family": "execution_binding",
        "hierarchy": "source_parent",
        "layout_role": "primary",
        "scope_transition": "citus_task_to_worker_backend",
        "channels": [
            channel("execution", "source_to_target"),
            channel(
                "tuple_flow",
                "target_to_source",
                measurement_ref="attributes.data_flow",
            ),
        ],
    },
    "equivalent_execution_group_member": {
        "source_roles": ["regional_execution"],
        "target_roles": ["regional_execution_group"],
        "family": "execution_binding",
        "hierarchy": "source_parent",
        "layout_role": "primary",
        "scope_transition": "regional_statement_to_equivalence_group",
        "channels": [channel("membership", "source_to_target")],
    },
    "group_scoped_worker_execution": {
        "source_roles": ["regional_execution_group"],
        "target_roles": ["worker_execution"],
        "family": "execution_binding",
        "hierarchy": "source_parent",
        "layout_role": "primary",
        "scope_transition": "equivalent_statement_group_to_worker_backend",
        "channels": [channel("bounded_task_binding", "source_to_target")],
    },
    "repartition_stage_worker_execution": {
        "source_roles": ["regional_operator", "regional_execution"],
        "target_roles": ["worker_execution"],
        "family": "distributed_execution",
        "hierarchy": "source_parent",
        "layout_role": "primary",
        "scope_transition": "citus_stage_to_worker_backend",
        "channels": [
            channel("execution", "source_to_target"),
            channel("artifact_flow", "target_to_source"),
        ],
    },
    "nested_worker_execution": {
        "source_roles": ["regional_execution"],
        "target_roles": ["worker_execution"],
        "family": "execution_binding",
        "hierarchy": "source_parent",
        "layout_role": "primary",
        "scope_transition": "statement_to_nested_worker_backend",
        "channels": [channel("execution", "source_to_target")],
    },
    "coordinator_task_execution": {
        "source_roles": ["regional_execution"],
        "target_roles": ["coordinator_task_execution"],
        "family": "execution_binding",
        "hierarchy": "source_parent",
        "layout_role": "primary",
        "scope_transition": "regional_statement_to_local_task_backend",
        "channels": [channel("execution", "source_to_target")],
    },
    "unclassified_coordinator_task_evidence": {
        "source_roles": ["trace"],
        "target_roles": ["coordinator_task_execution"],
        "family": "evidence_association",
        "hierarchy": "none",
        "layout_role": "secondary",
        "scope_transition": "evidence_only",
        "channels": [channel("evidence", "source_to_target")],
    },
    "coordinator_local_execution": {
        "source_roles": ["regional_execution"],
        "target_roles": ["citus_task"],
        "family": "execution_binding",
        "hierarchy": "none",
        "layout_role": "secondary",
        "scope_transition": "regional_statement_to_local_task",
        "channels": [channel("execution", "source_to_target")],
    },
    **{
        relation: {
            "source_roles": source_roles,
            "target_roles": target_roles,
            "family": "evidence_association",
            "hierarchy": "none",
            "layout_role": "secondary",
            "scope_transition": "evidence_only",
            "channels": [channel("evidence", "source_to_target")],
        }
        for relation, source_roles, target_roles in (
            ("network_observation", ["trace"], ["fdw_network_observation"]),
            ("unclassified_worker_evidence", ["trace"], ["worker_execution"]),
            (
                "auxiliary_worker_evidence",
                ["trace", "regional_execution"],
                ["worker_execution"],
            ),
            ("ambiguous_dispatch", ["trace"], ["fdw_dispatch"]),
            (
                "ambiguous_worker_evidence",
                ["trace", "regional_execution"],
                ["worker_execution"],
            ),
            (
                "unmatched_worker_evidence",
                ["trace", "regional_execution"],
                ["worker_execution"],
            ),
        )
    },
    "fdw_connection": {
        "source_roles": ["machine"],
        "target_roles": ["machine"],
        "family": "physical_topology",
        "hierarchy": "source_parent",
        "layout_role": "primary",
        "scope_transition": "gac_machine_to_regional_machine",
        "channels": [channel("connectivity", "bidirectional")],
    },
    "citus_dispatch": {
        "source_roles": ["machine"],
        "target_roles": ["machine"],
        "family": "physical_topology",
        "hierarchy": "source_parent",
        "layout_role": "primary",
        "scope_transition": "coordinator_machine_to_worker_machine",
        "channels": [
            channel("task_dispatch", "source_to_target"),
            channel("tuple_flow", "target_to_source"),
        ],
    },
    "citus_repartition_stage": {
        "source_roles": ["machine"],
        "target_roles": ["machine"],
        "family": "physical_topology",
        "hierarchy": "source_parent",
        "layout_role": "primary",
        "scope_transition": "coordinator_machine_to_repartition_worker",
        "channels": [channel("execution", "source_to_target")],
    },
    "contains_fragment": {
        "source_roles": ["intermediate_result"],
        "target_roles": ["produced_fragment"],
        "family": "artifact_lineage",
        "hierarchy": "source_parent",
        "layout_role": "primary",
        "scope_transition": "result_set_to_source_fragment",
        "channels": [channel("containment", "source_to_target")],
    },
    **{
        relation: {
            "source_roles": [source_role],
            "target_roles": [target_role],
            "family": "artifact_lineage",
            "hierarchy": "source_parent",
            "layout_role": "primary",
            "scope_transition": transition,
            "channels": [channel("artifact_flow", "source_to_target")],
        }
        for relation, transition, source_role, target_role in (
            (
                "transferred_by",
                "source_fragment_to_copy_attempt",
                "produced_fragment",
                "transfer_attempt",
            ),
            (
                "member_of_transfer_batch",
                "copy_attempt_to_transfer_batch",
                "transfer_attempt",
                "transfer_batch",
            ),
            (
                "materializes",
                "copy_attempt_to_target_replica",
                "transfer_attempt",
                "materialized_replica",
            ),
            (
                "delivers_replica",
                "transfer_batch_to_target_replica",
                "transfer_batch",
                "materialized_replica",
            ),
            (
                "loaded_into_tuplestore",
                "target_replica_to_consumer_tuplestore",
                "materialized_replica",
                "consumer_tuplestore",
            ),
            (
                "referenced_by",
                "result_set_to_unresolved_consumer_tuplestore",
                "intermediate_result",
                "consumer_tuplestore",
            ),
        )
    },
    "broadcast_consumer_candidate": {
        "source_roles": ["broadcast_result"],
        "target_roles": ["broadcast_reader"],
        "family": "evidence_association",
        "hierarchy": "none",
        "layout_role": "secondary",
        "scope_transition": "evidence_only",
        "channels": [channel("evidence", "source_to_target")],
    },
    "emits_function_scan_tuples": {
        "source_roles": ["consumer_tuplestore"],
        "target_roles": ["consumer_read"],
        "family": "artifact_lineage",
        "hierarchy": "source_parent",
        "layout_role": "primary",
        "scope_transition": "consumer_tuplestore_to_function_scan_read",
        "channels": [channel("tuple_flow", "source_to_target")],
    },
}


_SEMANTICS_CACHE: dict[tuple[str, str, str], dict[str, Any]] = {}


def cached_edge_semantics(
    relation: str,
    source_kind: str,
    target_kind: str,
) -> dict[str, Any]:
    cache_key = (relation, source_kind, target_kind)
    cached = _SEMANTICS_CACHE.get(cache_key)
    if cached is not None:
        return cached
    contract = RELATION_CONTRACTS.get(relation)
    if contract is None:
        raise TraceContractError(
            f"edge relation {relation!r} has no registered semantic contract"
        )
    validate_endpoint_role(relation, "source", source_kind, contract["source_roles"])
    validate_endpoint_role(relation, "target", target_kind, contract["target_roles"])
    public_contract = {
        key: value
        for key, value in contract.items()
        if key not in {"source_roles", "target_roles"}
    }
    built = json_value(
        {
            **public_contract,
            "source_role": source_kind,
            "target_role": target_kind,
        }
    )
    _SEMANTICS_CACHE[cache_key] = built
    return built


def build_edge_semantics(
    relation: str,
    source_kind: str,
    target_kind: str,
) -> dict[str, Any]:
    template = cached_edge_semantics(relation, source_kind, target_kind)
    return {
        **template,
        "channels": [dict(item) for item in template["channels"]],
    }


def validate_endpoint_role(
    relation: str,
    endpoint: str,
    role: str,
    allowed: list[str],
) -> None:
    if any(role == item or (item.startswith("*") and role.endswith(item[1:])) for item in allowed):
        return
    raise TraceContractError(
        f"edge relation {relation!r} does not allow {endpoint} role {role!r}; "
        f"expected one of {', '.join(allowed)}"
    )


_REQUIRED_SEMANTICS_KEYS = frozenset(
    {
        "family",
        "hierarchy",
        "layout_role",
        "scope_transition",
        "source_role",
        "target_role",
        "channels",
    }
)
_VALID_DIRECTIONS = frozenset(
    {"source_to_target", "target_to_source", "bidirectional"}
)


def validate_edge_semantics(value: Mapping[str, Any]) -> None:
    if not _REQUIRED_SEMANTICS_KEYS.issubset(value):
        missing = sorted(_REQUIRED_SEMANTICS_KEYS - set(value))
        raise TraceContractError(f"edge semantics missing fields: {', '.join(missing)}")
    channels = value.get("channels")
    if type(channels) is not list or not channels:
        raise TraceContractError("edge semantics must define at least one channel")
    if value.get("hierarchy") not in {"source_parent", "none"}:
        raise TraceContractError("edge semantics has an unsupported hierarchy")
    if value.get("layout_role") not in {"primary", "secondary"}:
        raise TraceContractError("edge semantics has an unsupported layout role")
    for item in channels:
        if (type(item) is not dict and not isinstance(item, Mapping)) or not item.get("kind"):
            raise TraceContractError("edge semantic channel must define kind")
        if item.get("direction") not in _VALID_DIRECTIONS:
            raise TraceContractError("edge semantic channel has an unsupported direction")


def relation_contract_inventory() -> list[dict[str, Any]]:
    return [
        {"relation": relation, **json_value(contract)}
        for relation, contract in sorted(RELATION_CONTRACTS.items())
    ]
