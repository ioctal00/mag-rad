from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from typing import Any

from citracer.analysis.boundary_contract import (
    ARTIFACT_PATH_RELATIONS,
    BOUNDARY_RELATIONS,
    boundary_comparison_contract,
    define_boundary_measurement,
)
from citracer.analysis.measurement_contract import (
    homogeneous_measurement_definition,
    measurement_semantics,
    measurement_value,
    with_measurement_definition,
)
from citracer.core.data_volume import CITUS_FETCH_BATCH_BYTE_SEMANTICS
from citracer.core.model import TraceContractError, json_value
from citracer.core.plan_rows import plan_row_measurement


def build_typed_boundary_ledger(document: Mapping[str, Any]) -> dict[str, Any]:
    """Build nonduplicated data-boundary records from canonical relations.

    Projection graphs retain the measured edge attributes. ``canonical_trace``
    supplies the common identity space and authoritative relation references.
    """
    graph_indexes = build_graph_indexes(document)
    plan_index = build_plan_index(document)
    lineage_index = build_artifact_lineage_index(document, graph_indexes)
    records: list[dict[str, Any]] = []
    dispatch_members: dict[str, list[dict[str, Any]]] = defaultdict(list)
    transfer_members: dict[str, list[dict[str, Any]]] = defaultdict(list)
    consumed_relation_refs: set[str] = set()

    canonical = mapping(document.get("canonical_trace"))
    for relation in canonical.get("relation_evidence", []):
        if not isinstance(relation, Mapping):
            continue
        relation_name = str(relation.get("relation") or "")
        if relation_name not in BOUNDARY_RELATIONS:
            continue
        relation_ref = str(relation.get("relation_ref") or "")
        if not relation_ref:
            raise TraceContractError(
                f"{relation_name} boundary evidence is missing relation_ref"
            )
        if relation_ref in consumed_relation_refs:
            raise TraceContractError(
                f"duplicate typed-boundary relation_ref: {relation_ref}"
            )
        consumed_relation_refs.add(relation_ref)
        resolved = resolve_relation(relation, graph_indexes)
        if resolved is None:
            continue
        graph_ref, edge, nodes = resolved
        if relation_name == "dispatches_to":
            dispatch_members[str(edge.get("source") or "")].append(
                {
                    "relation": relation,
                    "edge": edge,
                    "nodes": nodes,
                }
            )
        elif relation_name == "citus_task":
            records.append(
                worker_to_region_record(
                    relation,
                    edge,
                    nodes,
                    graph_indexes.get("operator_execution_graph", {}),
                    plan_index,
                )
            )
        elif relation_name == "member_of_transfer_batch":
            transfer_members[str(edge.get("target") or "")].append(
                {
                    "relation": relation,
                    "edge": edge,
                    "nodes": nodes,
                    "graph_ref": graph_ref,
                }
            )

    for dispatch_id, members in sorted(dispatch_members.items()):
        records.append(
            region_to_gac_record_for_dispatch(
                dispatch_id,
                members,
                graph_indexes.get("operator_execution_graph", {}),
            )
        )

    for batch_id, members in sorted(transfer_members.items()):
        record = repartition_batch_record(batch_id, members, lineage_index)
        if record is not None:
            records.append(record)

    records.sort(key=lambda item: str(item["boundary_record_id"]))
    return {
        "aggregation": "additive_only_across_nonduplicated_boundary_records",
        "records": records,
        "rollups": rollup_boundary_records(records),
        "semantics": {
            "identity": (
                "Every record is backed by canonical relation_ref values; projection "
                "graphs remain authoritative for measured edge attributes."
            ),
            "deduplication": (
                "dispatches_to represents one region-to-GAC branch, citus_task one "
                "worker result boundary, and one transfer-batch record represents all "
                "member fragment bindings without repeating batch bytes."
            ),
            "bytes": (
                "Byte sums retain their boundary-specific payload semantics. They are "
                "not TCP wire bytes unless the underlying measurement says so."
            ),
            "repartition_batches": (
                "A fetch call is one transfer-batch record. Fragment bindings remain "
                "individually identifiable, while batch bytes are stored and summed once."
            ),
        },
    }


def region_to_gac_record_for_dispatch(
    dispatch_id: str,
    members: list[dict[str, Any]],
    operator_index: Mapping[str, Any],
) -> dict[str, Any]:
    if len(members) == 1:
        only = members[0]
        return region_to_gac_record(
            only["relation"], only["edge"], only["nodes"], operator_index
        )
    ordered = sorted(
        members,
        key=lambda item: (
            str(item["edge"].get("target") or ""),
            str(item["relation"].get("relation_ref") or ""),
        ),
    )
    first = ordered[0]
    record = region_to_gac_record(
        first["relation"], first["edge"], first["nodes"], operator_index
    )
    execution_ids = sorted(
        {
            str(item["edge"].get("target") or "")
            for item in ordered
            if item["edge"].get("target")
        }
    )
    relation_refs = sorted(
        {
            str(item["relation"].get("relation_ref") or "")
            for item in ordered
            if item["relation"].get("relation_ref")
        }
    )
    record["boundary_record_id"] = f"boundary:region-to-gac:{dispatch_id}"
    record["relation_refs"] = relation_refs
    record["canonical_relation"] = {
        "relation": "dispatches_to",
        "graph_ref": first["relation"].get("graph_ref"),
        "relation_ref_count": len(relation_refs),
    }
    record["source"] = {
        "role": "regional_coordinator",
        "node_id": None,
        "node_ids": execution_ids,
        "region": record["region"],
    }
    record["coordinator_execution_id"] = None
    record["coordinator_execution_ids"] = execution_ids
    record["counts"] = {
        "fdw_branch_count": 1,
        "regional_execution_count": len(execution_ids),
    }
    return record


def region_to_gac_record(
    relation: Mapping[str, Any],
    edge: Mapping[str, Any],
    nodes: Mapping[str, Mapping[str, Any]],
    operator_index: Mapping[str, Any],
) -> dict[str, Any]:
    dispatch = mapping(mapping(nodes.get(str(edge.get("source") or ""))).get("attributes"))
    execution_node = mapping(nodes.get(str(edge.get("target") or "")))
    execution = mapping(execution_node.get("attributes"))
    data_flow = mapping(mapping(edge.get("attributes")).get("data_flow"))
    rows = normalize_measurement(data_flow.get("rows"), unit="rows")

    foreign_scan = incoming_endpoint(
        operator_index,
        target_id=str(edge.get("source") or ""),
        relation="fdw_dispatch",
    )
    if measurement_value(rows) is None and foreign_scan is not None:
        rows = observed_plan_rows(
            mapping(mapping(foreign_scan).get("attributes")).get("properties"),
            source="postgres_explain_foreign_scan_actual_rows",
        )

    region = str(execution.get("region") or dispatch.get("region") or "unknown")
    bytes_measurement = normalize_measurement(data_flow.get("bytes"), unit="bytes")
    rows = define_boundary_measurement(rows, "region_to_gac", "rows")
    bytes_measurement = define_boundary_measurement(
        bytes_measurement, "region_to_gac", "bytes"
    )
    fetch_batches = fdw_fetch_batch_measurement(dispatch)
    fetched_rows = fdw_fetched_rows_measurement(dispatch)
    local_rescan_count = positive_int(dispatch.get("fdw_local_rescan_count"))
    exact_identity = {
        "boundary_kind": "region_to_gac",
        "region": region,
        "gac_plan_path": json_value(dispatch.get("gac_plan_path") or []),
        "remote_sql_hash": dispatch.get("normalized_remote_sql_hash"),
        "payload_semantics": measurement_semantics(bytes_measurement),
    }
    comparison = boundary_comparison_contract(
        exact=exact_identity,
        semantic={
            "boundary_kind": "region_to_gac",
            "region": region,
            "source_role": "regional_coordinator",
            "target_role": "gac",
            "payload_semantics": measurement_semantics(bytes_measurement),
        },
        rollup={"boundary_kind": "region_to_gac", "region": region},
        mechanism={"boundary_kind": "region_to_gac"},
        branch={
            "boundary_kind": "region_to_gac",
            "region": region,
            "remote_sql_hash": dispatch.get("normalized_remote_sql_hash"),
            "payload_semantics": measurement_semantics(bytes_measurement),
        },
    )
    return {
        "boundary_record_id": f"boundary:region-to-gac:{edge.get('id')}",
        **comparison,
        "boundary_kind": "region_to_gac",
        "granularity": "fdw_branch",
        "relation_refs": [str(relation.get("relation_ref") or "")],
        "canonical_relation": relation_descriptor(relation),
        "source": {
            "role": "regional_coordinator",
            "node_id": edge.get("target"),
            "region": region,
        },
        "target": {
            "role": "gac",
            "node_id": foreign_scan.get("id") if foreign_scan else None,
            "gac_plan_path": dispatch.get("gac_plan_path"),
        },
        "coordinator_execution_id": edge.get("target"),
        "region": region,
        "locality": "remote",
        "counts": {
            "fdw_branch_count": 1,
            "regional_execution_count": 1,
            **(
                {"local_rescan_count": local_rescan_count}
                if local_rescan_count is not None
                else {}
            ),
        },
        "parameters": {
            "configured_fetch_size_rows": positive_int(
                dispatch.get("fdw_fetch_size")
            ),
        },
        "dimensions": {
            "rows": rows,
            "bytes": bytes_measurement,
            "fetch_batches": fetch_batches,
            **(
                {"fetched_rows": fetched_rows}
                if fetched_rows is not None
                else {}
            ),
        },
    }


def worker_to_region_record(
    relation: Mapping[str, Any],
    edge: Mapping[str, Any],
    nodes: Mapping[str, Mapping[str, Any]],
    operator_index: Mapping[str, Any],
    plan_index: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    source_id = str(edge.get("source") or "")
    task_id = str(edge.get("target") or "")
    task = mapping(mapping(nodes.get(task_id)).get("attributes"))
    data_flow = mapping(mapping(edge.get("attributes")).get("data_flow"))
    execution_site = str(task.get("execution_site") or "worker")
    boundary_kind = (
        "worker_to_region" if execution_site == "worker" else "coordinator_local_task"
    )
    rows = normalize_measurement(data_flow.get("rows"), unit="rows")
    worker_execution = outgoing_endpoint(
        operator_index,
        source_id=task_id,
        relation="actual_worker_execution",
    )
    if measurement_value(rows) is None and worker_execution is not None:
        worker_root = outgoing_endpoint(
            operator_index,
            source_id=str(worker_execution.get("id") or ""),
            relation="actual_worker_plan",
        )
        if worker_root is not None:
            rows = observed_plan_rows(
                mapping(mapping(worker_root).get("attributes")).get("properties"),
                source="postgres_explain_worker_plan_root_actual_rows",
            )

    plan_identity = plan_index.get(source_id, {})
    execution_id = plan_identity.get("statement_id")
    worker = str(task.get("worker_endpoint") or task.get("worker") or "unknown")
    region = str(task.get("region") or "unknown")
    bytes_measurement = normalize_measurement(data_flow.get("bytes"), unit="bytes")
    rows = define_boundary_measurement(rows, boundary_kind, "rows")
    bytes_measurement = define_boundary_measurement(
        bytes_measurement, boundary_kind, "bytes"
    )
    source_role = "worker" if execution_site == "worker" else "regional_coordinator"
    exact_identity = {
        "boundary_kind": boundary_kind,
        "region": region,
        "worker": worker,
        "shard_id": task.get("shard_id"),
        "task_sql_hash": task.get("normalized_query_hash"),
        "parent_plan_path": json_value(task.get("parent_plan_path") or []),
        "payload_semantics": measurement_semantics(bytes_measurement),
    }
    comparison = boundary_comparison_contract(
        exact=exact_identity,
        semantic={
            "boundary_kind": boundary_kind,
            "region": region,
            "source_role": source_role,
            "target_role": "regional_coordinator",
            "payload_semantics": measurement_semantics(bytes_measurement),
        },
        rollup={"boundary_kind": boundary_kind, "region": region},
        mechanism={"boundary_kind": boundary_kind},
        branch={
            "boundary_kind": boundary_kind,
            "region": region,
            "worker": worker,
            "payload_semantics": measurement_semantics(bytes_measurement),
        },
    )
    return {
        "boundary_record_id": f"boundary:{boundary_kind}:{edge.get('id')}",
        **comparison,
        "boundary_kind": boundary_kind,
        "granularity": "citus_task_result",
        "relation_refs": [str(relation.get("relation_ref") or "")],
        "canonical_relation": relation_descriptor(relation),
        "source": {
            "role": source_role,
            "node_id": worker_execution.get("id") if worker_execution else task_id,
            "worker": worker,
            "region": region,
        },
        "target": {
            "role": "regional_coordinator",
            "node_id": execution_id,
            "region": region,
        },
        "coordinator_execution_id": execution_id,
        "region": region,
        "locality": "remote" if execution_site == "worker" else "local",
        "task_id": task_id,
        "counts": {
            (
                "task_result_count"
                if execution_site == "worker"
                else "coordinator_local_result_count"
            ): 1
        },
        "dimensions": {
            "rows": rows,
            "bytes": bytes_measurement,
        },
    }


def repartition_batch_record(
    batch_id: str,
    members: list[Mapping[str, Any]],
    lineage_index: Mapping[str, Any],
) -> dict[str, Any] | None:
    if not members:
        return None
    batch_node = mapping(members[0]["nodes"].get(batch_id))
    batch = mapping(batch_node.get("attributes"))
    attempts = [
        mapping(mapping(item["nodes"].get(str(item["edge"].get("source") or ""))).get("attributes"))
        for item in members
    ]
    targets = sorted(
        {
            str(item.get("target_node_id") or batch.get("target_node_id") or "")
            for item in attempts
        }
        - {""}
    )
    region = str(batch.get("region") or next((item.get("region") for item in attempts), "unknown"))
    bindings = [
        build_fragment_binding(item, batch_id, lineage_index)
        for item in sorted(
            members, key=lambda value: str(mapping(value.get("edge")).get("id") or "")
        )
    ]
    sources = sorted(
        {
            str(mapping(binding.get("source")).get("worker") or "")
            for binding in bindings
        }
        - {""}
    )
    target_node_role = str(batch.get("target_node_role") or "worker")
    boundary_kind = (
        "worker_to_region_repartition"
        if target_node_role == "coordinator"
        else "worker_to_worker_repartition"
    )
    target_role = (
        "regional_coordinator"
        if target_node_role == "coordinator"
        else "worker"
    )
    locality = (
        "remote"
        if target_role == "regional_coordinator"
        else "local"
        if sources and targets and set(sources) == set(targets)
        else "remote"
        if len(sources) == 1 and len(targets) == 1
        else "mixed_or_unknown"
    )
    unique_fragment_ids = sorted(
        {
            str(binding.get("produced_fragment_id") or "")
            for binding in bindings
            if binding.get("produced_fragment_id")
        }
    )
    unique_result_ids = sorted(
        {
            str(binding.get("result_id") or "")
            for binding in bindings
            if binding.get("result_id")
        }
    )
    binding_identities = [
        (
            str(binding.get("result_id") or binding.get("produced_fragment_id") or ""),
            str(mapping(binding.get("source")).get("worker") or ""),
            str(mapping(binding.get("target")).get("worker") or ""),
        )
        for binding in bindings
    ]
    expected_bindings = positive_int(batch.get("transfer_batch_result_count"))
    if expected_bindings is None:
        result_ids = batch.get("result_ids")
        expected_bindings = len(result_ids) if isinstance(result_ids, list) else len(bindings)
    relation_refs = sorted(
        {
            str(ref)
            for binding in bindings
            for ref in binding.get("relation_refs", [])
            if ref
        }
    )
    batch_rows = aggregate_binding_rows(bindings)
    binding_replica_ids = {
        str(replica_id)
        for binding in bindings
        for replica_id in binding.get("materialized_replica_ids", [])
        if replica_id
    }
    delivered_replica_ids = {
        str(item.get("target"))
        for item in relation_edges(
            mapping(lineage_index.get("outgoing")), batch_id, "delivers_replica"
        )
        if item.get("target")
    }
    replica_ids = sorted(binding_replica_ids | delivered_replica_ids)
    tuplestore_ids = sorted(
        {
            str(item.get("target"))
            for replica_id in replica_ids
            for item in relation_edges(
                mapping(lineage_index.get("outgoing")),
                replica_id,
                "loaded_into_tuplestore",
            )
            if item.get("target")
        }
    )
    consumer_read_ids = sorted(
        {
            str(item.get("target"))
            for tuplestore_id in tuplestore_ids
            for item in relation_edges(
                mapping(lineage_index.get("outgoing")),
                tuplestore_id,
                "emits_function_scan_tuples",
            )
            if item.get("target")
        }
    )
    destination_partition_ids = sorted(
        {
            str(binding.get("destination_partition_id"))
            for binding in bindings
            if binding.get("destination_partition_id") is not None
        }
    )
    bytes_measurement = normalize_measurement(batch.get("transfer_bytes"), unit="bytes")
    if (
        boundary_kind == "worker_to_worker_repartition"
        and measurement_value(bytes_measurement) is None
    ):
        bytes_measurement = {
            "value": None,
            "unit": "bytes",
            "measurement_kind": "observed",
            "availability": "missing",
            "coverage_status": "missing",
            "reason_code": "fetch_batch_bytes_not_captured",
            "semantics": (
                measurement_semantics(bytes_measurement)
                or CITUS_FETCH_BATCH_BYTE_SEMANTICS
            ),
        }
    batch_rows = define_boundary_measurement(
        batch_rows, boundary_kind, "rows"
    )
    bytes_measurement = define_boundary_measurement(
        bytes_measurement, boundary_kind, "bytes"
    )
    exact_identity = {
        "boundary_kind": boundary_kind,
        "region": region,
        "source_workers": sources,
        "target_workers": targets,
        "locality": locality,
        "destination_partition_ids": destination_partition_ids,
        "payload_semantics": measurement_semantics(bytes_measurement),
    }
    comparison = boundary_comparison_contract(
        exact=exact_identity,
        semantic={
            "boundary_kind": boundary_kind,
            "region": region,
            "source_role": "worker",
            "target_role": target_role,
            "locality": locality,
            "payload_semantics": measurement_semantics(bytes_measurement),
        },
        rollup={
            "boundary_kind": boundary_kind,
            "region": region,
        },
        mechanism={"boundary_kind": boundary_kind},
        branch={
            "boundary_kind": boundary_kind,
            "region": region,
            "source_workers": sources,
            "target_workers": targets,
            "locality": locality,
            "payload_semantics": measurement_semantics(bytes_measurement),
        },
    )
    return {
        "boundary_record_id": f"boundary:repartition-batch:{batch_id}",
        **comparison,
        "boundary_kind": boundary_kind,
        "granularity": "fetch_transfer_batch",
        "relation_refs": relation_refs,
        "canonical_relations": [
            relation_descriptor(item["relation"]) for item in members
        ],
        "source": {"role": "worker", "worker_ids": sources, "region": region},
        "target": {"role": target_role, "worker_ids": targets, "region": region},
        "region": region,
        "locality": locality,
        "fragment_binding_count": len(members),
        "fetch_call_id": batch.get("fetch_call_id"),
        "counts": {
            "transfer_batch_count": 1,
            "fetch_call_count": 1,
            "fragment_binding_count": len(bindings),
            "unique_fragment_count": len(unique_fragment_ids or unique_result_ids),
            "transfer_attempt_count": len(bindings),
            "retry_fragment_binding_count": max(
                len(binding_identities) - len(set(binding_identities)), 0
            ),
            "target_replica_count": len(replica_ids),
            "consumer_read_count": len(consumer_read_ids),
        },
        "binding_coverage": {
            "observed": len(bindings),
            "expected": expected_bindings,
            "status": (
                "complete"
                if len(bindings) == expected_bindings
                else "partial"
            ),
        },
        "bindings": bindings,
        "artifact_lineage": {
            "produced_fragment_ids": unique_fragment_ids,
            "transfer_attempt_ids": sorted(
                str(binding.get("transfer_attempt_id"))
                for binding in bindings
                if binding.get("transfer_attempt_id")
            ),
            "transfer_batch_id": batch_id,
            "materialized_replica_ids": replica_ids,
            "consumer_tuplestore_ids": tuplestore_ids,
            "consumer_read_ids": consumer_read_ids,
        },
        "dimensions": {
            "rows": batch_rows,
            "bytes": bytes_measurement,
        },
    }


def build_fragment_binding(
    member: Mapping[str, Any],
    batch_id: str,
    lineage_index: Mapping[str, Any],
) -> dict[str, Any]:
    edge = mapping(member.get("edge"))
    nodes = mapping(member.get("nodes"))
    attempt_id = str(edge.get("source") or "")
    attempt = mapping(mapping(nodes.get(attempt_id)).get("attributes"))
    incoming = mapping(lineage_index.get("incoming"))
    outgoing = mapping(lineage_index.get("outgoing"))

    fragment_edges = relation_edges(incoming, attempt_id, "transferred_by")
    fragment_ids = sorted(
        str(item.get("source")) for item in fragment_edges if item.get("source")
    )
    fragment_id = fragment_ids[0] if len(fragment_ids) == 1 else None
    fragment = mapping(
        mapping(mapping(lineage_index.get("nodes")).get(fragment_id or "")).get(
            "attributes"
        )
    )

    attempt_replica_edges = relation_edges(outgoing, attempt_id, "materializes")
    batch_replica_edges = relation_edges(outgoing, batch_id, "delivers_replica")
    attempt_replica_ids = {
        str(item.get("target"))
        for item in attempt_replica_edges
        if item.get("target")
    }
    batch_replica_ids = {
        str(item.get("target"))
        for item in batch_replica_edges
        if item.get("target")
    }
    replica_ids = sorted(
        attempt_replica_ids & batch_replica_ids
        if batch_replica_ids
        else attempt_replica_ids
    )
    tuplestore_edges = [
        child
        for replica_id in replica_ids
        for child in relation_edges(outgoing, replica_id, "loaded_into_tuplestore")
    ]
    tuplestore_ids = sorted(
        {str(item.get("target")) for item in tuplestore_edges if item.get("target")}
    )
    consumer_edges = [
        child
        for tuplestore_id in tuplestore_ids
        for child in relation_edges(
            outgoing, tuplestore_id, "emits_function_scan_tuples"
        )
    ]
    consumer_read_ids = sorted(
        {str(item.get("target")) for item in consumer_edges if item.get("target")}
    )

    path_edges = [
        *fragment_edges,
        edge,
        *attempt_replica_edges,
        *batch_replica_edges,
        *tuplestore_edges,
        *consumer_edges,
    ]
    relation_refs_by_edge = mapping(lineage_index.get("relation_refs_by_edge"))
    relation_refs = sorted(
        {
            str(relation_refs_by_edge.get(str(item.get("id") or "")) or "")
            for item in path_edges
            if item.get("id")
            and relation_refs_by_edge.get(str(item.get("id") or ""))
        }
    )
    if member_ref := mapping(member.get("relation")).get("relation_ref"):
        relation_refs = sorted({*relation_refs, str(member_ref)})

    result_id = str(attempt.get("result_id") or fragment.get("result_id") or "")
    source_worker = str(
        attempt.get("source_node_id") or fragment.get("source_node_id") or ""
    )
    target_worker = str(attempt.get("target_node_id") or "")
    return {
        "binding_id": str(edge.get("id") or f"{batch_id}:{attempt_id}"),
        "relation_refs": relation_refs,
        "result_id": result_id or None,
        "produced_fragment_id": fragment_id,
        "transfer_attempt_id": attempt_id or None,
        "source": {"role": "worker", "worker": source_worker or None},
        "target": {"role": "worker", "worker": target_worker or None},
        "destination_partition_id": (
            attempt.get("destination_partition_id")
            if attempt.get("destination_partition_id") is not None
            else fragment.get("destination_partition_id")
        ),
        "materialized_replica_ids": replica_ids,
        "consumer_tuplestore_ids": tuplestore_ids,
        "consumer_read_ids": consumer_read_ids,
        "source_fragment_rows": with_measurement_definition(
            normalize_measurement(fragment.get("rows"), unit="rows"),
            metric_definition_id="citus.intermediate_source_fragment_rows.v1",
            scope_semantics="source_intermediate_fragment",
            aggregation_law="additive_across_unique_fragment_identity",
        ),
        "source_fragment_bytes": with_measurement_definition(
            normalize_measurement(fragment.get("bytes"), unit="bytes"),
            metric_definition_id="citus.intermediate_source_artifact_file_bytes.v1",
            scope_semantics="source_intermediate_fragment",
            payload_semantics="source_intermediate_file_size",
            aggregation_law="additive_across_unique_fragment_identity",
        ),
        "transfer_bytes": with_measurement_definition(
            missing_measurement("bytes", "bytes_observed_only_for_transfer_batch"),
            metric_definition_id="citus.repartition_fragment_transfer_bytes.v1",
            scope_semantics="individual_fragment_copy",
            payload_semantics="not_available_below_fetch_batch",
            aggregation_law="additive_across_unique_fragment_copy_attempts",
        ),
    }


def aggregate_binding_rows(bindings: list[Mapping[str, Any]]) -> dict[str, Any]:
    by_fragment: dict[str, Mapping[str, Any]] = {}
    for binding in bindings:
        fragment_id = str(
            binding.get("produced_fragment_id") or binding.get("result_id") or ""
        )
        measurement = mapping(binding.get("source_fragment_rows"))
        if fragment_id and fragment_id not in by_fragment:
            by_fragment[fragment_id] = measurement
    observed = [
        measurement
        for measurement in by_fragment.values()
        if measurement_value(measurement) is not None
    ]
    if not by_fragment or len(observed) != len(by_fragment):
        result = missing_measurement(
            "rows", "bound_fragment_row_count_not_completely_observed"
        )
        if observed:
            result.update(
                {
                    "value": sum(measurement_value(item) or 0 for item in observed),
                    "measurement_kind": "derived",
                    "availability": "partial",
                    "coverage_status": "partial",
                    "observed_fragment_count": len(observed),
                    "fragment_count": len(by_fragment),
                    "semantics": "sum_of_observed_unique_bound_fragment_rows",
                }
            )
        return result
    return {
        "value": sum(measurement_value(item) or 0 for item in observed),
        "unit": "rows",
        "measurement_kind": "derived",
        "availability": "observed",
        "coverage_status": "complete",
        "observed_fragment_count": len(observed),
        "fragment_count": len(by_fragment),
        "semantics": "sum_of_unique_bound_fragment_rows",
    }


def rollup_boundary_records(records: list[Mapping[str, Any]]) -> dict[str, Any]:
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for record in records:
        groups[str(record.get("boundary_kind") or "unknown")].append(record)
    return {
        kind: summarize_boundary_records(group)
        for kind, group in sorted(groups.items())
    }


def summarize_boundary_records(records: list[Mapping[str, Any]]) -> dict[str, Any]:
    dimensions = {}
    for dimension, unit in boundary_dimensions(records):
        measurements = [
            mapping(mapping(record.get("dimensions")).get(dimension))
            for record in records
        ]
        observed = [item for item in measurements if measurement_value(item) is not None]
        kinds = sorted({str(item.get("measurement_kind") or "unknown") for item in observed})
        unobserved = unobserved_measurement_status(measurements)
        dimensions[dimension] = {
            "value": sum(measurement_value(item) or 0.0 for item in observed) if observed else None,
            "unit": unit,
            "measurement_kind": kinds[0] if len(kinds) == 1 else "mixed" if kinds else None,
            "availability": "observed" if observed else unobserved["availability"],
            "coverage_status": (
                "complete"
                if len(observed) == len(records)
                else "partial"
                if observed
                else unobserved["coverage_status"]
            ),
            "observed_record_count": len(observed),
            "record_count": len(records),
            "aggregation_law": "additive_across_nonduplicated_boundary_records",
            **homogeneous_measurement_definition(measurements),
            **unobserved.get("reason", {}),
        }
    dimensions.update(fdw_batch_rate_dimensions(dimensions))
    count_names = sorted(
        {
            str(name)
            for record in records
            for name in mapping(record.get("counts"))
        }
    )
    counts = {
        name: sum(
            positive_int(mapping(record.get("counts")).get(name)) or 0
            for record in records
        )
        for name in count_names
    }
    result = {
        "record_count": len(records),
        "counts": counts,
        "locality_counts": dict(
            sorted(
                Counter(
                    str(item.get("locality") or "unknown") for item in records
                ).items()
            )
        ),
        "regions": sorted({str(item.get("region") or "unknown") for item in records}),
        "source_target_pairs": summarize_source_target_pairs(records),
        "dimensions": dimensions,
    }
    binding_coverages = [
        mapping(record.get("binding_coverage"))
        for record in records
        if record.get("binding_coverage") is not None
    ]
    if binding_coverages:
        observed = sum(
            positive_int(item.get("observed")) or 0 for item in binding_coverages
        )
        expected = sum(
            positive_int(item.get("expected")) or 0 for item in binding_coverages
        )
        result["binding_coverage"] = {
            "observed": observed,
            "expected": expected,
            "status": "complete" if observed == expected else "partial",
        }
    return result


def summarize_source_target_pairs(
    records: list[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for record in records:
        source = endpoint_label(mapping(record.get("source")))
        target = endpoint_label(mapping(record.get("target")))
        groups[(source, target)].append(record)
    return [
        {
            "source": source,
            "target": target,
            **summarize_boundary_records_without_pairs(group),
        }
        for (source, target), group in sorted(groups.items())
    ]


def summarize_boundary_records_without_pairs(
    records: list[Mapping[str, Any]],
) -> dict[str, Any]:
    dimensions: dict[str, Any] = {}
    for dimension, unit in boundary_dimensions(records):
        measurements = [
            mapping(mapping(record.get("dimensions")).get(dimension))
            for record in records
        ]
        observed = [item for item in measurements if measurement_value(item) is not None]
        unobserved = unobserved_measurement_status(measurements)
        dimensions[dimension] = {
            "value": (
                sum(measurement_value(item) or 0 for item in observed)
                if observed
                else None
            ),
            "unit": unit,
            "availability": "observed" if observed else unobserved["availability"],
            "coverage_status": (
                "complete"
                if len(observed) == len(records)
                else "partial"
                if observed
                else unobserved["coverage_status"]
            ),
            "aggregation_law": "additive_across_nonduplicated_boundary_records",
            **homogeneous_measurement_definition(measurements),
            **unobserved.get("reason", {}),
        }
    dimensions.update(fdw_batch_rate_dimensions(dimensions))
    count_names = {
        str(name)
        for record in records
        for name in mapping(record.get("counts"))
    }
    return {
        "record_count": len(records),
        "counts": {
            name: sum(
                positive_int(mapping(record.get("counts")).get(name)) or 0
                for record in records
            )
            for name in sorted(count_names)
        },
        "dimensions": dimensions,
    }


def boundary_dimensions(
    records: list[Mapping[str, Any]],
) -> list[tuple[str, str]]:
    names = {
        str(name)
        for record in records
        for name in mapping(record.get("dimensions"))
    }
    units = {"rows": "rows", "bytes": "bytes", "fetch_batches": "fetch_batches"}
    return [
        (
            name,
            str(
                next(
                    (
                        mapping(mapping(record.get("dimensions")).get(name)).get(
                            "unit"
                        )
                        for record in records
                        if mapping(mapping(record.get("dimensions")).get(name)).get(
                            "unit"
                        )
                    ),
                    units.get(name, "count"),
                )
            ),
        )
        for name in sorted(names)
    ]


def fdw_fetch_batch_measurement(dispatch: Mapping[str, Any]) -> dict[str, Any]:
    value = positive_int(dispatch.get("fdw_fetch_batch_count"))
    coverage = mapping(dispatch.get("fdw_fetch_coverage"))
    coverage_status = str(coverage.get("status") or "")
    if value is None:
        measurement = missing_measurement(
            "fetch_batches", "fdw_fetch_batch_count_not_observed"
        )
    else:
        measurement = {
            "value": value,
            "unit": "fetch_batches",
            "measurement_kind": "observed",
            "availability": "observed",
            "coverage_status": (
                "partial" if coverage_status == "partial" else "complete"
            ),
            "source": "postgres_fdw_fetch_callback",
        }
    return with_measurement_definition(
        measurement,
        metric_definition_id="fdw.fetch_batch_count.v1",
        scope_semantics="typed_boundary:region_to_gac",
        payload_semantics="observed_postgres_fdw_fetch_callbacks",
        aggregation_law="additive_across_nonduplicated_fdw_branches",
    )


def fdw_fetched_rows_measurement(
    dispatch: Mapping[str, Any],
) -> dict[str, Any] | None:
    value = positive_int(dispatch.get("fdw_fetched_rows"))
    if value is None:
        return None
    coverage = mapping(dispatch.get("fdw_fetch_coverage"))
    coverage_status = str(coverage.get("status") or "")
    measurement = {
        "value": value,
        "unit": "rows",
        "measurement_kind": "observed",
        "availability": "observed",
        "coverage_status": (
            "partial" if coverage_status == "partial" else "complete"
        ),
        "source": "postgres_fdw_fetch_callback",
    }
    return with_measurement_definition(
        measurement,
        metric_definition_id="fdw.fetched_rows.v1",
        scope_semantics="typed_boundary:region_to_gac",
        payload_semantics="observed_postgres_fdw_fetched_tuples",
        aggregation_law="additive_across_nonduplicated_fdw_branches",
    )


def fdw_batch_rate_dimensions(
    dimensions: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    batches = mapping(dimensions.get("fetch_batches"))
    if not batches:
        return {}
    result = {
        "rows_per_fetch_batch": derived_per_fetch_batch(
            mapping(dimensions.get("rows")),
            batches,
            unit="rows_per_fetch_batch",
            metric_definition_id="fdw.rows_per_fetch_batch.v1",
            payload_semantics="average_rows_per_observed_fdw_fetch_batch",
        ),
        "application_stream_bytes_per_fetch_batch": derived_per_fetch_batch(
            mapping(dimensions.get("bytes")),
            batches,
            unit="bytes_per_fetch_batch",
            metric_definition_id="fdw.application_stream_bytes_per_fetch_batch.v1",
            payload_semantics=(
                "average_postgres_application_stream_bytes_per_observed_fdw_fetch_batch"
            ),
        ),
    }
    fetched_rows = mapping(dimensions.get("fetched_rows"))
    if fetched_rows:
        result["fetched_rows_per_fetch_batch"] = derived_per_fetch_batch(
            fetched_rows,
            batches,
            unit="rows_per_fetch_batch",
            metric_definition_id="fdw.fetched_rows_per_fetch_batch.v1",
            payload_semantics="average_fetched_rows_per_observed_fdw_fetch_batch",
        )
        result["replay_factor"] = derived_per_fetch_batch(
            mapping(dimensions.get("rows")),
            fetched_rows,
            unit="ratio",
            metric_definition_id="fdw.replay_factor.v1",
            payload_semantics="emitted_rows_divided_by_network_fetched_rows",
        )
    return result


def derived_per_fetch_batch(
    numerator: Mapping[str, Any],
    batches: Mapping[str, Any],
    *,
    unit: str,
    metric_definition_id: str,
    payload_semantics: str,
) -> dict[str, Any]:
    numerator_value = measurement_value(numerator)
    batch_count = measurement_value(batches)
    if numerator_value is None or batch_count is None:
        measurement = {
            **missing_measurement(unit, "fetch_batch_rate_inputs_not_observed"),
            "measurement_kind": "derived",
        }
    elif batch_count == 0:
        measurement = {
            **missing_measurement(unit, "undefined_zero_fetch_batches"),
            "measurement_kind": "derived",
        }
    else:
        complete = all(
            str(item.get("coverage_status") or "complete") == "complete"
            for item in (numerator, batches)
        )
        measurement = {
            "value": numerator_value / batch_count,
            "unit": unit,
            "measurement_kind": "derived",
            "availability": "observed" if complete else "partial",
            "coverage_status": "complete" if complete else "partial",
            "numerator_metric_definition_id": numerator.get(
                "metric_definition_id"
            ),
            "denominator_metric_definition_id": batches.get(
                "metric_definition_id"
            ),
        }
    return with_measurement_definition(
        measurement,
        metric_definition_id=metric_definition_id,
        scope_semantics="typed_boundary:region_to_gac",
        payload_semantics=payload_semantics,
        aggregation_law="derived_from_rolled_up_rows_or_bytes_and_fetch_batches",
    )


def build_graph_indexes(document: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    result = {}
    for graph_ref in (
        "operator_execution_graph",
        "runtime_placement_graph",
        "intermediate_result_graph",
    ):
        graph = mapping(document.get(graph_ref))
        nodes_map: dict[str, Mapping[str, Any]] = {}
        for node in graph.get("nodes", []):
            if (type(node) is dict or isinstance(node, Mapping)) and node.get("id"):
                nodes_map[str(node["id"])] = node
        edges_map: dict[str, Mapping[str, Any]] = {}
        by_source_rel: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
        by_target_rel: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
        for edge in graph.get("edges", []):
            if (type(edge) is dict or isinstance(edge, Mapping)) and edge.get("id"):
                edges_map[str(edge["id"])] = edge
                rel = edge.get("relation")
                if rel is not None:
                    by_source_rel[(str(edge.get("source") or ""), rel)].append(edge)
                    by_target_rel[(str(edge.get("target") or ""), rel)].append(edge)
        result[graph_ref] = {
            "graph": graph,
            "nodes": nodes_map,
            "edges": edges_map,
            "by_source_rel": by_source_rel,
            "by_target_rel": by_target_rel,
        }
    return result


def build_artifact_lineage_index(
    document: Mapping[str, Any],
    graph_indexes: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    graph = mapping(graph_indexes.get("intermediate_result_graph"))
    edges = mapping(graph.get("edges"))
    relation_refs_by_edge = {
        str(item.get("edge_id")): str(item.get("relation_ref"))
        for item in mapping(document.get("canonical_trace")).get(
            "relation_evidence", []
        )
        if (type(item) is dict or isinstance(item, Mapping))
        and str(item.get("relation_ref") or "").startswith(
            "intermediate_result_graph.edges."
        )
        and item.get("edge_id")
        and item.get("relation_ref")
    }
    incoming: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    outgoing: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for edge in edges.values():
        if type(edge) is not dict and not isinstance(edge, Mapping):
            continue
        relation = str(edge.get("relation") or "")
        if (
            relation not in ARTIFACT_PATH_RELATIONS
            or str(edge.get("id") or "") not in relation_refs_by_edge
        ):
            continue
        outgoing[str(edge.get("source") or "")].append(edge)
        incoming[str(edge.get("target") or "")].append(edge)
    return {
        "nodes": mapping(graph.get("nodes")),
        "incoming": dict(incoming),
        "outgoing": dict(outgoing),
        "relation_refs_by_edge": relation_refs_by_edge,
    }


def relation_edges(
    index: Mapping[str, Any], node_id: str, relation: str
) -> list[Mapping[str, Any]]:
    values = index.get(node_id, [])
    return [
        item
        for item in values
        if (type(item) is dict or isinstance(item, Mapping)) and item.get("relation") == relation
    ]


def build_plan_index(document: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    canonical = mapping(document.get("canonical_trace"))
    identities = mapping(canonical.get("plan_scope_index")).get("operator_identities", [])
    return {
        str(item.get("operator_id")): item
        for item in identities
        if isinstance(item, Mapping) and item.get("operator_id")
    }


def resolve_relation(
    relation: Mapping[str, Any], graph_indexes: Mapping[str, Mapping[str, Any]]
) -> tuple[str, Mapping[str, Any], Mapping[str, Mapping[str, Any]]] | None:
    relation_ref = str(relation.get("relation_ref") or "")
    graph_ref, separator, edge_id = relation_ref.partition(".edges.")
    if not separator:
        return None
    index = mapping(graph_indexes.get(graph_ref))
    edge = mapping(mapping(index.get("edges")).get(edge_id))
    if not edge:
        return None
    return graph_ref, edge, mapping(index.get("nodes"))


def incoming_endpoint(
    graph_index: Mapping[str, Any], *, target_id: str, relation: str
) -> Mapping[str, Any] | None:
    nodes = mapping(graph_index.get("nodes"))
    by_target_rel = graph_index.get("by_target_rel")
    if by_target_rel is not None:
        matched_edges = by_target_rel.get((target_id, relation))
        if not matched_edges or len(matched_edges) != 1:
            return None
        return mapping(nodes.get(str(matched_edges[0].get("source") or "")))
    matches = [
        mapping(nodes.get(str(edge.get("source") or "")))
        for edge in mapping(graph_index.get("edges")).values()
        if isinstance(edge, Mapping)
        and edge.get("relation") == relation
        and str(edge.get("target") or "") == target_id
    ]
    return matches[0] if len(matches) == 1 else None


def outgoing_endpoint(
    graph_index: Mapping[str, Any], *, source_id: str, relation: str
) -> Mapping[str, Any] | None:
    nodes = mapping(graph_index.get("nodes"))
    by_source_rel = graph_index.get("by_source_rel")
    if by_source_rel is not None:
        matched_edges = by_source_rel.get((source_id, relation))
        if not matched_edges or len(matched_edges) != 1:
            return None
        return mapping(nodes.get(str(matched_edges[0].get("target") or "")))
    matches = [
        mapping(nodes.get(str(edge.get("target") or "")))
        for edge in mapping(graph_index.get("edges")).values()
        if isinstance(edge, Mapping)
        and edge.get("relation") == relation
        and str(edge.get("source") or "") == source_id
    ]
    return matches[0] if len(matches) == 1 else None


def observed_plan_rows(properties: Mapping[str, Any], *, source: str) -> dict[str, Any]:
    measurement = plan_row_measurement(properties)
    value = measurement.get("effective_rows_total")
    if not isinstance(value, (int, float)):
        return missing_measurement("rows", "plan_actual_rows_not_observed")
    return {
        "value": float(value),
        "unit": "rows",
        "measurement_kind": "observed",
        "availability": "observed",
        "coverage_status": measurement.get("availability"),
        "source": source,
        "actual_rows_per_loop": measurement.get("actual_rows_per_loop"),
        "actual_loops": measurement.get("actual_loops"),
    }


def normalize_measurement(value: Any, *, unit: str) -> dict[str, Any]:
    source = mapping(value)
    numeric = measurement_value(source)
    if numeric is None:
        return {
            "value": None,
            "unit": source.get("unit") or unit,
            "measurement_kind": source.get("measurement_kind") or "observed",
            "availability": source.get("availability") or "missing",
            "coverage_status": source.get("coverage_status") or (
                "unsupported"
                if source.get("availability") == "unsupported"
                else "missing"
            ),
            **(
                {"reason_code": source.get("reason_code") or source.get("reason")}
                if source.get("reason_code") or source.get("reason")
                else {}
            ),
        }
    result = {
        "value": numeric,
        "unit": source.get("unit") or unit,
        "measurement_kind": source.get("measurement_kind") or "observed",
        "availability": "observed",
        "coverage_status": (
            "partial" if source.get("availability") == "partial" else "complete"
        ),
    }
    for name in ("source", "semantics", "boundary", "byte_semantics", "interpretation"):
        if source.get(name) is not None:
            result[name] = json_value(source.get(name))
    return result


def unobserved_measurement_status(
    measurements: list[Mapping[str, Any]],
) -> dict[str, Any]:
    availabilities = {
        str(item.get("availability") or "missing") for item in measurements
    }
    unsupported = bool(measurements) and availabilities == {"unsupported"}
    result: dict[str, Any] = {
        "availability": "unsupported" if unsupported else "missing",
        "coverage_status": "unsupported" if unsupported else "missing",
    }
    reason_codes = {
        str(item.get("reason_code"))
        for item in measurements
        if item.get("reason_code")
    }
    if len(reason_codes) == 1:
        result["reason"] = {"reason_code": next(iter(reason_codes))}
    return result


def missing_measurement(unit: str, reason_code: str) -> dict[str, Any]:
    return {
        "value": None,
        "unit": unit,
        "measurement_kind": "observed",
        "availability": "missing",
        "coverage_status": "missing",
        "reason_code": reason_code,
    }


def endpoint_label(endpoint: Mapping[str, Any]) -> str:
    worker = endpoint.get("worker")
    if isinstance(worker, str) and worker:
        return worker
    workers = endpoint.get("worker_ids")
    if isinstance(workers, list) and workers:
        return ",".join(sorted(str(item) for item in workers))
    role = endpoint.get("role")
    region = endpoint.get("region")
    if role == "regional_coordinator" and isinstance(region, str) and region:
        return f"{region}:regional_coordinator"
    if role == "gac":
        return "gac"
    for field in ("node_id", "region", "role"):
        value = endpoint.get(field)
        if isinstance(value, str) and value:
            return value
    return "unknown"


def positive_int(value: Any) -> int | None:
    value_type = type(value)
    if value_type is int:
        return value if value >= 0 else None
    if value is None or value_type is bool:
        return None
    if value_type is float:
        return int(value) if value >= 0 and value.is_integer() else None
    if value_type is str:
        stripped = value.strip()
        return int(stripped) if stripped.isdigit() else None
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, float) and value >= 0 and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def relation_descriptor(relation: Mapping[str, Any]) -> dict[str, Any]:
    semantics = mapping(relation.get("semantics"))
    return {
        "relation": relation.get("relation"),
        "family": semantics.get("family"),
        "scope_transition": semantics.get("scope_transition"),
        "evidence_kind": relation.get("evidence_kind"),
        "availability": relation.get("availability"),
    }


def mapping(value: Any) -> Mapping[str, Any]:
    if type(value) is dict:
        return value
    return value if isinstance(value, Mapping) else {}
