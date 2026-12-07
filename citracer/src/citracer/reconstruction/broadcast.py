"""Observed Citus COPY destinations, distinct from repartition fetch events."""
import re
from collections import defaultdict
from collections.abc import Mapping

from citracer.core.data_volume import (
    CITUS_BROADCAST_FILE_SOURCE,
    CITUS_BROADCAST_READ_OBSERVATION_KIND,
    CITUS_BROADCAST_READER_FILE_BYTE_SEMANTICS,
    CITUS_BROADCAST_READER_FILE_METRIC_ID,
    CITUS_BROADCAST_WORKER_COPY_BYTE_SUM_SEMANTICS,
    CITUS_BROADCAST_WORKER_COPY_METRIC_ID,
)
from citracer.core.model import digest
from citracer.reconstruction.distributed_stages import plan_descendants, parse_byte_size

_READER_SITES = {
    "worker_execution": "worker",
    "coordinator_task_execution": "regional_coordinator",
}


def broadcast_evidence(graph):
    nodes = {n["id"]: n for n in graph.get("nodes", [])}
    outgoing = defaultdict(list)
    owner = {}
    for edge in graph.get("edges", []):
        outgoing[edge["source"]].append(edge)
    # Edges need not be ordered parent before child.
    for edge in graph.get("edges", []):
        if edge.get("relation") == "regional_plan":
            for node_id in plan_descendants([edge["target"]], outgoing):
                owner[node_id] = edge["source"]
    sources = []
    for node_id, execution_id in sorted(owner.items()):
        attrs = nodes[node_id].get("attributes", {})
        props = attrs.get("properties", {})
        subplans = props.get("Distributed Query", {}).get("Subplans", [])
        execution = nodes[execution_id].get("attributes", {})
        for ordinal, subplan in enumerate(subplans):
            if not isinstance(subplan, Mapping):
                continue
            destination = str(subplan.get("Result destination") or "")
            match = re.fullmatch(r"Send to (\d+) nodes(?:, write locally)?", destination)
            if not match or int(match[1]) == 0:
                continue
            size = parse_byte_size(str(subplan.get("Intermediate Data Size") or ""))
            sources.append({"id": f"broadcast-result:{digest([execution_id, node_id, ordinal])}",
                "kind": "broadcast_result", "attributes": {
                    "region": execution.get("region"), "global_pid": execution.get("global_pid"),
                    "regional_execution_id": execution_id, "subplan_ordinal": ordinal,
                    "reported_destination": destination, "reported_remote_node_count": int(match[1]),
                    "materialized_bytes_per_destination": {"value": size, "unit": "bytes",
                        "availability": "observed" if size is not None else "unavailable",
                        "source": "citus_explain_intermediate_data_size"},
                    "network_bytes": {"value": None, "availability": "unavailable",
                        "reason_code": "copy_transport_not_instrumented"},
                    "result_id_availability": "unavailable",
                    "evidence_refs": [execution_id, node_id],
                }})
    readers = []
    candidates = []
    for execution_id, execution in nodes.items():
        site = _READER_SITES.get(execution.get("kind"))
        if site is None:
            continue
        attrs = execution.get("attributes", {})
        if not attrs.get("region") or not attrs.get("global_pid"):
            continue
        relevant = [s for s in sources if s["attributes"]["region"] == attrs.get("region")
                    and s["attributes"]["global_pid"] == attrs.get("global_pid")]
        if not relevant:
            continue
        roots = [e["target"] for e in outgoing[execution_id]
                 if e.get("relation") in {"actual_worker_plan", "coordinator_task_plan"}]
        for node_id in plan_descendants(roots, outgoing):
            props = nodes[node_id].get("attributes", {}).get("properties", {})
            if props.get("Node Type") != "Function Scan":
                continue
            call = str(props.get("Function Call") or "")
            match = re.match(r"(?:[\w]+\.)?read_intermediate_result\s*\(\s*'([^']+)'", call, re.I)
            if not match:
                continue
            host = attrs.get("worker_host") or attrs.get("coordinator_host")
            reader_id = f"broadcast-reader:{digest([execution_id, node_id])}"
            readers.append({"id": reader_id, "kind": "broadcast_reader", "attributes": {
                "result_id": match[1], "region": attrs.get("region"),
                "global_pid": attrs.get("global_pid"),
                "execution_node_id": execution_id, "reader_operator_node_id": node_id,
                "host": host,
                "reader_site": site,
                "target_copy_id": "broadcast-copy:" + digest([
                    attrs.get("region"), attrs.get("global_pid"), host, match[1]]),
                "materialized_file_bytes": reader_file_measurement(
                    attrs.get("result_observation"), match[1]),
                "evidence_refs": [execution_id, node_id],
                "producer_binding_status": "unresolved_missing_subplan_result_id",
            }})
            candidates.extend((s["id"], reader_id) for s in relevant)
    return sources + readers, candidates


def reader_file_measurement(observation, result_id):
    """Exact target-local file size for one broadcast result ID, or missing.

    Old captures have no ``citus_broadcast_read`` observation: the value is
    missing, never zero. The EXPLAIN destination size is not substituted.
    """
    measurement = {
        "value": None,
        "unit": "bytes",
        "measurement_kind": "observed",
        "availability": "missing",
        "source": None,
        "reason_code": "broadcast_read_observation_not_captured",
        "semantics": CITUS_BROADCAST_READER_FILE_BYTE_SEMANTICS,
        "metric_definition_id": CITUS_BROADCAST_READER_FILE_METRIC_ID,
        "formula_version": "v1",
        "scope_semantics": "one_reader_statement_one_target_local_result_file",
        "payload_semantics": CITUS_BROADCAST_READER_FILE_BYTE_SEMANTICS,
    }
    if not isinstance(observation, Mapping) or (
        observation.get("kind") != CITUS_BROADCAST_READ_OBSERVATION_KIND
        or observation.get("byte_semantics") != CITUS_BROADCAST_READER_FILE_BYTE_SEMANTICS
    ):
        return measurement
    entries = [item for item in observation.get("results") or []
               if isinstance(item, Mapping) and item.get("result_id") == result_id]
    if not entries:
        measurement["reason_code"] = "result_id_not_in_broadcast_read_observation"
        return measurement
    value = entries[0].get("file_bytes")
    if type(value) is int and value >= 0:
        measurement.update(value=value, availability="observed", reason_code=None,
                           source=observation.get("bytes_source") or CITUS_BROADCAST_FILE_SOURCE)
        return measurement
    measurement["reason_code"] = str(observation.get("reason_code") or "result_file_missing")
    return measurement


def broadcast_copy_summary(nodes):
    """Sum exact broadcast file bytes once per worker copy.

    A copy is one (region, global PID, worker host, result ID) file. Several
    task statements on the same worker read the same file, so readers are
    de-duplicated before summing. Coordinator-local readers ("write locally")
    are not coordinator-to-worker exchange and are counted separately.
    """
    expected = sum(int(node["attributes"].get("reported_remote_node_count") or 0)
                   for node in nodes if node.get("kind") == "broadcast_result")
    copies = {}
    coordinator_copies = set()
    for node in nodes:
        if node.get("kind") != "broadcast_reader":
            continue
        attrs = node["attributes"]
        if attrs.get("reader_site") != "worker":
            coordinator_copies.add(attrs.get("target_copy_id"))
            continue
        copies.setdefault(attrs.get("target_copy_id"), []).append(
            attrs.get("materialized_file_bytes") or {})
    values = []
    for measurements in copies.values():
        observed = {m.get("value") for m in measurements if m.get("availability") == "observed"}
        values.append(next(iter(observed)) if len(observed) == 1 else None)
    observed_values = [value for value in values if value is not None]
    if not copies:
        availability = "not_applicable"
        total = None
    elif not observed_values:
        availability = "missing"
        total = None
    elif len(observed_values) < len(values) or len(copies) < expected:
        availability = "partial"
        total = None
    else:
        availability = "observed"
        total = sum(observed_values)
    return {
        "broadcast_expected_worker_copy_count": expected,
        "broadcast_worker_copy_count": len(copies),
        "broadcast_worker_copy_bytes_observed_count": len(observed_values),
        "broadcast_coordinator_local_copy_count": len(coordinator_copies),
        "broadcast_worker_copy_bytes": total,
        "broadcast_worker_copy_bytes_observed_lower_bound": (
            sum(observed_values) if availability == "partial" else None),
        "broadcast_worker_copy_bytes_availability": availability,
        "broadcast_worker_copy_bytes_definition": {
            "metric_definition_id": CITUS_BROADCAST_WORKER_COPY_METRIC_ID,
            "formula_version": "v1",
            "unit": "bytes",
            "scope_semantics": "one_value_per_region_gpid_worker_result_id_copy",
            "payload_semantics": CITUS_BROADCAST_WORKER_COPY_BYTE_SUM_SEMANTICS,
            "aggregation_law": "additive_across_deduplicated_worker_copies",
            "not_comparable_with": [
                "citus_fetch_batch_materialized_bytes",
                "citus_tuple_data_received_result_field",
                "postgres_stream_including_tls_framing",
                "citus_explain_intermediate_data_size",
            ],
        },
    }
