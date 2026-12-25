from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from citracer.core.model import GraphBuilder, canonical_json

PHYSICAL_SCHEMA_VERSION = "citracer-runtime-placement-graph-v1"


def build_physical_graph(
    logical: Mapping[str, Any], bundle: Mapping[str, Any]
) -> dict[str, Any]:
    """Build a machine graph without treating host-window metrics as query CPU."""
    graph = GraphBuilder()
    bindings: list[dict[str, Any]] = []
    node_index = {str(node["id"]): node for node in logical.get("nodes", [])}
    logical_edges = list(logical.get("edges", []))

    topology = bundle.get("topology") if isinstance(bundle.get("topology"), Mapping) else {}
    gac_meta = topology.get("gac") if isinstance(topology.get("gac"), Mapping) else {}
    gac_id = graph.add_node(
        "machine",
        f"gac:{gac_meta.get('machine_id') or gac_meta.get('host') or 'gac'}",
        {
            "role": "gac",
            "machine_id": gac_meta.get("machine_id") or "gac",
            "host": gac_meta.get("host"),
            "endpoint": gac_meta.get("endpoint"),
            "location": gac_meta.get("location"),
            "metadata_status": "declared" if gac_meta else "inferred_role",
        },
    )
    for node in logical.get("nodes", []):
        if node.get("kind") == "gac_operator":
            bindings.append(binding(node["id"], gac_id, "executes_on"))

    coordinators: dict[str, str] = {}
    workers: dict[tuple[str, str], str] = {}
    for node in logical.get("nodes", []):
        kind = node.get("kind")
        attrs = node.get("attributes", {})
        if kind in {"regional_execution", "coordinator_task_execution"}:
            region = str(attrs.get("region") or "unknown")
            declared = topology_region(topology, region)
            coordinator = declared.get("coordinator", {}) if isinstance(declared, Mapping) else {}
            if not isinstance(coordinator, Mapping):
                coordinator = {}
            machine_id = str(coordinator.get("machine_id") or f"{region}-coordinator")
            physical_id = graph.add_node(
                "machine",
                f"regional:{region}:{machine_id}",
                {
                    "role": "regional_coordinator",
                    "region": region,
                    "machine_id": machine_id,
                    "host": coordinator.get("host"),
                    "endpoint": coordinator.get("endpoint"),
                    "location": coordinator.get("location"),
                    "metadata_status": "declared" if coordinator else "inferred_role",
                },
            )
            coordinators[region] = physical_id
            bindings.append(binding(node["id"], physical_id, "executes_on"))
            graph.add_edge(gac_id, physical_id, "fdw_connection", {"region": region})
        elif kind == "worker_execution":
            region = str(attrs.get("region") or "unknown")
            endpoint = str(attrs.get("worker_endpoint") or "")
            host = str(attrs.get("worker_host") or "")
            worker_key = (region, endpoint or host)
            if worker_key not in workers:
                workers[worker_key] = graph.add_node(
                    "machine",
                    f"worker:{region}:{endpoint or host or 'unknown'}",
                    {
                        "role": "worker",
                        "region": region,
                        "machine_id": host or endpoint or "unknown",
                        "host": host or None,
                        "endpoint": endpoint or None,
                        "metadata_status": "observed",
                    },
                )
            bindings.append(binding(node["id"], workers[worker_key], "executes_on"))

    task_to_worker_execution = {
        str(edge["source"]): str(edge["target"])
        for edge in logical_edges
        if edge.get("relation") == "actual_worker_execution"
    }
    repartition_owner_worker_pairs = [
        (str(edge["source"]), str(edge["target"]))
        for edge in logical_edges
        if edge.get("relation") == "repartition_stage_worker_execution"
    ]
    group_owner_worker_pairs = [
        (str(edge["source"]), str(edge["target"]))
        for edge in logical_edges
        if edge.get("relation") == "group_scoped_worker_execution"
    ]
    binding_by_logical = {item["logical_node_id"]: item["physical_node_id"] for item in bindings}
    for task_id, worker_execution_id in sorted(task_to_worker_execution.items()):
        worker_machine = binding_by_logical.get(worker_execution_id)
        if worker_machine:
            bindings.append(binding(task_id, worker_machine, "dispatched_to"))
            task = node_index.get(task_id, {})
            region = str(task.get("attributes", {}).get("region") or "")
            coordinator = coordinators.get(region)
            if coordinator:
                graph.add_edge(
                    coordinator,
                    worker_machine,
                    "citus_dispatch",
                    {"region": region},
                )
    for stage_owner_id, worker_execution_id in sorted(
        repartition_owner_worker_pairs
    ):
        worker_machine = binding_by_logical.get(worker_execution_id)
        stage_owner = node_index.get(stage_owner_id, {})
        region = str(stage_owner.get("attributes", {}).get("region") or "")
        coordinator = coordinators.get(region)
        if worker_machine and coordinator:
            graph.add_edge(
                coordinator,
                worker_machine,
                "citus_repartition_stage",
                {"region": region},
            )
    for group_id, worker_execution_id in sorted(group_owner_worker_pairs):
        worker_machine = binding_by_logical.get(worker_execution_id)
        group = node_index.get(group_id, {})
        region = str(group.get("attributes", {}).get("region") or "")
        coordinator = coordinators.get(region)
        if worker_machine and coordinator:
            graph.add_edge(
                coordinator,
                worker_machine,
                "citus_dispatch",
                {"region": region, "attribution_status": "bounded"},
            )

    # Plan operators inherit the machine of their execution container.
    parent_by_child: dict[str, str] = {}
    for edge in logical_edges:
        if edge.get("relation") in {
            "gac_plan",
            "regional_plan",
            "citus_internal_stage_plan",
            "actual_worker_plan",
            "coordinator_task_plan",
            "plan_child",
        }:
            parent_by_child[str(edge["target"])] = str(edge["source"])
    for node in logical.get("nodes", []):
        logical_id = str(node["id"])
        if logical_id in binding_by_logical:
            continue
        ancestor = logical_id
        seen: set[str] = set()
        while ancestor in parent_by_child and ancestor not in seen:
            seen.add(ancestor)
            ancestor = parent_by_child[ancestor]
            machine = binding_by_logical.get(ancestor)
            if machine:
                bindings.append(binding(logical_id, machine, "executes_on"))
                binding_by_logical[logical_id] = machine
                break

    ambient = normalize_ambient_observations(bundle.get("physical_observations"), graph)
    physical = graph.build(
        schema_version=PHYSICAL_SCHEMA_VERSION,
        bindings=sorted(bindings, key=canonical_json),
        ambient_observations=ambient,
        interpretation={
            "plan_metrics": "query_attributed",
            "ambient_observations": "context_only_unless_explicitly_query_attributed",
        },
    )
    return physical


def binding(logical_node_id: str, physical_node_id: str, relation: str) -> dict[str, str]:
    return {
        "logical_node_id": str(logical_node_id),
        "physical_node_id": str(physical_node_id),
        "relation": relation,
    }


def topology_region(topology: Mapping[str, Any], region: str) -> Mapping[str, Any]:
    regions = topology.get("regions")
    if not isinstance(regions, Mapping):
        return {}
    candidate = regions.get(region)
    return candidate if isinstance(candidate, Mapping) else {}


def normalize_ambient_observations(value: Any, graph: GraphBuilder) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        graph.issue("physical_observations_must_be_list")
        return []
    result: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping):
            graph.issue("physical_observation_must_be_object")
            continue
        normalized = dict(item)
        normalized.setdefault("scope", "host_window")
        normalized.setdefault("query_attributed", False)
        normalized.setdefault("interpretation", "ambient_context")
        result.append(normalized)
    return sorted(result, key=canonical_json)
