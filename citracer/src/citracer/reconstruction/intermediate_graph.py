from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from citracer.core.data_volume import CITUS_FETCH_BATCH_BYTE_SEMANTICS
from citracer.core.edge_semantics import cached_edge_semantics
from citracer.core.model import digest, finalize_canonical_id, json_value
from citracer.core.plan_rows import plan_row_measurement
from citracer.reconstruction.distributed_stages import partition_reader_bindings, plan_descendants
from citracer.reconstruction.broadcast import broadcast_copy_summary, broadcast_evidence

INTERMEDIATE_RESULT_GRAPH_SCHEMA_VERSION = "citracer-intermediate-result-graph-v3"


def build_intermediate_result_graph(
    operator_graph: Mapping[str, Any],
    distributed_stage_view: Mapping[str, Any],
    lifecycle: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Build computation-to-artifact lineage without changing plan ownership edges."""
    source = lifecycle_source(lifecycle, distributed_stage_view)
    graph_nodes = {
        str(node.get("id")): node
        for node in operator_graph.get("nodes", [])
        if isinstance(node, Mapping) and node.get("id")
    }
    incoming_plan = plan_parent_index(operator_graph)

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    known_ids: set[str] = set()
    node_attributes: dict[str, dict[str, Any]] = {}
    node_kinds: dict[str, str] = {}

    def add_node(node_id: str, kind: str, attributes: Mapping[str, Any]) -> None:
        if not node_id or node_id in known_ids:
            return
        known_ids.add(node_id)
        normalized = json_value(attributes)
        node_attributes[node_id] = normalized
        node_kinds[node_id] = kind
        nodes.append({"id": node_id, "kind": kind, "attributes": normalized})

    def add_edge(
        source_id: str,
        target_id: str,
        relation: str,
        attributes: Mapping[str, Any] | None = None,
    ) -> None:
        if source_id not in known_ids or target_id not in known_ids:
            return
        relation_attributes = lineage_relation_evidence(
            relation,
            node_attributes.get(source_id, {}),
            node_attributes.get(target_id, {}),
        )
        if attributes:
            for k, v in attributes.items():
                relation_attributes[k if type(k) is str else str(k)] = json_value(v)
        edge_digest = digest(
            [source_id, target_id, relation, relation_attributes]
        )
        edge_id = f"intermediate-edge:{edge_digest}"
        edges.append(
            {
                "id": edge_id,
                "source": source_id,
                "target": target_id,
                "relation": relation,
                "semantics": cached_edge_semantics(
                    relation,
                    node_kinds[source_id],
                    node_kinds[target_id],
                ),
                "attributes": relation_attributes,
            }
        )

    result_set_nodes: dict[tuple[str, str], str] = {}
    for item in source.get("result_sets", []):
        if not isinstance(item, Mapping):
            continue
        result_set_id = str(item.get("result_set_id") or "")
        node_id = f"intermediate-result:{digest([item.get('region'), result_set_id])}"
        result_set_nodes[(str(item.get("region") or ""), result_set_id)] = node_id
        add_node(node_id, "intermediate_result", item)

    for item in source.get("produced_fragments", []):
        if not isinstance(item, Mapping):
            continue
        node_id = str(item.get("produced_fragment_id") or "")
        add_node(
            node_id,
            "produced_fragment",
            {**item, "lifecycle_role": "source_artifact"},
        )
        add_edge(
            result_set_nodes.get(
                (
                    str(item.get("region") or ""),
                    str(item.get("result_set_id") or ""),
                ),
                "",
            ),
            node_id,
            "contains_fragment",
        )

    transfer_batch_nodes: dict[str, str] = {}
    attempt_batch_nodes: dict[str, str] = {}
    for item in source.get("target_replica_batches", []):
        if not isinstance(item, Mapping):
            continue
        batch_id = str(item.get("transfer_batch_id") or "")
        if not batch_id:
            continue
        transfer_batch_nodes[str(item.get("fetch_call_id") or batch_id)] = batch_id
        add_node(batch_id, "transfer_batch", item)

    for item in source.get("transfer_attempts", []):
        if not isinstance(item, Mapping):
            continue
        node_id = str(item.get("transfer_attempt_id") or "")
        add_node(
            node_id,
            "transfer_attempt",
            {**item, "lifecycle_role": "fragment_copy_attempt"},
        )
        add_edge(
            str(item.get("produced_fragment_id") or ""),
            node_id,
            "transferred_by",
        )
        add_edge(
            node_id,
            transfer_batch_nodes.get(str(item.get("fetch_call_id") or ""), ""),
            "member_of_transfer_batch",
        )
        batch_node_id = transfer_batch_nodes.get(str(item.get("fetch_call_id") or ""))
        if batch_node_id:
            attempt_batch_nodes[node_id] = batch_node_id

    replica_nodes: dict[tuple[str, str, str], str] = {}
    replica_batch_nodes: dict[str, str] = {}
    for item in source.get("materialized_replicas", []):
        if not isinstance(item, Mapping):
            continue
        node_id = str(item.get("materialized_replica_id") or "")
        result_id = str(item.get("result_id") or "")
        target_node_id = str(item.get("target_node_id") or "")
        replica_nodes[(str(item.get("region") or ""), result_id, target_node_id)] = node_id
        add_node(
            node_id,
            "materialized_replica",
            {**item, "lifecycle_role": "target_replica"},
        )
        for attempt_id in item.get("transfer_attempt_ids", []):
            attempt_id = str(attempt_id)
            add_edge(attempt_id, node_id, "materializes")
            add_edge(
                attempt_batch_nodes.get(attempt_id, ""),
                node_id,
                "delivers_replica",
            )

    if not replica_nodes:
        for item in source.get("target_replica_batches", []):
            if not isinstance(item, Mapping):
                continue
            batch_id = str(item.get("transfer_batch_id") or "")
            if not batch_id:
                continue
            node_id = f"materialized-replica-batch:{digest([item.get('region'), batch_id])}"
            replica_batch_nodes[batch_id] = node_id
            add_node(
                node_id,
                "materialized_replica",
                {
                    **item,
                    "materialized_replica_id": node_id,
                    "granularity": "aggregate_replica_batch",
                    "status": "target_local_copy_requested",
                    "identity_basis": "legacy_target_replica_batch",
                },
            )

    consumer_reads = collect_consumer_reads(
        distributed_stage_view, graph_nodes, incoming_plan
    )
    consumer_reads.extend(coordinator_consumer_reads(operator_graph, graph_nodes))
    for item in consumer_reads:
        node_id = str(item["consumer_read_id"])
        tuplestore_id = f"consumer-tuplestore:{digest([node_id])}"
        add_node(
            tuplestore_id,
            "consumer_tuplestore",
            {
                "consumer_tuplestore_id": tuplestore_id,
                "consumer_read_id": node_id,
                "region": item.get("region"),
                "consumer_worker_host": item.get("consumer_worker_host"),
                "consumer_node_role": item.get("consumer_node_role") or "worker",
                "consumer_execution_node_id": item.get("consumer_execution_node_id"),
                "result_ids": item.get("result_ids", []),
                "temp_read_blocks": item.get("temp_read_blocks"),
                "temp_written_blocks": item.get("temp_written_blocks"),
                "storage_availability": (
                    "observed"
                    if item.get("temp_read_blocks") is not None
                    or item.get("temp_written_blocks") is not None
                    else "missing"
                ),
                "measurement_kind": "derived",
                "evidence_refs": item.get("evidence_refs", []),
            },
        )
        add_node(
            node_id,
            "consumer_read",
            {**item, "lifecycle_role": "consumer_binding"},
        )
        add_edge(tuplestore_id, node_id, "emits_function_scan_tuples")
        linked = False
        for result_id in item.get("result_ids", []):
            target_node_id = str(item.get("consumer_worker_host") or "")
            replica_id = replica_nodes.get(
                (str(item.get("region") or ""), str(result_id), target_node_id)
            )
            if replica_id:
                add_edge(replica_id, tuplestore_id, "loaded_into_tuplestore")
                linked = True
        for batch_id in item.get("transfer_batch_ids", []):
            replica_id = replica_batch_nodes.get(str(batch_id))
            if replica_id:
                add_edge(replica_id, tuplestore_id, "loaded_into_tuplestore")
                linked = True
        if not linked:
            result_set_id = str(item.get("result_set_id") or "")
            add_edge(
                result_set_nodes.get(
                    (str(item.get("region") or ""), result_set_id), ""
                ),
                tuplestore_id,
                "referenced_by",
            )

    broadcast_nodes, broadcast_candidates = broadcast_evidence(operator_graph)
    for node in broadcast_nodes:
        add_node(node["id"], node["kind"], node["attributes"])
    for source_id, reader_id in broadcast_candidates:
        add_edge(source_id, reader_id, "broadcast_consumer_candidate", {
            "availability": "unresolved", "evidence_kind": "derived",
            "reason_code": "shared_regional_lineage_without_subplan_result_id",
        })
    kinds = {
        kind: sum(node["kind"] == kind for node in nodes)
        for kind in (
            "intermediate_result",
            "produced_fragment",
            "transfer_batch",
            "transfer_attempt",
            "materialized_replica",
            "consumer_tuplestore",
            "consumer_read",
            "broadcast_result",
            "broadcast_reader",
        )
    }
    target_partitions = build_target_partition_index(nodes)
    lineage_summary = summarize_lineage(
        nodes,
        edges,
        distributed_stage_view,
        target_partitions,
    )
    graph = {
        "schema_version": INTERMEDIATE_RESULT_GRAPH_SCHEMA_VERSION,
        "nodes": sorted(nodes, key=lambda item: str(item["id"])),
        "edges": sorted(edges, key=lambda item: str(item["id"])),
        "issues": lineage_issues(source),
        "summary": {
            "node_count": len(nodes),
            "edge_count": len(edges),
            **{f"{kind}_count": count for kind, count in kinds.items()},
            **lineage_summary["metrics"],
            **broadcast_copy_summary(broadcast_nodes),
        },
        "transfer_matrix": lineage_summary["transfer_matrix"],
        "target_partitions": target_partitions,
        "interpretation": {
            "plan_separation": (
                "this lineage DAG complements PostgreSQL plan trees; it does not replace "
                "plan parent-child edges"
            ),
            "data_lifecycle": (
                "source artifact -> fragment-copy attempt in a transfer batch -> "
                "target replica -> consumer tuplestore -> Function Scan tuples"
            ),
            "unknown_values": "unavailable rows or bytes are not replaced by zero",
        },
    }
    finalize_canonical_id(graph, "graph_id", "intermediate-result-graph")
    return graph


def lineage_relation_evidence(
    relation: str,
    source_attributes: Mapping[str, Any],
    target_attributes: Mapping[str, Any],
) -> dict[str, Any]:
    """Describe why a lineage edge exists without inventing numeric confidence."""
    if relation in {"materializes", "delivers_replica", "emits_function_scan_tuples"}:
        evidence_kind = "engine_contract"
    else:
        evidence_kind = "sql_signature_inferred"
    evidence_refs = sorted(
        {
            str(ref)
            for attributes in (source_attributes, target_attributes)
            for ref in attributes.get("evidence_refs", [])
            if ref
        }
    )
    result = {
        "evidence_kind": evidence_kind,
        "availability": "partial" if relation == "referenced_by" else "observed",
        "evidence_refs": evidence_refs,
    }
    if relation == "referenced_by":
        result["reason_code"] = "consumer_result_binding_not_resolved_to_replica"
    return result


def build_target_partition_index(
    nodes: list[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Index the artifact lineage by target partition for UI drill-down.

    This is a projection of existing identities. It does not create plan edges
    between producer scans and consumer Function Scan operators.
    """
    by_kind: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for node in nodes:
        by_kind[str(node.get("kind") or "")].append(node)

    result_set_names = {
        (
            str(mapping(node.get("attributes")).get("region") or ""),
            str(mapping(node.get("attributes")).get("result_set_id") or ""),
        ): mapping(node.get("attributes")).get("input_name")
        for node in by_kind["intermediate_result"]
    }
    fragments = [mapping(node.get("attributes")) for node in by_kind["produced_fragment"]]
    attempts = [mapping(node.get("attributes")) for node in by_kind["transfer_attempt"]]
    reads = [mapping(node.get("attributes")) for node in by_kind["consumer_read"]]

    groups: dict[tuple[str, str, int], dict[str, Any]] = {}
    for read in reads:
        destination = integer(read.get("destination_partition_id"))
        if destination is None:
            continue
        key = (
            str(read.get("region") or ""),
            str(read.get("consumer_worker_host") or ""),
            destination,
        )
        group = groups.setdefault(
            key,
            {
                "region": key[0],
                "target_node_id": key[1],
                "destination_partition_id": destination,
                "reads": [],
            },
        )
        group["reads"].append(read)

    result = []
    for (region, target, destination), group in sorted(groups.items()):
        grouped_inputs: dict[str, dict[str, Any]] = {}
        for read in group["reads"]:
            result_set_id = str(read.get("result_set_id") or "")
            result_ids = {str(value) for value in read.get("result_ids", []) if value}
            matching_fragments = [
                fragment
                for fragment in fragments
                if str(fragment.get("region") or "") == region
                and str(fragment.get("result_set_id") or "") == result_set_id
                and integer(fragment.get("destination_partition_id")) == destination
                and (
                    not target
                    or str(fragment.get("target_node_id") or "") == target
                )
                and (
                    not result_ids
                    or str(fragment.get("result_id") or "") in result_ids
                )
            ]
            fragment_ids = {
                str(fragment.get("produced_fragment_id") or "")
                for fragment in matching_fragments
            }
            matching_attempts = [
                attempt
                for attempt in attempts
                if str(attempt.get("produced_fragment_id") or "") in fragment_ids
                and (not target or str(attempt.get("target_node_id") or "") == target)
            ]
            input_key = result_set_id or str(read.get("channel_id") or "unknown")
            input_group = grouped_inputs.setdefault(
                input_key,
                {
                    "result_set_id": result_set_id or None,
                    "input_name": result_set_names.get((region, result_set_id)),
                    "consumer_read_ids": [],
                    "reader_operator_node_ids": [],
                    "fragments": {},
                    "transfer_attempt_ids": set(),
                    "source_partition_ids": set(),
                },
            )
            input_group["consumer_read_ids"].append(read.get("consumer_read_id"))
            input_group["reader_operator_node_ids"].append(
                read.get("reader_operator_node_id")
            )
            for fragment in matching_fragments:
                fragment_id = str(fragment.get("produced_fragment_id") or "")
                input_group["fragments"][fragment_id] = compact_mapping(
                    {
                        "fragment_id": fragment_id,
                        "result_id": fragment.get("result_id"),
                        "source_partition_id": fragment.get("source_partition_id"),
                        "source_node_id": fragment.get("source_node_id"),
                        "target_node_id": fragment.get("target_node_id"),
                        "destination_partition_id": destination,
                        "evidence_kind": fragment.get("evidence_kind"),
                        "evidence_refs": fragment.get("evidence_refs", []),
                    }
                )
            input_group["transfer_attempt_ids"].update(
                str(attempt.get("transfer_attempt_id"))
                for attempt in matching_attempts
                if attempt.get("transfer_attempt_id")
            )
            input_group["source_partition_ids"].update(
                integer(value)
                for value in read.get("source_partition_ids", [])
                if integer(value) is not None
            )

        inputs = []
        for input_group in grouped_inputs.values():
            fragment_values = sorted(
                input_group.pop("fragments").values(),
                key=lambda item: (
                    integer(item.get("source_partition_id")) or -1,
                    str(item.get("fragment_id") or ""),
                ),
            )
            transfer_attempt_ids = sorted(input_group.pop("transfer_attempt_ids"))
            source_partition_ids = sorted(input_group.pop("source_partition_ids"))
            fragment_count = len(fragment_values) or len(source_partition_ids)
            inputs.append(
                compact_mapping(
                    {
                        **input_group,
                        "consumer_read_ids": sorted(
                            {str(value) for value in input_group["consumer_read_ids"] if value}
                        ),
                        "reader_operator_node_ids": sorted(
                            {
                                str(value)
                                for value in input_group["reader_operator_node_ids"]
                                if value
                            }
                        ),
                        "fragment_count": fragment_count,
                        "fragment_identity_granularity": (
                            "exact_result_id"
                            if fragment_values
                            else "derived_source_partition_reference"
                        ),
                        "transfer_attempt_count": len(transfer_attempt_ids),
                        "transfer_attempt_ids": transfer_attempt_ids,
                        "source_partition_ids": source_partition_ids,
                        "fragments": fragment_values,
                        "evidence_status": "complete" if fragment_values else "derived",
                    }
                )
            )

        join_operator_ids = sorted(
            {
                str(value)
                for read in group["reads"]
                for value in read.get("ancestor_join_operator_node_ids", [])
                if value
            }
        )
        reader_operator_ids = sorted(
            {
                str(read.get("reader_operator_node_id"))
                for read in group["reads"]
                if read.get("reader_operator_node_id")
            }
        )
        target_id = f"target-partition:{digest([region, target, destination])}"
        result.append(
            {
                "target_partition_id": target_id,
                "region": region,
                "target_node_id": target,
                "destination_partition_id": destination,
                "input_count": len(inputs),
                "fragment_count": sum(item["fragment_count"] for item in inputs),
                "consumer_read_count": len(group["reads"]),
                "inputs": sorted(
                    inputs,
                    key=lambda item: (
                        str(item.get("input_name") or ""),
                        str(item.get("result_set_id") or ""),
                    ),
                ),
                "consumer_plan": {
                    "join_operator_node_ids": join_operator_ids,
                    "reader_operator_node_ids": reader_operator_ids,
                    "consumer_execution_node_ids": sorted(
                        {
                            str(read.get("consumer_execution_node_id"))
                            for read in group["reads"]
                            if read.get("consumer_execution_node_id")
                        }
                    ),
                },
                "evidence_status": (
                    "complete"
                    if inputs and all(item["evidence_status"] == "complete" for item in inputs)
                    else "derived" if inputs else "partial"
                ),
            }
        )
    return result


def coordinator_consumer_reads(
    operator_graph: Mapping[str, Any],
    nodes: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Bind coordinator readers without representing their backend as a worker."""
    outgoing: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    owned: set[str] = set()
    for edge in operator_graph.get("edges", []):
        outgoing[str(edge.get("source") or "")].append(edge)
        if edge.get("relation") == "coordinator_task_execution":
            owned.add(str(edge.get("target") or ""))
    reads = []
    for execution_id in sorted(owned):
        attrs = mapping(nodes.get(execution_id, {}).get("attributes"))
        host = str(attrs.get("coordinator_host") or "")
        if not host:
            continue
        roots = [str(edge["target"]) for edge in outgoing[execution_id]
                 if edge.get("relation") == "coordinator_task_plan"]
        operators = plan_descendants(roots, outgoing)
        for binding in partition_reader_bindings(operators, nodes):
            operator_id = str(binding["reader_operator_node_id"])
            properties = mapping(mapping(nodes[operator_id].get("attributes")).get("properties"))
            rows = plan_row_measurement(properties)
            reads.append(compact_mapping({
                **binding,
                "consumer_read_id": f"consumer-read:{digest([execution_id, operator_id, binding['channel_id']])}",
                "region": attrs.get("region"),
                "consumer_execution_node_id": execution_id,
                # Retained compatibility key names a physical endpoint, not its role.
                "consumer_worker_host": host,
                "consumer_node_role": "regional_coordinator",
                "rows": rows,
                "actual_loops": rows.get("actual_loops"),
                "actual_total_time_ms": finite_number(properties.get("Actual Total Time")),
                "timing": execution_timing(attrs),
                "temp_read_blocks": finite_number(properties.get("Temp Read Blocks")),
                "temp_written_blocks": finite_number(properties.get("Temp Written Blocks")),
                "identity_basis": "coordinator_function_scan_call",
                "evidence_refs": [execution_id, operator_id],
                "evidence_kind": "observed",
            }))
    return reads


def collect_consumer_reads(
    stage_view: Mapping[str, Any],
    graph_nodes: Mapping[str, Mapping[str, Any]],
    incoming_plan: Mapping[str, list[str]],
) -> list[dict[str, Any]]:
    reads: dict[str, dict[str, Any]] = {}
    for stage in stage_view.get("stages", []):
        if not isinstance(stage, Mapping):
            continue
        for phase in stage.get("phases", []):
            if not isinstance(phase, Mapping) or phase.get("kind") != "partition_exchange":
                continue
            for channel in phase.get("exchange_channels", []):
                if not isinstance(channel, Mapping):
                    continue
                bindings = channel.get("reader_bindings", [])
                if not bindings:
                    bindings = legacy_reader_bindings(channel)
                for binding in bindings:
                    if not isinstance(binding, Mapping):
                        continue
                    operator_id = str(binding.get("reader_operator_node_id") or "")
                    execution_id = str(binding.get("consumer_execution_node_id") or "")
                    identity = [
                        stage.get("stage_id"),
                        operator_id,
                        execution_id,
                        binding.get("channel_id"),
                    ]
                    read_id = f"consumer-read:{digest(identity)}"
                    operator = graph_nodes.get(operator_id, {})
                    execution = graph_nodes.get(execution_id, {})
                    properties = mapping(mapping(operator.get("attributes")).get("properties"))
                    execution_attributes = mapping(execution.get("attributes"))
                    parent_ids = incoming_plan.get(operator_id, [])
                    grandparent_ids = sorted(
                        {
                            ancestor
                            for parent_id in parent_ids
                            for ancestor in incoming_plan.get(parent_id, [])
                        }
                    )
                    row_measurement = plan_row_measurement(properties)
                    reads[read_id] = compact_mapping(
                        {
                            "consumer_read_id": read_id,
                            "stage_id": stage.get("stage_id"),
                            "region": stage.get("region"),
                            "channel_id": binding.get("channel_id"),
                            "result_set_id": binding.get("result_set_id"),
                            "result_ids": binding.get("result_ids"),
                            "transfer_batch_ids": binding.get("transfer_batch_ids"),
                            "source_partition_ids": binding.get("source_partition_ids"),
                            "destination_partition_id": binding.get(
                                "destination_partition_id"
                            ),
                            "consumer_worker_host": binding.get("consumer_worker_host"),
                            "consumer_execution_node_id": execution_id,
                            "reader_operator_node_id": operator_id,
                            "reader_alias": binding.get("reader_alias"),
                            "parent_operator_node_ids": parent_ids,
                            "ancestor_join_operator_node_ids": grandparent_ids,
                            "rows": row_measurement,
                            "actual_loops": row_measurement.get("actual_loops"),
                            "actual_total_time_ms": finite_number(
                                properties.get("Actual Total Time")
                            ),
                            "timing": execution_timing(execution_attributes),
                            "temp_read_blocks": finite_number(
                                properties.get("Temp Read Blocks")
                            ),
                            "temp_written_blocks": finite_number(
                                properties.get("Temp Written Blocks")
                            ),
                            "identity_basis": binding.get("association_basis"),
                            "evidence_kind": "observed",
                            "evidence_refs": sorted(
                                {
                                    operator_id,
                                    execution_id,
                                    *(
                                        str(ref)
                                        for ref in binding.get("evidence_refs", [])
                                        if ref
                                    ),
                                }
                            ),
                        }
                    )
    return sorted(reads.values(), key=lambda item: str(item["consumer_read_id"]))


def summarize_lineage(
    nodes: list[Mapping[str, Any]],
    edges: list[Mapping[str, Any]],
    stage_view: Mapping[str, Any],
    target_partitions: list[Mapping[str, Any]],
) -> dict[str, Any]:
    by_kind: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for node in nodes:
        by_kind[str(node.get("kind") or "")].append(node)

    fragments = by_kind["produced_fragment"]
    batches = by_kind["transfer_batch"]
    attempts = by_kind["transfer_attempt"]
    replicas = by_kind["materialized_replica"]
    reads = by_kind["consumer_read"]
    result_sets = by_kind["intermediate_result"]
    stage_ids = {
        str(stage.get("stage_id"))
        for stage in stage_view.get("stages", [])
        if isinstance(stage, Mapping)
        and stage.get("stage_id")
        and any(
            isinstance(phase, Mapping) and phase.get("kind") == "partition_exchange"
            for phase in stage.get("phases", [])
        )
    }
    planner_expectations = repartition_planner_expectations(stage_view)
    producer_refs = {
        str(ref)
        for node in result_sets
        for ref in mapping(node.get("attributes")).get("evidence_refs", [])
        if ref
    }

    classified_attempts: list[tuple[str, str, str, str]] = []
    unresolved_attempts = 0
    retry_attempts = 0
    target_fanin: dict[tuple[str, str, int], set[str]] = defaultdict(set)
    target_partitions_by_role: dict[str, set[tuple[str, str, int]]] = defaultdict(set)
    target_role_by_fetch_call = {
        str(mapping(node.get("attributes")).get("fetch_call_id") or ""): str(
            mapping(node.get("attributes")).get("target_node_role") or "worker"
        )
        for node in batches
        if mapping(node.get("attributes")).get("fetch_call_id")
    }
    for node in attempts:
        attributes = mapping(node.get("attributes"))
        source = str(attributes.get("source_node_id") or "")
        target = str(attributes.get("target_node_id") or "")
        result_id = str(attributes.get("result_id") or "")
        fragment_id = str(attributes.get("produced_fragment_id") or "")
        destination = integer(attributes.get("destination_partition_id"))
        if attributes.get("retry") is True:
            retry_attempts += 1
        if target and destination is not None:
            key = (
                str(attributes.get("region") or ""),
                target,
                destination,
            )
            target_role = str(
                attributes.get("target_node_role")
                or target_role_by_fetch_call.get(
                    str(attributes.get("fetch_call_id") or "")
                )
                or "worker"
            )
            target_partitions_by_role[target_role].add(key)
        if not source or not target or not result_id or not fragment_id or destination is None:
            unresolved_attempts += 1
            continue
        classified_attempts.append(
            (source, target, result_id, str(attributes.get("fetch_call_id") or ""))
        )
        key = (str(attributes.get("region") or ""), target, destination)
        target_fanin[key].add(fragment_id)

    remote = sum(source != target for source, target, _, _ in classified_attempts)
    local = sum(source == target for source, target, _, _ in classified_attempts)
    classified_fragments = {
        (source, target, result_id)
        for source, target, result_id, _ in classified_attempts
    }
    remote_fragments = sum(
        source != target for source, target, _ in classified_fragments
    )
    observed_target_partitions = set().union(*target_partitions_by_role.values())
    aggregate_batches = [
        mapping(node.get("attributes"))
        for node in replicas
        if mapping(node.get("attributes")).get("source_node_ids")
    ]
    batch_attributes = [mapping(node.get("attributes")) for node in batches]
    transfer_matrix = (
        build_transfer_matrix(classified_attempts, batch_attributes)
        if classified_attempts
        else build_aggregate_transfer_matrix(aggregate_batches)
    )
    aggregate_fragment_count = sum(
        integer(item.get("source_fragment_count")) or 0
        for item in aggregate_batches
    )
    aggregate_attempt_count = sum(
        integer(item.get("fetch_event_count")) or 0
        for item in aggregate_batches
    )
    fragment_sizes = [
        value
        for node in fragments
        if (value := available_metric_value(mapping(node.get("attributes")).get("bytes")))
        is not None
    ]
    fragment_size_cv = (
        statistics.pstdev(fragment_sizes) / statistics.fmean(fragment_sizes)
        if len(fragment_sizes) == len(fragments)
        and len(fragment_sizes) > 1
        and statistics.fmean(fragment_sizes) > 0
        else 0.0
        if len(fragment_sizes) == len(fragments) == 1
        else None
    )
    observed_batch_bytes = [
        value
        for batch in batch_attributes
        if (value := available_metric_value(batch.get("transfer_bytes"))) is not None
    ]
    transfer_batch_byte_coverage = {
        "observed": len(observed_batch_bytes),
        "expected": len(batch_attributes),
        "status": (
            "complete"
            if batch_attributes and len(observed_batch_bytes) == len(batch_attributes)
            else "partial"
            if observed_batch_bytes
            else "unavailable"
        ),
    }

    adjacency: dict[str, set[str]] = defaultdict(set)
    consumer_ids = {str(node.get("id")) for node in reads}
    for edge in edges:
        adjacency[str(edge.get("source") or "")].add(str(edge.get("target") or ""))
    orphan_fragments = sum(
        not reaches_any(str(node.get("id") or ""), consumer_ids, adjacency)
        for node in fragments
    )

    lifetimes = intermediate_lifetimes(result_sets, reads)
    unique_fragment_copies = {
        (
            str(mapping(node.get("attributes")).get("result_id") or ""),
            str(mapping(node.get("attributes")).get("target_node_id") or ""),
        )
        for node in attempts
    }
    consumer_result_bindings = [
        str(result_id)
        for node in reads
        for result_id in mapping(node.get("attributes")).get("result_ids", [])
        if result_id
    ]
    consumer_call_counts = [
        finite_number(mapping(node.get("attributes")).get("actual_loops"))
        for node in reads
    ]
    consumer_call_count = (
        int(sum(value for value in consumer_call_counts if value is not None))
        if consumer_call_counts
        and all(value is not None for value in consumer_call_counts)
        else None
    )
    metric_summary = {
        "repartition_stage_count": len(stage_ids),
        "expected_repartition_stage_count": planner_expectations["stage_count"],
        "producer_statement_count": len(producer_refs),
        "expected_producer_statement_count": planner_expectations[
            "producer_statement_count"
        ],
        "logical_fragment_count": len(fragments) or aggregate_fragment_count,
        "potential_fragment_slot_count": planner_expectations[
            "potential_fragment_slot_count"
        ],
        # Deprecated compatibility fields. They are planner context, not a
        # completeness oracle for non-empty runtime artifacts.
        "expected_logical_fragment_count": 0,
        "fetch_call_count": len(batches),
        "fragment_copy_attempt_count": len(attempts) or aggregate_attempt_count,
        "unique_fragment_copy_count": len(unique_fragment_copies),
        "retry_fragment_copy_count": retry_attempts,
        "transfer_attempt_count": len(attempts) or aggregate_attempt_count,
        "expected_transfer_attempt_count": 0,
        "remote_transfer_count": remote,
        "local_transfer_count": local,
        "transfer_locality_availability": (
            "complete" if classified_attempts else "unavailable"
        ),
        "classified_transfer_count": len(classified_attempts),
        "classified_fragment_count": len(classified_fragments),
        "unresolved_fetch_count": unresolved_attempts,
        "retry_transfer_count": retry_attempts,
        "remote_fragment_fraction": (
            remote_fragments / len(classified_fragments)
            if classified_fragments
            else None
        ),
        "target_partition_count": (
            len(observed_target_partitions)
            or len(target_fanin)
            or len(target_partitions)
        ),
        "worker_target_partition_count": len(target_partitions_by_role["worker"]),
        "coordinator_target_partition_count": len(
            target_partitions_by_role["coordinator"]
        ),
        "expected_target_partition_count": planner_expectations[
            "target_partition_count"
        ],
        "target_fanin_isf": normalized_isf(
            [float(len(value)) for value in target_fanin.values()]
        ),
        "target_fanin_basis": "logical_fragments_per_target_partition",
        "fragment_size_cv": fragment_size_cv,
        "fragment_size_observed_count": len(fragment_sizes),
        "repartition_transfer_bytes": (
            sum(observed_batch_bytes) if observed_batch_bytes else None
        ),
        "repartition_transfer_bytes_availability": transfer_batch_byte_coverage[
            "status"
        ],
        "repartition_transfer_batch_byte_coverage": transfer_batch_byte_coverage,
        "consumer_function_scan_count": len(reads),
        "consumer_call_count": consumer_call_count,
        "consumer_result_binding_count": len(consumer_result_bindings),
        "unique_consumed_fragment_count": len(set(consumer_result_bindings)),
        "consumer_read_count": len(reads),
        "expected_consumer_read_count": 0,
        "planned_consumer_slot_count": planner_expectations[
            "planned_consumer_slot_count"
        ],
        "orphan_fragment_count": orphan_fragments,
        "intermediate_lifetime_ms": max(lifetimes) if lifetimes else None,
        "intermediate_lifetime_observed_count": len(lifetimes),
        "intermediate_result_count": len(result_sets),
    }
    return {"metrics": metric_summary, "transfer_matrix": transfer_matrix}


def repartition_planner_expectations(
    stage_view: Mapping[str, Any],
) -> dict[str, int]:
    """Return planner capacity hints, never runtime completeness expectations."""
    stage_count = 0
    producer_count = 0
    target_partition_count = 0
    planned_consumer_slot_count = 0
    potential_fragment_slot_count = 0
    for stage in stage_view.get("stages", []):
        if not isinstance(stage, Mapping) or not any(
            isinstance(phase, Mapping) and phase.get("kind") == "partition_exchange"
            for phase in stage.get("phases", [])
        ):
            continue
        stage_count += 1
        counts = mapping(stage.get("planner_counts"))
        map_count = integer(counts.get("map_task_count")) or 0
        merge_count = integer(counts.get("merge_task_count")) or 0
        final_count = integer(counts.get("task_count")) or 0
        producer_count += map_count
        target_partition_count += final_count
        planned_consumer_slot_count += merge_count
        # This is a theoretical source-to-target capacity. Empty artifacts can
        # be skipped and multiple result IDs can be fetched in one call.
        potential_fragment_slot_count += map_count * final_count
    return {
        "stage_count": stage_count,
        "producer_statement_count": producer_count,
        "potential_fragment_slot_count": potential_fragment_slot_count,
        "target_partition_count": target_partition_count,
        "planned_consumer_slot_count": planned_consumer_slot_count,
    }


def build_transfer_matrix(
    attempts: list[tuple[str, str, str, str]],
    batches: list[Mapping[str, Any]],
) -> dict[str, Any]:
    counts: dict[tuple[str, str], set[str]] = defaultdict(set)
    attempt_counts: dict[tuple[str, str], int] = defaultdict(int)
    fetch_calls: dict[tuple[str, str], set[str]] = defaultdict(set)
    for source, target, result_id, fetch_call_id in attempts:
        counts[(source, target)].add(result_id)
        attempt_counts[(source, target)] += 1
        if fetch_call_id:
            fetch_calls[(source, target)].add(fetch_call_id)
    batch_bytes_by_call = {
        str(batch.get("fetch_call_id") or ""): available_metric_value(
            batch.get("transfer_bytes")
        )
        for batch in batches
        if batch.get("fetch_call_id")
    }
    endpoints = sorted({value for pair in counts for value in pair})
    cells = []
    for source, target in sorted(counts):
        cell_calls = fetch_calls[(source, target)]
        observed_values = [
            batch_bytes_by_call[call_id]
            for call_id in cell_calls
            if batch_bytes_by_call.get(call_id) is not None
        ]
        byte_measurement = (
            {
                "availability": "complete",
                "value": sum(observed_values),
                "unit": "bytes",
                "measurement_kind": "observed",
                "semantics": CITUS_FETCH_BATCH_BYTE_SEMANTICS,
                "observed_batch_count": len(observed_values),
                "expected_batch_count": len(cell_calls),
            }
            if cell_calls and len(observed_values) == len(cell_calls)
            else {
                "availability": "partial" if observed_values else "unavailable",
                "value": sum(observed_values) if observed_values else None,
                "unit": "bytes",
                "measurement_kind": "observed",
                "semantics": CITUS_FETCH_BATCH_BYTE_SEMANTICS,
                "observed_batch_count": len(observed_values),
                "expected_batch_count": len(cell_calls),
                "reason": "not every Citus fetch batch has a direct byte measurement",
            }
        )
        cells.append({
            "source_node_id": source,
            "target_node_id": target,
            "locality": "local" if source == target else "remote",
            "logical_fragment_count": len(counts[(source, target)]),
            "transfer_attempt_count": attempt_counts[(source, target)],
            "fetch_call_count": len(fetch_calls[(source, target)]),
            "display_value": len(counts[(source, target)]),
            "display_unit": "logical_fragments",
            "bytes": byte_measurement,
        })
    return {
        "rows": endpoints,
        "columns": endpoints,
        "cells": cells,
        "default_unit": "logical_fragments",
        "interpretation": (
            "Each populated cell counts unique result IDs copied from source to target. "
            "When every Citus fetch call in the cell exposes its scalar result, bytes are "
            "the directly observed sum of materialized fetch batches."
        ),
    }


def build_aggregate_transfer_matrix(
    batches: list[Mapping[str, Any]],
) -> dict[str, Any]:
    """Retain an older capture's exact batch scope without inventing per-source splits."""
    cells = []
    endpoints: set[str] = set()
    for batch in batches:
        sources = sorted(
            {str(value) for value in batch.get("source_node_ids", []) if value}
        )
        target = str(batch.get("target_node_id") or "")
        if not sources or not target:
            continue
        source_group = " + ".join(sources)
        endpoints.update((source_group, target))
        cells.append(
            {
                "source_node_id": source_group,
                "source_node_ids": sources,
                "target_node_id": target,
                "locality": (
                    "local" if sources == [target] else "mixed" if target in sources else "remote"
                ),
                "logical_fragment_count": integer(batch.get("source_fragment_count")) or 0,
                "transfer_attempt_count": integer(batch.get("fetch_event_count")) or 0,
                "fetch_call_count": integer(batch.get("fetch_call_count")) or 0,
                "display_value": integer(batch.get("source_fragment_count")) or 0,
                "display_unit": "logical_fragments",
                "quality": "aggregate_observed",
                "bytes": batch.get("transfer_bytes") or {
                    "availability": "unavailable",
                    "reason": "per-transfer bytes are not exposed by the captured fetch plan",
                },
            }
        )
    return {
        "rows": sorted({str(cell["source_node_id"]) for cell in cells}),
        "columns": sorted({str(cell["target_node_id"]) for cell in cells}),
        "cells": sorted(
            cells,
            key=lambda item: (
                str(item["source_node_id"]),
                str(item["target_node_id"]),
            ),
        ),
        "default_unit": "logical_fragments",
        "quality": "aggregate_observed",
        "interpretation": (
            "The older capture retains exact target batches and their source-worker set, "
            "but not a per-source fragment split. Each row is therefore a source group."
        ),
    }


def intermediate_lifetimes(
    result_sets: list[Mapping[str, Any]],
    reads: list[Mapping[str, Any]],
) -> list[float]:
    read_finish: dict[tuple[str, str], list[float]] = defaultdict(list)
    for node in reads:
        attributes = mapping(node.get("attributes"))
        finish = finite_number(mapping(attributes.get("timing")).get("finished_at_unix"))
        if finish is not None:
            read_finish[
                (
                    str(attributes.get("region") or ""),
                    str(attributes.get("result_set_id") or ""),
                )
            ].append(finish)
    lifetimes = []
    for node in result_sets:
        attributes = mapping(node.get("attributes"))
        produced = finite_number(
            mapping(attributes.get("producer_timing")).get("finished_at_unix")
        )
        finishes = read_finish.get(
            (
                str(attributes.get("region") or ""),
                str(attributes.get("result_set_id") or ""),
            ),
            [],
        )
        if produced is not None and finishes and max(finishes) >= produced:
            lifetimes.append((max(finishes) - produced) * 1000.0)
    return lifetimes


def reaches_any(
    start: str,
    targets: set[str],
    adjacency: Mapping[str, set[str]],
) -> bool:
    pending = [start]
    seen: set[str] = set()
    while pending:
        current = pending.pop()
        if current in targets:
            return True
        if current in seen:
            continue
        seen.add(current)
        pending.extend(adjacency.get(current, set()) - seen)
    return False


def execution_timing(attributes: Mapping[str, Any]) -> dict[str, Any]:
    started = finite_number(
        attributes.get("normalized_started_at_unix")
        if attributes.get("normalized_started_at_unix") is not None
        else attributes.get("started_at_unix")
    )
    finished = finite_number(
        attributes.get("normalized_finished_at_unix")
        if attributes.get("normalized_finished_at_unix") is not None
        else attributes.get("finished_at_unix")
    )
    if started is None or finished is None or finished < started:
        return {"availability": "unavailable"}
    return {
        "availability": "complete",
        "started_at_unix": started,
        "finished_at_unix": finished,
        "duration_ms": (finished - started) * 1000.0,
    }


def available_metric_value(value: Any) -> float | None:
    record = mapping(value)
    if record.get("availability") not in {"complete", "observed"}:
        return None
    return finite_number(record.get("value"))


def normalized_isf(values: list[float]) -> float | None:
    if not values:
        return None
    if len(values) == 1:
        return 0.0
    mean = statistics.fmean(values)
    if mean == 0:
        return 0.0 if max(values) == 0 else None
    return max(0.0, min(1.0, (max(values) / mean - 1.0) / (len(values) - 1.0)))


def integer(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def lifecycle_source(
    lifecycle: Mapping[str, Any] | None,
    stage_view: Mapping[str, Any],
) -> Mapping[str, Any]:
    if isinstance(lifecycle, Mapping) and lifecycle.get("result_sets"):
        return lifecycle

    return embedded_intermediate_lifecycle(stage_view)


def embedded_intermediate_lifecycle(
    stage_view: Mapping[str, Any],
) -> dict[str, Any]:
    """Recover the aggregate lifecycle retained by an older stage projection."""

    result_sets: dict[tuple[str, str], Mapping[str, Any]] = {}
    batches: dict[str, Mapping[str, Any]] = {}
    for stage in stage_view.get("stages", []):
        if not isinstance(stage, Mapping):
            continue
        for phase in stage.get("phases", []):
            if not isinstance(phase, Mapping) or phase.get("kind") != "partition_exchange":
                continue
            embedded = mapping(phase.get("artifact_lifecycle"))
            for item in embedded.get("result_sets", []):
                if not isinstance(item, Mapping):
                    continue
                key = (
                    str(item.get("region") or stage.get("region") or ""),
                    str(item.get("result_set_id") or ""),
                )
                result_sets[key] = item
            for item in embedded.get("target_replica_batches", []):
                if isinstance(item, Mapping) and item.get("transfer_batch_id"):
                    batches[str(item["transfer_batch_id"])] = item
    return {
        "schema_version": "citracer-citus-intermediate-lifecycle-v1-embedded",
        "result_sets": list(result_sets.values()),
        "target_replica_batches": list(batches.values()),
    }


def legacy_reader_bindings(channel: Mapping[str, Any]) -> list[dict[str, Any]]:
    execution_ids = [str(value) for value in channel.get("consumer_execution_node_ids", [])]
    operator_ids = [str(value) for value in channel.get("reader_operator_node_ids", [])]
    worker_hosts = [str(value) for value in channel.get("consumer_worker_hosts", [])]
    aliases = [str(value) for value in channel.get("reader_aliases", [])]
    lifecycle = mapping(channel.get("artifact_lifecycle"))
    replicas = mapping(lifecycle.get("target_local_replicas"))
    count = max(len(execution_ids), len(operator_ids), 0)
    return [
        {
            "channel_id": channel.get("channel_id"),
            "result_set_id": channel.get("result_set_id"),
            "source_partition_ids": channel.get("source_partition_ids"),
            "destination_partition_id": channel.get("destination_partition_id"),
            "consumer_worker_host": worker_hosts[index] if index < len(worker_hosts) else None,
            "consumer_execution_node_id": (
                execution_ids[index] if index < len(execution_ids) else None
            ),
            "reader_operator_node_id": operator_ids[index] if index < len(operator_ids) else None,
            "reader_alias": aliases[index] if index < len(aliases) else None,
            "transfer_batch_ids": replicas.get("transfer_batch_ids", []),
            "association_basis": "legacy_exact_reader_and_replica_batch",
        }
        for index in range(count)
    ]


def lineage_issues(source: Mapping[str, Any]) -> list[dict[str, Any]]:
    if source.get("schema_version") != "citracer-citus-intermediate-lifecycle-v1-embedded":
        return []
    return [
        {
            "code": "aggregate_legacy_intermediate_lifecycle",
            "severity": "info",
            "message": (
                "The saved trace retains result sets and target replica batches but not "
                "the v2 per-fragment transfer entities. No fragment rows or bytes were inferred."
            ),
        }
    ]


def plan_parent_index(graph: Mapping[str, Any]) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for edge in graph.get("edges", []):
        if not isinstance(edge, Mapping) or edge.get("relation") != "plan_child":
            continue
        target = str(edge.get("target") or "")
        result.setdefault(target, []).append(str(edge.get("source") or ""))
    return {key: sorted(value) for key, value in result.items()}


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def compact_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    return {
        str(key): json_value(item)
        for key, item in value.items()
        if item is not None and item != [] and item != {}
    }


def finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if result == result and abs(result) != float("inf") else None
