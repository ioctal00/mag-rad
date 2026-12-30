"""Operator-local resource evidence, never a host utilization or pressure score."""
from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from citracer.analysis.measurement_contract import with_measurement_definition
from citracer.core.model import json_value


IO_PROPERTIES = (
    "Shared I/O Read Time", "Shared I/O Write Time",
    "Local I/O Read Time", "Local I/O Write Time",
    "Temp I/O Read Time", "Temp I/O Write Time",
)
LEGACY_IO_PROPERTIES = ("I/O Read Time", "I/O Write Time")
BUFFER_PROPERTIES = tuple(
    f"{scope} {action} Blocks"
    for scope in ("Shared", "Local")
    for action in ("Hit", "Read", "Dirtied", "Written")
) + ("Temp Read Blocks", "Temp Written Blocks")
LOCAL_PROPERTIES = {
    "Sort Space Used": "KiB", "Peak Memory Usage": "KiB", "Disk Usage": "KiB",
    "Maximum Storage": "KiB", "Hash Batches": "batches",
    "Original Hash Batches": "batches", "HashAgg Batches": "batches",
    "Cache Hits": "lookups", "Cache Misses": "lookups",
    "Cache Evictions": "entries", "Cache Overflows": "lookups",
    "Heap Fetches": "fetches", "Exact Heap Blocks": "blocks",
    "Lossy Heap Blocks": "blocks", "Rows Removed by Filter": "rows_per_loop",
    "Rows Removed by Index Recheck": "rows_per_loop",
    "Citracer Exact Rows Removed by Filter": "rows",
    "Citracer Exact Rows Removed by Join Filter": "rows",
    "Citracer Exact Rows Removed by Index Recheck": "rows",
}


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def setting(settings: Mapping[str, Any], name: str) -> Any:
    record = mapping(settings.get(name))
    if record.get("capture_scope") != "target_backend":
        return None
    return record.get("value")


def setting_number(settings: Mapping[str, Any], name: str) -> float | None:
    try:
        raw = setting(settings, name)
        return None if isinstance(raw, bool) else number(float(raw))
    except (ValueError, TypeError, OverflowError):
        return None


def measurement(
    name: str, value: Any, unit: str, *, reason: str | None = None,
    sources: list[str], inclusive: bool = False, derived: bool = False,
) -> dict[str, Any]:
    value = number(value) if reason is None else None
    reason = reason or (None if value is not None else "missing_or_invalid_measurement")
    return with_measurement_definition(
        {
            "value": value, "unit": unit,
            "availability": "observed" if value is not None else "unavailable",
            "reason_code": reason, "sources": sources,
            "measurement_kind": "derived" if derived else "observed",
        },
        metric_definition_id=f"local_processing.{name}",
        scope_semantics="inclusive_operator_subtree" if inclusive else "individual_operator",
        aggregation_law="nonadditive_across_operators",
    )


def describe_operator(
    properties: Mapping[str, Any], settings: Mapping[str, Any], *,
    parallel_scope: bool = False, invalid_scope: bool = False,
) -> dict[str, Any]:
    """Use only settings attached to this statement, never a PID/global fallback."""
    p = properties
    loops = number(p.get("Actual Loops"))
    reason = (
        "ambiguous_plan_scope" if invalid_scope else
        "operator_not_executed" if loops == 0 else
        "execution_not_observed" if loops is None else None
    )
    values: dict[str, Any] = {}

    def add(key: str, unit: str, *, inclusive: bool = False, disabled: str | None = None):
        unavailable = reason
        if disabled and setting(settings, disabled) in ("off", False, "false", "0"):
            unavailable = unavailable or f"{disabled}_disabled"
        values[key] = measurement(
            key, p.get(key), unit, reason=unavailable,
            sources=[f"properties.{key}"], inclusive=inclusive,
        )

    for key in BUFFER_PROPERTIES:
        add(key, "blocks", inclusive=True, disabled="citracer.capture_buffers")
    for key in IO_PROPERTIES + tuple(k for k in LEGACY_IO_PROPERTIES if k in p):
        add(key, "milliseconds", inclusive=True, disabled="track_io_timing")
        if setting(settings, "citracer.capture_buffers") in ("off", False, "false", "0"):
            values[key].update(value=None, availability="unavailable",
                               reason_code=reason or "citracer.capture_buffers_disabled")
    for key, unit in LOCAL_PROPERTIES.items():
        if key in p:
            add(key, unit)

    derived: dict[str, Any] = {}

    def ratio(name: str, a: Any, b: Any, sources: list[str], why: str | None = None):
        a, b = number(a), number(b)
        why = reason or why
        if why is None and (a is None or b is None):
            why = "missing_operand_or_own_backend_budget"
        if why is None and b == 0:
            why = "zero_denominator"
        value = a / b if why is None else None
        derived[name] = measurement(
            name, value, "ratio", reason=why, sources=sources, derived=True,
        )

    def total(*keys: str):
        parts = [number(p.get(k)) for k in keys]
        return sum(parts) if all(v is not None for v in parts) else None

    buffers_off = (
        "citracer.capture_buffers_disabled"
        if setting(settings, "citracer.capture_buffers") in ("off", False, "false", "0")
        else None
    )
    ratio("shared_read_share", p.get("Shared Read Blocks"),
          total("Shared Read Blocks", "Shared Hit Blocks"),
          ["properties.Shared Read Blocks", "properties.Shared Hit Blocks"], buffers_off)
    derived["shared_read_share"]["scope_semantics"] = "inclusive_operator_subtree"
    block_size = setting_number(settings, "block_size")
    for action in ("Read", "Written"):
        key = f"Temp {action} Blocks"
        blocks = number(p.get(key))
        zero = blocks == 0
        known = zero or (blocks is not None and block_size is not None and block_size > 0)
        derived[f"temp_{action.lower()}_bytes"] = measurement(
            f"temp_{action.lower()}_bytes", 0 if zero else blocks * block_size if known else None, "bytes",
            reason=reason or buffers_off or (None if known else "missing_blocks_or_block_size"),
            sources=[f"properties.{key}"] + ([] if zero else ["effective_settings.block_size"]),
            inclusive=True, derived=True,
        )

    kind = p.get("Node Type")
    mem = setting_number(settings, "work_mem")
    unit = mapping(settings.get("work_mem")).get("unit")
    # GetConfigOption in the hook emits bare work_mem in its native kB unit.
    budget = mem * 1024 if mem is not None and unit in (None, "kB") and mem > 0 else None
    multiplier = setting_number(settings, "hash_mem_multiplier")
    hash_budget = (
        budget * multiplier
        if budget is not None and multiplier is not None and multiplier > 0 else None
    )
    budget_sources = ["effective_settings.work_mem"]
    guard = "parallel_memory_requires_participant_scope" if parallel_scope else None
    if kind == "Sort":
        mode = p.get("Sort Space Type")
        if mode in ("Memory", "Disk"):
            name = "sort_memory_to_budget" if mode == "Memory" else "sort_disk_to_memory_budget"
            size = number(p.get("Sort Space Used"))
            ratio(name, size * 1024 if size is not None else None, budget,
                  ["properties.Sort Space Used", *budget_sources], guard)
    if kind in ("Hash", "Memoize") or (
        kind == "Aggregate" and p.get("Strategy") in ("Hashed", "Mixed")
    ):
        size = number(p.get("Peak Memory Usage"))
        ratio("peak_memory_to_hash_budget", size * 1024 if size is not None else None,
              hash_budget, ["properties.Peak Memory Usage", *budget_sources,
                            "effective_settings.hash_mem_multiplier"], guard)
    if kind == "Hash":
        ratio("hash_batch_growth", p.get("Hash Batches"), p.get("Original Hash Batches"),
              ["properties.Hash Batches", "properties.Original Hash Batches"],
              "multiple_hash_builds_not_paired" if loops != 1 else None)
    if kind == "Memoize":
        ratio("memoize_miss_share", p.get("Cache Misses"), total("Cache Hits", "Cache Misses"),
              ["properties.Cache Misses", "properties.Cache Hits"])
    if kind == "Bitmap Heap Scan":
        ratio("bitmap_lossy_share", p.get("Lossy Heap Blocks"),
              total("Lossy Heap Blocks", "Exact Heap Blocks"),
              ["properties.Lossy Heap Blocks", "properties.Exact Heap Blocks"])
    return {
        "operator_type": kind, "actual_loops": p.get("Actual Loops"),
        "execution_status": reason or "executed", "measurements": values,
        "ratios_and_conversions": derived,
        "mechanism": {k: json_value(p[k]) for k in (
            "Strategy", "Sort Method", "Sort Space Type", "Storage", "Cache Mode",
            "Index Name", "Relation Name", "Filter", "Index Cond", "Recheck Cond",
        ) if k in p},
        "parallel_participant_evidence": json_value(p.get("Workers", [])),
    }


def build_local_processing_ledger(document: Mapping[str, Any]) -> dict[str, Any]:
    graph = mapping(document.get("operator_execution_graph"))
    nodes = {n["id"]: n for n in graph.get("nodes", []) if isinstance(n, Mapping)}
    scope = mapping(mapping(document.get("canonical_trace")).get("plan_scope_index"))
    plans = {p["plan_id"]: p for p in scope.get("plans", [])}
    identities = scope.get("operator_identities", [])
    identity_by_node = {i["operator_id"]: i for i in identities}
    children: dict[str, list[str]] = {}
    for edge in graph.get("edges", []):
        if edge.get("relation") == "plan_child":
            children.setdefault(edge["source"], []).append(edge["target"])
    parallel_operators: set[str] = set()
    for identity in identities:
        operator_id = identity["operator_id"]
        props = mapping(mapping(nodes.get(operator_id)).get("attributes")).get("properties", {})
        if props.get("Workers") or props.get("Parallel Aware"):
            parallel_operators.add(operator_id)
        if props.get("Node Type") not in ("Gather", "Gather Merge"):
            continue
        # Only descendants participate. A Sort above Gather runs in the leader.
        pending = list(children.get(operator_id, []))
        visited = set()
        while pending:
            child = pending.pop()
            if child in visited:
                continue
            visited.add(child)
            if identity_by_node.get(child, {}).get("plan_id") != identity["plan_id"]:
                continue
            parallel_operators.add(child)
            pending.extend(children.get(child, []))
    invalid_plans = set()
    for issue in scope.get("issues", []):
        invalid_plans.update(issue.get("plan_ids", []))
        for key in ("operator_node_id", "source", "target"):
            affected = identity_by_node.get(issue.get(key), {})
            if affected:
                invalid_plans.add(affected["plan_id"])
    records = []
    for identity in identities:
        plan = plans.get(identity["plan_id"], {})
        attrs = mapping(mapping(nodes.get(identity["operator_id"])).get("attributes"))
        owner = mapping(mapping(nodes.get(plan.get("owner_node_id"))).get("attributes"))
        settings = mapping(owner.get("effective_settings"))
        records.append({
            **identity, "owner_relation": plan.get("owner_relation"),
            "is_root": identity["operator_id"] == identity["root_operator_id"],
            "evidence_artifact_id": attrs.get("evidence_artifact_id"),
            "settings_snapshot_id": owner.get("settings_snapshot_id"),
            "effective_settings": json_value(settings),
            **describe_operator(
                mapping(attrs.get("properties")), settings,
                parallel_scope=identity["operator_id"] in parallel_operators,
                invalid_scope=identity["plan_id"] in invalid_plans,
            ),
        })
    return {
        "records": records,
        "aggregation": "none_inclusive_operator_counters_are_not_additive",
        "comparison": "requires_operator_alignment_use_trace_resource_diff",
        "budget_source": "exact_statement_owner_only_no_ambient_or_pid_fallback",
        "interpretation": (
            "Buffer reads are not necessarily physical disk reads. Temp space, cumulative "
            "temp traffic and I/O durations are distinct. Budget ratios are not memory "
            "deficits or CPU utilization. Memoize eviction is not disk spill."
        ),
    }
