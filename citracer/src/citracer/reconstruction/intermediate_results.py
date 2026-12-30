from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

from citracer.core.clock import interval_alignment
from citracer.core.data_volume import (
    CITUS_FETCH_BATCH_BYTE_SEMANTICS,
    fetch_batch_source,
)
from citracer.core.model import digest, json_value

CITUS_INTERMEDIATE_LIFECYCLE_SCHEMA_VERSION = (
    "citracer-citus-intermediate-lifecycle-v3"
)

_PRODUCER_CALL_RE = re.compile(
    r"worker_partition_query_result\s*\(\s*"
    r"'(?P<prefix>repartition_\d+_\d+)'",
    re.I,
)
_PRODUCER_PREFIX_RE = re.compile(r"^repartition_(?P<set>\d+)_(?P<source>\d+)$", re.I)
_RESULT_ID_RE = re.compile(
    r"\brepartition_(?P<set>\d+)_(?P<source>\d+)_(?P<destination>\d+)\b",
    re.I,
)
_FETCH_ENDPOINT_RE = re.compile(
    r"fetch_intermediate_results\s*\(.*?\]\s*::\s*text\s*\[\s*\]\s*,\s*"
    r"'(?P<host>[^']+)'\s*,\s*(?P<port>\d+)",
    re.I | re.S,
)
_PHYSICAL_RELATION_RE = re.compile(
    r'(?i)\b(?:from|join)\s+(?:(?:"?([a-z_][\w$]*)"?)\s*\.\s*)?'
    r'"?([a-z_][\w$]*_\d+)"?'
)


def build_citus_intermediate_lifecycle(
    node_payloads: Mapping[str, Mapping[str, Any]],
    selected_global_pids: Iterable[tuple[str, int]],
    clock_alignment: Mapping[str, Any],
) -> dict[str, Any]:
    """Aggregate Citus intermediate-result events without flattening them.

    Hook events may contain thousands of producer and fetch statements. The
    trace contract retains exact result identities and endpoints, but exposes
    them as result sets and target-local replica batches rather than as one
    visual node per SQL statement.
    """
    selected = {(str(region), int(global_pid)) for region, global_pid in selected_global_pids}
    endpoint_nodes = endpoint_node_index(node_payloads)

    producers: list[dict[str, Any]] = []
    for node_id, payload in sorted(node_payloads.items()):
        node = mapping(payload.get("node"))
        region = str(node.get("logical_region") or "")
        if str(node.get("node_role") or "") != "worker":
            continue
        for document in plan_documents(payload):
            if document.get("capture_role") != "citus_transfer":
                continue
            global_pid = integer(document.get("global_pid"))
            if global_pid is None or (region, global_pid) not in selected:
                continue
            query = document_query(document)
            match = _PRODUCER_CALL_RE.search(query)
            if not match:
                continue
            prefix = match.group("prefix")
            identity = _PRODUCER_PREFIX_RE.fullmatch(prefix)
            if not identity:
                continue
            relations = physical_relations(query)
            input_names = sorted({relation_family(value) for value in relations})
            producers.append(
                compact_mapping(
                    {
                        "event_ref": event_ref(node_id, document, query),
                        "region": region,
                        "node_id": node_id,
                        "node_role": node.get("node_role"),
                        "endpoint": node.get("database_endpoint"),
                        "backend_pid": string_or_none(document.get("pid")),
                        "global_pid": str(global_pid),
                        "result_prefix": prefix,
                        "result_set_id": f"repartition_{identity.group('set')}",
                        "source_partition_id": int(identity.group("source")),
                        "input_name": input_names[0] if len(input_names) == 1 else None,
                        "physical_relations": relations,
                        "timing": event_timing(document, node_id, clock_alignment),
                        "result_observation": producer_result_observation(document),
                        "evidence_kind": "observed",
                    }
                )
            )

    result_sets = aggregate_result_sets(producers)
    known_sets = {
        (str(record.get("region") or ""), str(record.get("result_set_id") or ""))
        for record in result_sets
    }

    fetches: list[dict[str, Any]] = []
    for node_id, payload in sorted(node_payloads.items()):
        node = mapping(payload.get("node"))
        region = str(node.get("logical_region") or "")
        target_endpoint = str(node.get("database_endpoint") or "")
        for document in plan_documents(payload):
            if document.get("capture_role") != "citus_transfer":
                continue
            query = document_query(document)
            if "fetch_intermediate_results" not in query.lower():
                continue
            fetch_event_ref = event_ref(node_id, document, query)
            fetch_call_id = f"fetch-call:{digest([node_id, fetch_event_ref])}"
            result_tokens = list(_RESULT_ID_RE.finditer(query))
            endpoint_match = _FETCH_ENDPOINT_RE.search(query)
            result_observation = fetch_result_observation(document)
            source_host = endpoint_match.group("host") if endpoint_match else None
            source_port = int(endpoint_match.group("port")) if endpoint_match else None
            source_node = endpoint_nodes.get(str(source_host or ""))
            for binding_index, token in enumerate(result_tokens):
                result_set_id = f"repartition_{token.group('set')}"
                if (region, result_set_id) not in known_sets:
                    continue
                fetches.append(
                    compact_mapping(
                        {
                            "event_ref": fetch_event_ref,
                            "fetch_call_id": fetch_call_id,
                            "binding_index": binding_index,
                            "transfer_batch_result_count": len(result_tokens),
                            "region": region,
                            "result_id": token.group(0),
                            "result_set_id": result_set_id,
                            "source_partition_id": int(token.group("source")),
                            "destination_partition_id": int(token.group("destination")),
                            "source_node_id": source_node.get("node_id") if source_node else None,
                            "source_endpoint": source_host,
                            "source_port": source_port,
                            "target_node_id": node_id,
                            "target_node_role": node.get("node_role"),
                            "target_endpoint": target_endpoint or None,
                            "target_backend_pid": string_or_none(document.get("pid")),
                            "timing": event_timing(document, node_id, clock_alignment),
                            "batch_bytes": result_observation.get("batch_bytes"),
                            "batch_byte_semantics": result_observation.get(
                                "byte_semantics"
                            ),
                            "batch_bytes_source": result_observation.get(
                                "batch_bytes_source"
                            ),
                            "observed_result_id_count": result_observation.get(
                                "result_id_count"
                            ),
                            "missing_result_file_count": result_observation.get(
                                "missing_result_file_count"
                            ),
                            "evidence_kind": "observed",
                        }
                    )
                )

    produced_fragments = build_produced_fragments(producers, fetches)
    transfer_attempts = build_transfer_attempts(fetches, produced_fragments)
    materialized_replicas = build_materialized_replicas(transfer_attempts)
    transfer_batches = aggregate_transfer_batches(fetches, result_sets)
    result_set_batches: dict[tuple[str, str], list[str]] = defaultdict(list)
    for batch in transfer_batches:
        region = str(batch.get("region") or "")
        batch_result_sets = batch.get("result_set_ids") or [
            batch.get("result_set_id")
        ]
        for result_set_id in batch_result_sets:
            if result_set_id:
                result_set_batches[(region, str(result_set_id))].append(
                    str(batch["transfer_batch_id"])
                )
    for result_set in result_sets:
        result_set["target_replica_batch_ids"] = sorted(
            result_set_batches[
                (
                    str(result_set.get("region") or ""),
                    str(result_set.get("result_set_id") or ""),
                )
            ]
        )

    lifecycle = {
        "schema_version": CITUS_INTERMEDIATE_LIFECYCLE_SCHEMA_VERSION,
        "result_set_count": len(result_sets),
        "producer_event_count": len(producers),
        "transfer_batch_count": len(transfer_batches),
        "target_replica_batch_count": len(transfer_batches),
        "fetch_call_count": len({str(item["fetch_call_id"]) for item in fetches}),
        "fetch_event_count": len({str(item["event_ref"]) for item in fetches}),
        "fragment_copy_attempt_count": len(transfer_attempts),
        "unique_fragment_copy_count": len(
            {
                (
                    str(item.get("result_id") or ""),
                    str(item.get("target_node_id") or ""),
                )
                for item in transfer_attempts
            }
        ),
        "retry_fragment_copy_count": sum(
            item.get("retry") is True for item in transfer_attempts
        ),
        "result_sets": result_sets,
        "produced_fragments": produced_fragments,
        "transfer_attempts": transfer_attempts,
        "materialized_replicas": materialized_replicas,
        "target_replica_batches": transfer_batches,
        "interpretation": {
            "producer": (
                "worker_partition_query_result identifies a source-local partitioned "
                "result prefix and its source shard statement"
            ),
            "target_replica": (
                "an observed fetch_intermediate_results call is one transfer batch; each "
                "result-id argument is retained as a separate fragment-copy attempt"
            ),
            "reader": (
                "consumer Function Scan evidence is attached later from exact "
                "read_intermediate_results arguments in the worker plan"
            ),
            "bytes": (
                "citracer_pg captures producer file bytes per partition and the scalar "
                "batch byte result returned by fetch_intermediate_results; a batched "
                "fetch does not expose per-fragment byte attribution"
            ),
        },
    }
    lifecycle["lifecycle_id"] = f"citus-intermediate-lifecycle:{digest(lifecycle)}"
    return json_value(lifecycle)


def build_produced_fragments(
    producers: Iterable[Mapping[str, Any]],
    fetches: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    producer_index = {
        (
            str(item.get("region") or ""),
            str(item.get("result_set_id") or ""),
            int(item.get("source_partition_id") or 0),
        ): item
        for item in producers
    }
    fragments: dict[str, dict[str, Any]] = {}
    for fetch in fetches:
        result_id = str(fetch.get("result_id") or "")
        if not result_id:
            continue
        key = (
            str(fetch.get("region") or ""),
            str(fetch.get("result_set_id") or ""),
            int(fetch.get("source_partition_id") or 0),
        )
        producer = producer_index.get(key)
        producer_partition = producer_partition_result(
            producer, int(fetch.get("destination_partition_id") or 0)
        )
        fragment_id = f"produced-fragment:{digest([key, result_id])}"
        fragments[fragment_id] = compact_mapping(
            {
                "produced_fragment_id": fragment_id,
                "result_id": result_id,
                "result_set_id": fetch.get("result_set_id"),
                "region": fetch.get("region"),
                "source_partition_id": fetch.get("source_partition_id"),
                "destination_partition_id": fetch.get("destination_partition_id"),
                "join_input_name": producer.get("input_name") if producer else None,
                "source_node_id": (
                    producer.get("node_id") if producer else fetch.get("source_node_id")
                ),
                "source_endpoint": fetch.get("source_endpoint"),
                "source_backend_pid": producer.get("backend_pid") if producer else None,
                "producer_event_ref": producer.get("event_ref") if producer else None,
                "producer_timing": producer.get("timing") if producer else None,
                "rows": observed_measurement(
                    producer_partition.get("rows_written"),
                    unit="rows",
                    semantics="citus_partition_file_rows",
                    unavailable_reason=(
                        "producer result row was not captured for this destination partition"
                    ),
                ),
                "bytes": observed_measurement(
                    producer_partition.get("bytes_written"),
                    unit="bytes",
                    semantics="citus_intermediate_file_bytes",
                    unavailable_reason=(
                        "Citus producer output did not expose bytes_written for this "
                        "destination partition"
                    ),
                    unavailable_reason_code="producer_bytes_not_exposed_by_citus_wrapper",
                ),
                "identity_basis": (
                    "exact_producer_prefix_and_fetch_result_id"
                    if producer
                    else "exact_fetch_result_id_without_producer_event"
                ),
                "evidence_kind": "linked" if producer else "observed",
                "evidence_refs": sorted(
                    {
                        str(value)
                        for value in (
                            producer.get("event_ref") if producer else None,
                            fetch.get("event_ref"),
                        )
                        if value
                    }
                ),
            }
        )
    return sorted(fragments.values(), key=lambda item: str(item["produced_fragment_id"]))


def build_transfer_attempts(
    fetches: Iterable[Mapping[str, Any]],
    fragments: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    fragment_ids = {
        (str(item.get("region") or ""), str(item.get("result_id") or "")): str(
            item.get("produced_fragment_id") or ""
        )
        for item in fragments
    }
    ordered_fetches = sorted(
        fetches,
        key=lambda item: (
            str(item.get("region") or ""),
            str(item.get("result_id") or ""),
            str(item.get("target_node_id") or ""),
            number(mapping(item.get("timing")).get("started_at_unix")) or 0.0,
            str(item.get("event_ref") or ""),
        ),
    )
    attempts = []
    attempt_ordinals: dict[tuple[str, str, str], int] = defaultdict(int)
    for fetch in ordered_fetches:
        result_id = str(fetch.get("result_id") or "")
        attempt_key = (
            str(fetch.get("region") or ""),
            result_id,
            str(fetch.get("target_node_id") or ""),
        )
        attempt_ordinals[attempt_key] += 1
        attempt_ordinal = attempt_ordinals[attempt_key]
        identity = [
            fetch.get("event_ref"),
            result_id,
            fetch.get("target_node_id"),
            fetch.get("target_backend_pid"),
        ]
        attempt_id = f"transfer-attempt:{digest(identity)}"
        timing = mapping(fetch.get("timing"))
        attempts.append(
            compact_mapping(
                {
                    "transfer_attempt_id": attempt_id,
                    "fragment_copy_attempt_id": attempt_id,
                    "fetch_call_id": fetch.get("fetch_call_id"),
                    "transfer_batch_result_count": fetch.get(
                        "transfer_batch_result_count"
                    ),
                    "binding_index": fetch.get("binding_index"),
                    "produced_fragment_id": fragment_ids.get(
                        (str(fetch.get("region") or ""), result_id)
                    ),
                    "result_id": result_id,
                    "result_set_id": fetch.get("result_set_id"),
                    "region": fetch.get("region"),
                    "source_partition_id": fetch.get("source_partition_id"),
                    "destination_partition_id": fetch.get("destination_partition_id"),
                    "source_node_id": fetch.get("source_node_id"),
                    "source_endpoint": fetch.get("source_endpoint"),
                    "source_port": fetch.get("source_port"),
                    "target_node_id": fetch.get("target_node_id"),
                    "target_endpoint": fetch.get("target_endpoint"),
                    "target_backend_pid": fetch.get("target_backend_pid"),
                    "attempt_ordinal_within_capture": attempt_ordinal,
                    "retry": attempt_ordinal > 1,
                    "retry_evidence": (
                        "repeated_fetch_for_same_result_and_target"
                        if attempt_ordinal > 1
                        else "none_observed"
                    ),
                    "timing": timing,
                    "status": (
                        "completed"
                        if timing.get("finished_at_unix") is not None
                        else "observed_without_completion_time"
                    ),
                    "bytes": {
                        "availability": "unavailable",
                        "reason": (
                            "fetch returns one exact byte count for the complete batch; "
                            "it cannot be assigned exactly to an individual fragment"
                        ),
                    },
                    "evidence_kind": "observed",
                    "evidence_refs": [fetch.get("event_ref")],
                }
            )
        )
    # Preserve capture chronology. The attempt ID is stable, but sorting by its
    # digest obscures retry order and makes the lifecycle harder to inspect.
    return attempts


def build_materialized_replicas(
    attempts: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for attempt in attempts:
        grouped[
            (
                str(attempt.get("region") or ""),
                str(attempt.get("result_id") or ""),
                str(attempt.get("target_node_id") or ""),
            )
        ].append(attempt)

    replicas = []
    for (region, result_id, target_node_id), items in sorted(grouped.items()):
        replica_id = f"materialized-replica:{digest([region, result_id, target_node_id])}"
        completed = [item for item in items if item.get("status") == "completed"]
        replicas.append(
            compact_mapping(
                {
                    "materialized_replica_id": replica_id,
                    "result_id": result_id,
                    "result_set_id": first_value(items, "result_set_id"),
                    "region": region,
                    "destination_partition_id": first_value(
                        items, "destination_partition_id"
                    ),
                    "target_node_id": target_node_id,
                    "target_endpoint": first_value(items, "target_endpoint"),
                    "transfer_attempt_ids": sorted(
                        str(item["transfer_attempt_id"]) for item in items
                    ),
                    "attempt_count": len(items),
                    "status": (
                        "available_after_observed_fetch"
                        if completed
                        else "fetch_observed_without_completion_time"
                    ),
                    "available_at_unix": max(
                        (
                            number(mapping(item.get("timing")).get("finished_at_unix"))
                            for item in completed
                        ),
                        default=None,
                    ),
                    "storage": {
                        "availability": "unavailable",
                        "reason": "capture does not distinguish memory and disk storage",
                    },
                    "bytes": {
                        "availability": "unavailable",
                        "reason": "fetch EXPLAIN does not expose bytes per replica",
                    },
                    "evidence_kind": "derived_from_observed_fetch",
                    "evidence_refs": sorted(
                        {
                            str(ref)
                            for item in items
                            for ref in item.get("evidence_refs", [])
                            if ref
                        }
                    ),
                }
            )
        )
    return replicas


def aggregate_result_sets(producers: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for producer in producers:
        grouped[
            (str(producer.get("region") or ""), str(producer.get("result_set_id") or ""))
        ].append(producer)

    result = []
    for (region, result_set_id), items in sorted(grouped.items()):
        input_names = sorted(
            {str(item["input_name"]) for item in items if item.get("input_name")}
        )
        input_name = input_names[0] if len(input_names) == 1 else None
        relations = sorted(
            {
                str(relation)
                for item in items
                for relation in item.get("physical_relations", [])
            }
        )
        record = {
            "result_set_id": result_set_id,
            "comparison_key": (
                f"region:{region or 'unknown'}/input:{input_name or 'unknown'}/"
                "intermediate-result-set"
            ),
            "region": region,
            "input_name": input_name,
            "input_name_candidates": input_names,
            "producer_event_count": len(items),
            "source_partition_ids": sorted(
                {int(item["source_partition_id"]) for item in items}
            ),
            "source_node_ids": sorted(
                {str(item["node_id"]) for item in items if item.get("node_id")}
            ),
            "physical_relations": relations,
            "producer_timing": summarize_event_timing(items),
            "produced_rows": sum_producer_measurement(items, "rows_written", "rows"),
            "produced_bytes": sum_producer_measurement(items, "bytes_written", "bytes"),
            "producer_result_coverage": producer_result_coverage(items),
            "evidence_kind": "observed",
            "evidence_refs": sorted(
                {str(item["event_ref"]) for item in items if item.get("event_ref")}
            ),
        }
        result.append(compact_mapping(record))
    return result


def aggregate_transfer_batches(
    fetches: Iterable[Mapping[str, Any]],
    result_sets: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    result_set_inputs = {
        (str(item.get("region") or ""), str(item.get("result_set_id") or "")): item.get(
            "input_name"
        )
        for item in result_sets
    }
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for fetch in fetches:
        fetch_call_id = str(fetch.get("fetch_call_id") or fetch.get("event_ref") or "")
        if fetch_call_id:
            grouped[fetch_call_id].append(fetch)

    result = []
    for fetch_call_id, items in sorted(grouped.items()):
        region = str(first_value(items, "region") or "")
        result_set_ids = sorted(
            {str(item.get("result_set_id") or "") for item in items}
        )
        result_set_id = result_set_ids[0] if len(result_set_ids) == 1 else None
        destinations = sorted(
            {int(item.get("destination_partition_id") or 0) for item in items}
        )
        destination = destinations[0] if len(destinations) == 1 else None
        target_node_id = str(first_value(items, "target_node_id") or "")
        input_name = result_set_inputs.get((region, str(result_set_id or "")))
        source_partitions = sorted(
            {int(item["source_partition_id"]) for item in items}
        )
        source_nodes = sorted(
            {str(item["source_node_id"]) for item in items if item.get("source_node_id")}
        )
        batch_id = f"transfer-batch:{digest([fetch_call_id])}"
        result_ids = sorted({str(item.get("result_id") or "") for item in items})
        result.append(
            compact_mapping(
                {
                    "transfer_batch_id": batch_id,
                    "fetch_call_id": fetch_call_id,
                    "comparison_key": (
                        f"region:{region or 'unknown'}/input:{input_name or 'unknown'}/"
                        f"destination:{destination if destination is not None else 'mixed'}/"
                        f"target:{target_node_id or 'unknown'}/call:{fetch_call_id}"
                    ),
                    "region": region,
                    "result_set_id": result_set_id,
                    "result_set_ids": result_set_ids,
                    "input_name": input_name,
                    "destination_partition_id": destination,
                    "destination_partition_ids": destinations,
                    "result_ids": result_ids,
                    "transfer_batch_result_count": len(items),
                    "source_partition_ids": source_partitions,
                    "source_fragment_count": len(source_partitions),
                    "source_node_ids": source_nodes,
                    "source_endpoints": sorted(
                        {
                            str(item["source_endpoint"])
                            for item in items
                            if item.get("source_endpoint")
                        }
                    ),
                    "target_node_id": target_node_id,
                    "target_node_role": first_value(items, "target_node_role"),
                    "target_endpoint": first_value(items, "target_endpoint"),
                    "fetch_call_count": 1,
                    "fetch_event_count": 1,
                    "fetch_timing": summarize_event_timing(items),
                    "target_replica": {
                        "availability": "complete",
                        "state": "target_local_copy_requested",
                        "identity_basis": "exact_fetch_intermediate_results_argument",
                        "evidence_kind": "observed",
                    },
                    "transfer_bytes": fetch_batch_bytes_measurement(items),
                    "evidence_kind": "observed",
                    "evidence_refs": sorted(
                        {str(item["event_ref"]) for item in items if item.get("event_ref")}
                    ),
                }
            )
        )
    return result


def summarize_event_timing(items: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    intervals = []
    count = 0
    for item in items:
        count += 1
        timing = mapping(item.get("timing"))
        start = number(timing.get("started_at_unix"))
        finish = number(timing.get("finished_at_unix"))
        if start is not None and finish is not None and finish >= start:
            intervals.append((start, finish))
    if not intervals:
        return {"availability": "unavailable", "event_count": count, "interval_count": 0}

    events = sorted(
        [event for start, finish in intervals for event in ((start, 1), (finish, -1))],
        key=lambda event: (event[0], event[1]),
    )
    active = 0
    peak = 0
    busy = 0.0
    previous: float | None = None
    for timestamp, delta in events:
        if previous is not None and timestamp > previous and active > 0:
            busy += timestamp - previous
        active += delta
        peak = max(peak, active)
        previous = timestamp
    start = min(value for value, _ in intervals)
    finish = max(value for _, value in intervals)
    work = sum(end - begin for begin, end in intervals)
    return {
        "availability": "complete" if len(intervals) == count else "partial",
        "event_count": count,
        "interval_count": len(intervals),
        "started_at_unix": start,
        "finished_at_unix": finish,
        "wall_span_ms": (finish - start) * 1000.0,
        "summed_execution_ms": work * 1000.0,
        "busy_span_ms": busy * 1000.0,
        "average_concurrency": work / busy if busy else 0.0,
        "peak_concurrency": peak,
    }


def event_timing(
    document: Mapping[str, Any],
    node_id: str,
    clock_alignment: Mapping[str, Any],
) -> dict[str, Any]:
    started = number(document.get("started_at_unix"))
    finished = number(document.get("completed_at_unix"))
    alignment = mapping(clock_alignment.get(node_id))
    interval = interval_alignment(started, finished, alignment)
    start_alignment = mapping(interval.get("start"))
    finish_alignment = mapping(interval.get("finish"))
    normalized_start = number(start_alignment.get("normalized_at_unix"))
    normalized_finish = number(finish_alignment.get("normalized_at_unix"))
    aligned = normalized_start is not None and normalized_finish is not None
    event_start = normalized_start if aligned else started
    event_finish = normalized_finish if aligned else finished
    if event_start is None or event_finish is None:
        return {
            "availability": "unavailable",
            "duration_ms": number(document.get("duration_ms")),
        }
    return compact_mapping(
        {
            "availability": "complete",
            "started_at_unix": event_start,
            "finished_at_unix": event_finish,
            "duration_ms": (event_finish - event_start) * 1000.0,
            "source": document.get("timing_source") or "postgres_executor_hook_interval",
            "clock_uncertainty_ms": number(interval.get("uncertainty_ms")),
            "clock_alignment_status": interval.get("status") if aligned else "unavailable",
            "clock_alignment_method": interval.get("method"),
        }
    )


def endpoint_node_index(
    node_payloads: Mapping[str, Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    result = {}
    for node_id, payload in node_payloads.items():
        node = mapping(payload.get("node"))
        endpoint = str(node.get("database_endpoint") or "")
        if endpoint:
            result[endpoint] = {**node, "node_id": str(node.get("node_id") or node_id)}
    return result


def plan_documents(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    documents = payload.get("plan_documents")
    if not isinstance(documents, list):
        return []
    return [item for item in documents if isinstance(item, Mapping)]


def document_query(document: Mapping[str, Any]) -> str:
    plan = mapping(document.get("plan"))
    query_text = plan.get("Query Text") or document.get("query_text")
    if query_text:
        return str(query_text)

    root = mapping(plan.get("Plan"))
    function_call = root.get("Function Call")
    if function_call:
        return str(function_call)
    return ""


def producer_result_observation(document: Mapping[str, Any]) -> dict[str, Any]:
    observation = mapping(document.get("result_observation"))
    if observation.get("kind") != "citus_partition_producer":
        return {}
    partitions = [
        dict(item)
        for item in observation.get("partitions", [])
        if isinstance(item, Mapping)
    ]
    return compact_mapping(
        {
            "kind": observation.get("kind"),
            "measurement_kind": observation.get("measurement_kind"),
            "byte_semantics": observation.get("byte_semantics"),
            "bytes_availability": observation.get("bytes_availability"),
            "output_row_count": integer(observation.get("output_row_count")),
            "dropped_partition_results": integer(
                observation.get("dropped_partition_results")
            ),
            "partitions": partitions,
        }
    )


def fetch_result_observation(document: Mapping[str, Any]) -> dict[str, Any]:
    observation = mapping(document.get("result_observation"))
    if observation.get("kind") != "citus_intermediate_fetch":
        return {}
    return compact_mapping(
        {
            "kind": observation.get("kind"),
            "measurement_kind": observation.get("measurement_kind"),
            "byte_semantics": observation.get("byte_semantics"),
            "output_row_count": integer(observation.get("output_row_count")),
            "batch_bytes": integer(observation.get("batch_bytes")),
            "batch_bytes_source": observation.get("batch_bytes_source"),
            "result_id_count": integer(observation.get("result_id_count")),
            "missing_result_file_count": integer(
                observation.get("missing_result_file_count")
            ),
        }
    )


def producer_partition_result(
    producer: Mapping[str, Any] | None,
    destination_partition_id: int,
) -> Mapping[str, Any]:
    observation = mapping(mapping(producer).get("result_observation"))
    for item in observation.get("partitions", []):
        if not isinstance(item, Mapping):
            continue
        if integer(item.get("partition_index")) == destination_partition_id:
            return item
    return {}


def observed_measurement(
    value: Any,
    *,
    unit: str,
    semantics: str,
    unavailable_reason: str,
    unavailable_reason_code: str | None = None,
) -> dict[str, Any]:
    observed = integer(value)
    if observed is None:
        result = {
            "availability": "unavailable",
            "reason": unavailable_reason,
            "unit": unit,
            "measurement_kind": "observed",
        }
        if unavailable_reason_code:
            result["reason_code"] = unavailable_reason_code
        return result
    return {
        "availability": "observed",
        "value": observed,
        "unit": unit,
        "measurement_kind": "observed",
        "semantics": semantics,
    }


def fetch_batch_bytes_measurement(
    items: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    items = list(items)
    value = first_value(items, "batch_bytes")
    semantics = str(
        first_value(items, "batch_byte_semantics")
        or CITUS_FETCH_BATCH_BYTE_SEMANTICS
    )
    source = fetch_batch_source(first_value(items, "batch_bytes_source"))
    measurement = observed_measurement(
        value,
        unit="bytes",
        semantics=semantics,
        unavailable_reason=(
            "citracer_pg did not capture a direct byte measurement for this "
            "fetch_intermediate_results batch"
        ),
        unavailable_reason_code="fetch_batch_bytes_not_captured",
    )
    if source is not None:
        measurement["source"] = source
    result_id_count = integer(first_value(items, "observed_result_id_count"))
    if result_id_count is not None:
        measurement["result_id_count"] = result_id_count
    missing_count = integer(first_value(items, "missing_result_file_count"))
    if missing_count is not None:
        measurement["missing_result_file_count"] = missing_count
    return measurement


def sum_producer_measurement(
    producers: Iterable[Mapping[str, Any]],
    field: str,
    unit: str,
) -> dict[str, Any]:
    values: list[int] = []
    observed_events = 0
    total_events = 0
    for producer in producers:
        total_events += 1
        observation = mapping(producer.get("result_observation"))
        partitions = [
            item
            for item in observation.get("partitions", [])
            if isinstance(item, Mapping)
        ]
        event_values = [integer(item.get(field)) for item in partitions]
        event_values = [value for value in event_values if value is not None]
        if event_values:
            observed_events += 1
            values.extend(event_values)
    if not values:
        reason = (
            "Citus producer output did not expose bytes_written"
            if field == "bytes_written"
            else "no producer result rows were captured"
        )
        return {
            "availability": "unavailable",
            "reason": reason,
            "reason_code": (
                "producer_bytes_not_exposed_by_citus_wrapper"
                if field == "bytes_written"
                else "producer_result_rows_not_captured"
            ),
            "unit": unit,
            "measurement_kind": "observed",
        }
    return {
        "availability": "observed" if observed_events == total_events else "partial",
        "value": sum(values),
        "unit": unit,
        "measurement_kind": "observed",
        "observed_producer_events": observed_events,
        "producer_event_count": total_events,
        "semantics": (
            "citus_partition_file_rows"
            if field == "rows_written"
            else "citus_intermediate_file_bytes"
        ),
    }


def producer_result_coverage(
    producers: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    items = list(producers)
    observed = [
        mapping(item.get("result_observation"))
        for item in items
        if mapping(item.get("result_observation")).get("partitions")
    ]
    dropped = sum(
        integer(item.get("dropped_partition_results")) or 0 for item in observed
    )
    return {
        "availability": (
            "complete" if len(observed) == len(items) and dropped == 0 else "partial"
        ),
        "producer_event_count": len(items),
        "producer_events_with_results": len(observed),
        "captured_partition_result_count": sum(
            len(item.get("partitions", [])) for item in observed
        ),
        "dropped_partition_result_count": dropped,
    }


def physical_relations(query: str) -> list[str]:
    return sorted(
        {
            ".".join(part for part in match.groups() if part)
            for match in _PHYSICAL_RELATION_RE.finditer(query)
        }
    )


def relation_family(relation: str) -> str:
    return re.sub(r"_\d+$", "", relation.rsplit(".", 1)[-1])


def event_ref(node_id: str, document: Mapping[str, Any], query: str) -> str:
    identity = [node_id, document.get("pid"), document.get("started_at_unix"), query]
    return f"citus-transfer-event:{digest(identity)}"


def first_value(items: Iterable[Mapping[str, Any]], key: str) -> Any:
    for item in items:
        if item.get(key) is not None:
            return item.get(key)
    return None


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def compact_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    return {
        str(key): json_value(item)
        for key, item in value.items()
        if item is not None and item != [] and item != {}
    }


def integer(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if result == result and abs(result) != float("inf") else None


def string_or_none(value: Any) -> str | None:
    return str(value) if value is not None and str(value) else None
