"""Trace IR: read-only relational projections, not a pressure classifier."""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

from citracer.analysis.boundary_accounting import build_typed_boundary_ledger
from citracer.analysis.local_processing import build_local_processing_ledger
from citracer.core.model import TraceContractError
from citracer.core.plan_rows import plan_row_measurement
from citracer.analysis.trace_ir_schema import TABLE_COLUMNS, validate_tables, write_dictionary
from citracer.analysis.trace_terminology import endpoint, flow_kind, node_role

SCHEMA = "citracer-tir-v1"
BASE_SCANS = {"Seq Scan", "Index Scan", "Index Only Scan", "Bitmap Heap Scan",
              "Tid Scan", "Tid Range Scan", "Sample Scan"}
ROOT_METRICS = {"temp_written_blocks": "Temp Written Blocks",
                "temp_read_blocks": "Temp Read Blocks",
                "shared_read_blocks": "Shared Read Blocks",
                "shared_hit_blocks": "Shared Hit Blocks"}
TABLES = tuple(TABLE_COLUMNS)


def number(value):
    return (value if isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= 0 else None)


def ratio(a, b):
    a, b = number(a), number(b)
    return a / b if a is not None and b is not None and b > 0 else None


def strict_sum(values):
    values = list(values)
    return sum(values) if values and all(number(v) is not None for v in values) else None


def rows(props):
    has_exact = (
        number(props.get("Citracer Exact Rows")) is not None
        and (
            number(props.get("Citracer Exact Loops")) is not None
            or number(props.get("Actual Loops")) is not None
        )
    )
    has_explain = (
        number(props.get("Actual Rows")) is not None
        and number(props.get("Actual Loops")) is not None
    )
    if not (has_exact or has_explain):
        return None
    m = plan_row_measurement(props)
    return (number(m["effective_rows_total"])
            if m["availability"] == "complete" else None)


def distribution(values):
    """Population summary of observed entities, no sampling or fitted law."""
    values = list(values)
    total = strict_sum(values)
    result = {"n": len(values), "known_n": sum(number(v) is not None for v in values),
              "total": total, "max_share": None, "isf": None, "reason": None}
    if total is None:
        result["reason"] = "missing_members_or_measurements"
    elif total == 0:
        result["reason"] = "zero_total"
    else:
        result["max_share"] = max(values) / total
        if len(values) < 2:
            result["reason"] = "single_observed_member"
        else:
            result["isf"] = (len(values) * max(values) / total - 1) / (len(values) - 1)
    return result


def empirical_percentiles(values):
    """Inverse empirical CDF (nearest rank), with missing observations explicit."""
    values = list(values)
    known = sorted(v for v in values if number(v) is not None)
    result = {"n": len(values), "known_n": len(known), "missing_n": len(values) - len(known),
              "method": "empirical_inverse_cdf", "minimum": known[0] if known else None,
              "maximum": known[-1] if known else None,
              "coverage": "complete_observed_population" if known and len(known) == len(values)
                          else "partial_observed_population" if known else "unavailable"}
    for p in (50, 95, 99):
        result[f"p{p}"] = known[(p * len(known) + 99) // 100 - 1] if known else None
    return result


def percentile_tables(tables):
    """Never pool task payload, SQL duration and worker totals as one population."""
    result = []
    for table, population, id_key, metrics in (
        ("tasks", "observed_tasks", "task_id", {
            "base_rows": "row_emissions", "temp_written_blocks": "blocks",
            "statement_duration_ms": "ms"}),
        ("statements", "observed_worker_statements", "plan_id", {
            "base_rows": "row_emissions", "intermediate_read_rows": "row_emissions",
            "temp_written_blocks": "blocks", "shared_read_blocks": "blocks", "duration_ms": "ms"}),
    ):
        members = [r for r in tables[table] if (
            r.get("coordinator_id") and r.get("phase_id") or r.get("group_id"))
            and (table != "statements" or r["layer"] == "worker")]
        for metric, unit in metrics.items():
            groups = defaultdict(list)
            for r in members:
                timing = (r.get("statement_timing_source" if table == "tasks" else "timing_source")
                          if unit == "ms" else None)
                key = (r.get("coordinator_id"), r.get("phase_id"), r.get("group_id"),
                       r.get("input_kind"), timing)
                groups[key].append(r)
            for key, rs in sorted(groups.items(), key=lambda kv: str(kv[0])):
                values = [r.get(metric) if unit != "ms" or key[4] else None for r in rs]
                result.append({"coordinator_id": key[0], "phase_id": key[1], "group_id": key[2],
                    "input_kind": key[3], "timing_source": key[4], "population": population,
                    "metric": metric, "unit": unit, "member_ids": [r[id_key] for r in rs],
                    **empirical_percentiles(values)})
    return result


def read_trace(path):
    raw = Path(path).read_bytes()
    return json.loads(gzip.decompress(raw) if str(path).endswith(".gz") else raw)


def build_tir(document: dict) -> dict[str, list[dict]]:
    graph = document.get("operator_execution_graph", {})
    nodes = {n["id"]: n for n in graph.get("nodes", [])}
    edges = graph.get("edges", [])
    scope = document.get("canonical_trace", {}).get("plan_scope_index", {})
    plans = scope.get("plans", [])
    if not nodes or not plans:
        raise TraceContractError("TIR requires operator graph and canonical plan scopes")
    if len(nodes) != len(graph["nodes"]):
        raise TraceContractError("duplicate operator-graph node identity")
    for e in edges:
        if e["source"] not in nodes or e["target"] not in nodes:
            raise TraceContractError("dangling operator-graph edge")
    tables = {name: [] for name in TABLES}
    for graph_name in ("operator_execution_graph", "intermediate_result_graph"):
        for node in document.get(graph_name, {}).get("nodes", []):
            tables["entities"].append({"graph": graph_name, **node})
    out, inc = defaultdict(list), defaultdict(list)
    for e in edges:
        out[(e["source"], e["relation"])].append(e)
        inc[(e["target"], e["relation"])].append(e)
        tables["relations"].append({"graph": "operator_execution_graph", **e})
    def attrs(n):
        return nodes.get(n, {}).get("attributes", {})
    def targets(n, rel):
        return [e["target"] for e in out[(n, rel)]]

    identities = {i["operator_id"]: i for i in scope.get("operator_identities", [])}
    plan_by_root = {p["root_operator_id"]: p for p in plans}
    if len({p["plan_id"] for p in plans}) != len(plans):
        raise TraceContractError("duplicate plan identity")
    for e in edges:
        if e["relation"] == "plan_child":
            a, b = identities.get(e["source"]), identities.get(e["target"])
            if not a or not b or a["plan_id"] != b["plan_id"]:
                raise TraceContractError("plan_child crosses plan scope")
    invalid_plans = {p for i in scope.get("issues", []) for p in i.get("plan_ids", [])}
    for issue in scope.get("issues", []):
        tables["issues"].append({"source": "plan_scope", "detail": issue})
    for issue in graph.get("issues", []):
        tables["issues"].append({"source": "operator_graph", "detail": issue})

    local = build_local_processing_ledger(document)
    local_by_id = {r["operator_id"]: r for r in local["records"]}
    operators_by_plan = defaultdict(list)
    for oid, ident in identities.items():
        p = attrs(oid).get("properties", {})
        operators_by_plan[ident["plan_id"]].append(oid)
        tables["operators"].append({**ident, "operator_type": p.get("Node Type"),
            "output_rows": rows(p), "properties": p,
            "evidence_artifact_id": attrs(oid).get("evidence_artifact_id")})
        record = local_by_id.get(oid, {})
        for category in ("measurements", "ratios_and_conversions"):
            for name, m in record.get(category, {}).items():
                tables["measurements"].append({**ident, "metric": name,
                    "category": category, **m})

    # Preserve bindings, including bounded groups, without assigning shared work twice.
    task_scope = {}
    for task in (n for n in nodes.values() if n["kind"] == "citus_task"):
        parents = inc[(task["id"], "citus_task")]
        scopes = {(identities[e["source"]]["statement_id"],
                   identities[e["source"]]["plan_id"]) for e in parents
                  if e["source"] in identities}
        if len(scopes) == 1:
            task_scope[task["id"]] = next(iter(scopes))
        a = task["attributes"]
        owner, phase = task_scope.get(task["id"], (None, None))
        tables["tasks"].append({"task_id": task["id"], "coordinator_id": owner,
            "phase_id": phase, "region": a.get("region"),
            "worker": a.get("worker_endpoint"), "execution_site": node_role(a.get("execution_site")),
            "query_text": a.get("query_text"), "shard_id": a.get("shard_id") or None,
            "inferred_shard_ids_unverified": a.get("inferred_shard_ids"),
            "payload_bytes": a.get("result_payload_bytes", {}).get("value"),
            "payload_measurement": a.get("result_payload_bytes"),
            "observed_worker_execution_ids": targets(task["id"], "actual_worker_execution"),
            "attempt_history": "unavailable"})
    for e in edges:
        rel = e["relation"]
        if rel == "actual_worker_execution":
            owner, phase = task_scope.get(e["source"], (None, None))
            tables["bindings"].append({"execution_id": e["target"], "task_id": e["source"],
                "coordinator_id": owner, "phase_id": phase,
                "group_id": None, "binding": rel, "evidence": e.get("attributes", {})})
        elif rel == "repartition_stage_worker_execution":
            plan = plan_by_root.get(e["source"], {})
            tables["bindings"].append({"execution_id": e["target"], "task_id": None,
                "coordinator_id": e.get("attributes", {}).get("regional_execution_id"),
                "phase_id": plan.get("plan_id"), "group_id": None,
                "binding": rel, "evidence": e.get("attributes", {})})
        elif rel == "group_scoped_worker_execution":
            tables["bindings"].append({"execution_id": e["target"], "task_id": None,
                "coordinator_id": None, "phase_id": None, "group_id": e["source"],
                "binding": rel, "evidence": e.get("attributes", {})})
    bindings = defaultdict(list)
    for b in tables["bindings"]:
        bindings[b["execution_id"]].append(b)

    for plan in sorted(plans, key=lambda p: p["plan_id"]):
        owner, root = plan["owner_node_id"], plan["root_operator_id"]
        a, p = attrs(owner), attrs(root).get("properties", {})
        local_root = local_by_id.get(root, {})
        relation = plan["owner_relation"]
        layer = {"gac_plan": "gac", "regional_plan": "coordinator",
                 "actual_worker_plan": "worker", "coordinator_task_plan": "coordinator_task",
                 "citus_internal_stage_plan": "coordinator_stage"}.get(relation, "unknown")
        ids = operators_by_plan[plan["plan_id"]]
        base_ids = [i for i in ids if attrs(i).get("properties", {}).get("Node Type") in BASE_SCANS]
        intermediate_ids = [i for i in ids if attrs(i).get("properties", {}).get("Function Name")
                            in {"read_intermediate_result", "read_intermediate_results"}]
        input_kind = ("base_and_intermediate" if base_ids and intermediate_ids else
                      "base_relation" if base_ids else
                      "intermediate_result" if intermediate_ids else "other")
        work = strict_sum(rows(attrs(i).get("properties", {})) for i in base_ids) if base_ids else 0
        if plan["plan_id"] in invalid_plans:
            work = None
        bs = bindings[owner]
        scopes = {(b["coordinator_id"], b["phase_id"], b["group_id"]) for b in bs}
        coordinator, phase, group = next(iter(scopes)) if len(scopes) == 1 else (None, None, None)
        status = ("group_scoped" if group else "attributed" if coordinator and phase
                  else "unresolved") if layer == "worker" else "own_plan"
        s = {**plan, "layer": layer, "region": a.get("region"),
            "worker": a.get("worker_host") or a.get("worker_endpoint"),
            "worker_endpoint": a.get("worker_endpoint"),
            "coordinator_id": coordinator, "phase_id": phase, "group_id": group,
            "attribution": status, "root_type": p.get("Node Type"),
            "operator_types": sorted({attrs(i).get("properties", {}).get("Node Type", "unknown") for i in ids}),
            "output_rows": rows(p), "base_rows": work,
            "base_rows_status": "structurally_absent" if not base_ids else
                                "observed" if work is not None else "unknown",
            "base_operator_ids": base_ids, "duration_ms": number(a.get("duration_ms")),
            "input_kind": input_kind, "intermediate_operator_ids": intermediate_ids,
            "intermediate_read_rows": (strict_sum(rows(attrs(i).get("properties", {}))
                                        for i in intermediate_ids) if intermediate_ids else 0),
            "timing_source": a.get("timing_source"),
            "backend_lineage_id": a.get("backend_lineage_id"),
            "backend_statement_sequence": a.get("backend_statement_sequence"),
            "parent_backend_statement_sequence": a.get("parent_backend_statement_sequence"),
            "query_text": a.get("query_text") or a.get("source_remote_sql"),
            "settings_snapshot_id": a.get("settings_snapshot_id"),
            "phase_role_evidence": attrs(root).get("citus_stage_role"),
            "root_resource_scope": "inclusive_local_plan_subtree_not_exclusive_cpu"}
        for key, name in ROOT_METRICS.items():
            m = local_root.get("measurements", {}).get(name, {})
            s[key] = m.get("value")
            s[key + "_status"] = m.get("reason_code") or m.get("availability", "unavailable")
        s["temp_written_bytes"] = local_root.get("ratios_and_conversions", {}).get("temp_written_bytes", {}).get("value")
        s["shared_read_share"] = ratio(s["shared_read_blocks"],
            strict_sum([s["shared_read_blocks"], s["shared_hit_blocks"]]))
        tables["statements"].append(s)
        for name, setting in a.get("effective_settings", {}).items():
            tables["settings"].append({"plan_id": plan["plan_id"], "statement_id": owner,
                "name": name, "setting": setting})
        timing = a.get("executor_timing") or {}
        for segment in timing.get("segments", []):
            tables["intervals"].append({"plan_id": plan["plan_id"], "statement_id": owner,
                "clock": timing.get("clock"), "clock_boot_id": timing.get("clock_boot_id"),
                "clock_namespace": timing.get("clock_namespace"),
                "complete": timing.get("complete"), "source": timing.get("source"), **segment})
        if layer == "gac":
            tables["gac"].append(s.copy())
        elif layer == "coordinator":
            tables["coordinators"].append({**s, "coordinator_id": owner,
                "planned_task_count": a.get("planned_task_count"),
                "fdw_path_count": len(inc[(owner, "dispatches_to")])})

    for s in tables["statements"]:
        if s["layer"] in {"coordinator", "coordinator_stage", "coordinator_task"}:
            tables["scopes"].append({"scope_id": s["plan_id"], "owner_id": s["owner_node_id"],
                "layer": s["layer"], "root_type": s["root_type"],
                "role_evidence": s["phase_role_evidence"],
                "scope_meaning": "captured_plan_scope_not_complete_temporal_phase"})
    statements_by_owner = defaultdict(list)
    for s in tables["statements"]:
        statements_by_owner[s["owner_node_id"]].append(s)
    for t in tables["tasks"]:
        executions = t["observed_worker_execution_ids"]
        ss = statements_by_owner[executions[0]] if len(executions) == 1 else []
        unique = (len(ss) == 1 and len({b["task_id"] for b in bindings[executions[0]]
                                      if b["task_id"]}) == 1 and ss[0]["attribution"] == "attributed"
                  and ss[0]["coordinator_id"] == t["coordinator_id"]
                  and ss[0]["phase_id"] == t["phase_id"])
        t["measurement_binding"] = "unique_worker_statement" if unique else "not_uniquely_measured"
        t["base_rows"] = ss[0]["base_rows"] if unique else None
        t["temp_written_blocks"] = ss[0]["temp_written_blocks"] if unique else None
        t["input_kind"] = ss[0]["input_kind"] if unique else "unknown"
        t["statement_duration_ms"] = ss[0]["duration_ms"] if unique else None
        t["statement_timing_source"] = ss[0]["timing_source"] if unique else None
    for c in tables["coordinators"]:
        ts = [t for t in tables["tasks"] if t["phase_id"] == c["plan_id"]]
        remote = [t for t in ts if t["execution_site"] == "worker"]
        c["captured_task_count"] = len(ts)
        c["remote_task_count"] = len(remote)
        c["remote_tasks_with_unique_statement"] = sum(
            t["measurement_binding"] == "unique_worker_statement" for t in remote)
        c["task_plan_coverage"] = ("matched_observed_remote_tasks" if remote and
            c["remote_tasks_with_unique_statement"] == len(remote) else
            "no_remote_task_boundary" if not remote else "partial_or_group_scoped")
        execution_ids = [t["observed_worker_execution_ids"][0] for t in remote
                         if t["measurement_binding"] == "unique_worker_statement"]
        direct_complete = (bool(remote) and len(remote) == len(ts) == c["planned_task_count"]
                           and len(set(execution_ids)) == len(remote))
        c["worker_base_rows"] = (strict_sum(t["base_rows"] for t in remote)
                                 if direct_complete else None)
        c["worker_base_rows_scope"] = ("complete_direct_remote_tasks" if direct_complete else
                                       "not_a_complete_direct_remote_task_scope")

    boundaries = build_typed_boundary_ledger(document)
    for b in boundaries["records"]:
        tables["transfers"].append({"boundary_id": b["boundary_record_id"],
            "kind": flow_kind(b["boundary_kind"]), "region": b.get("region"),
            "coordinator_id": b.get("coordinator_execution_id"),
            "source": endpoint(b["source"]), "target": endpoint(b["target"]), "locality": b.get("locality"),
            "rows": b.get("dimensions", {}).get("rows", {}).get("value"),
            "bytes": b.get("dimensions", {}).get("bytes", {}).get("value"),
            "measurements": b.get("dimensions"), "provenance": b})
    for graph_name in ("intermediate_result_graph",):
        for e in document.get(graph_name, {}).get("edges", []):
            tables["relations"].append({"graph": graph_name, **e})
    coord_by_id = {r["coordinator_id"]: r for r in tables["coordinators"]}
    for node in sorted(nodes.values(), key=lambda n: n["id"]):
        if node["kind"] != "fdw_dispatch":
            continue
        a = node["attributes"]
        owners = targets(node["id"], "dispatches_to")
        owner = owners[0] if len(owners) == 1 else None
        owner_coords = [coord_by_id[o] for o in owners if o in coord_by_id]
        exclusive_rescan = (
            len(owners) > 1
            and len(owner_coords) == len(owners)
            and all(c.get("fdw_path_count") == 1 for c in owner_coords)
        )
        c = coord_by_id.get(owner, {})
        # Bytes belong to the branch, never to all branches of the same region.
        m = a.get("region_to_gac_payload_bytes", {})
        scan_ids = [e["source"] for e in inc[(node["id"], "fdw_dispatch")]]
        if owner is not None:
            attribution = "attributed"
            shared_by_paths = c.get("fdw_path_count")
            coord_output_rows = c.get("output_rows")
            worker_base_rows = c.get("worker_base_rows") if shared_by_paths == 1 else None
            worker_base_rows_scope = c.get("worker_base_rows_scope")
        elif exclusive_rescan:
            attribution = "attributed"
            shared_by_paths = 1
            coord_output_rows = strict_sum(item.get("output_rows") for item in owner_coords)
            all_direct = all(
                item.get("worker_base_rows_scope") == "complete_direct_remote_tasks"
                for item in owner_coords
            )
            worker_base_rows = (
                strict_sum(item.get("worker_base_rows") for item in owner_coords)
                if all_direct
                else None
            )
            worker_base_rows_scope = (
                "complete_direct_remote_tasks"
                if all_direct
                else "not_a_complete_direct_remote_task_scope"
            )
        else:
            attribution = "unresolved"
            shared_by_paths = None
            coord_output_rows = None
            worker_base_rows = None
            worker_base_rows_scope = None
        fdw_emitted = strict_sum(rows(attrs(i).get("properties", {})) for i in scan_ids)
        fetch_batches = a.get("fdw_fetch_batch_count")
        fetch_size = a.get("fdw_fetch_size")
        fetched_rows = a.get("fdw_fetched_rows")
        local_rescan_count = a.get("fdw_local_rescan_count")
        fetch_capacity = (
            fetch_batches * fetch_size
            if number(fetch_batches) is not None
            and number(fetch_size) is not None
            and fetch_batches > 0
            and fetch_size > 0
            else None
        )
        tables["paths"].append({"path_id": node["id"], "region": a.get("region"),
            "branch": a.get("fdw_branch_id"), "cursor": a.get("fdw_cursor_number"),
            "coordinator_id": owner, "candidate_coordinator_ids": owners,
            "attribution": attribution,
            "coordinator_shared_by_paths": shared_by_paths,
            "coordinator_output_rows": coord_output_rows,
            "worker_base_rows": worker_base_rows,
            "worker_base_rows_scope": worker_base_rows_scope,
            "worker_to_output_ratio": ratio(worker_base_rows, coord_output_rows)
                                      if shared_by_paths == 1 else None,
            "fdw_bytes_per_worker_base_row": ratio(m.get("value"), worker_base_rows)
                if shared_by_paths == 1 and m.get("availability") == "observed" else None,
            "fdw_bytes": m.get("value"), "fdw_bytes_measurement": m,
            "fdw_emitted_rows": fdw_emitted,
            "fetch_batches": fetch_batches,
            "fetch_size": fetch_size,
            "fetched_rows": fetched_rows,
            "local_rescan_count": local_rescan_count,
            "fetch_utilization": ratio(fetched_rows, fetch_capacity),
            "replay_factor": ratio(fdw_emitted, fetched_rows),
            "remote_sql": a.get("remote_sql"),
            "fdw_operator_ids": scan_ids,
            "work_rollup_policy": "follow_coordinator_reference_do_not_sum_shared_paths"})

    grouped = defaultdict(list)
    for s in tables["statements"]:
        if s["layer"] == "worker":
            # Unresolved statements are separate, not pooled by a guessed region/PID.
            key = (s["coordinator_id"], s["phase_id"], s["group_id"],
                   s["worker_endpoint"] or s["worker"],
                   s["owner_node_id"] if s["attribution"] == "unresolved" else None,
                   s["input_kind"])
            grouped[key].append(s)
    for key, statements in sorted(grouped.items(), key=lambda kv: str(kv[0])):
        coordinator, phase, group, worker, unresolved, input_kind = key
        seqs = {(s["backend_lineage_id"], s["backend_statement_sequence"]) for s in statements
                if s["backend_lineage_id"] and s["backend_statement_sequence"] is not None}
        nested = any((s["backend_lineage_id"], s["parent_backend_statement_sequence"]) in seqs
                     for s in statements if s["parent_backend_statement_sequence"] is not None)
        row = {"coordinator_id": coordinator, "phase_id": phase, "group_id": group,
            "worker": worker, "region": statements[0]["region"],
            "input_kind": input_kind,
            "attribution": statements[0]["attribution"], "statement_count": len(statements),
            "statement_ids": [s["owner_node_id"] for s in statements],
            "aggregation_status": "nested_statements_not_additive" if nested else "observed_statements_only"}
        row["observed_task_ids"] = sorted({b["task_id"] for s in statements
            for b in bindings[s["owner_node_id"]] if b.get("task_id")})
        row["observed_task_count"] = len(row["observed_task_ids"])
        for metric in ("base_rows", "intermediate_read_rows", "temp_written_blocks", "temp_read_blocks", "duration_ms"):
            row[metric if metric != "duration_ms" else "sum_statement_ms_not_wall"] = (
                None if nested else strict_sum(s[metric] for s in statements))
        row["base_rows_share"] = None
        row["temp_written_share"] = None
        known_work = [s["base_rows"] for s in statements if number(s["base_rows"]) is not None]
        row["largest_statement_base_rows"] = max(known_work) if known_work else None
        row["largest_statement_base_share"] = ratio(row["largest_statement_base_rows"], row["base_rows"])
        row["largest_statement_ids"] = [s["owner_node_id"] for s in statements
            if s["base_rows"] == row["largest_statement_base_rows"] and row["largest_statement_base_rows"] is not None]
        tables["workers"].append(row)
    populations = defaultdict(list)
    for w in tables["workers"]:
        if w["attribution"] != "unresolved":
            populations[(w["coordinator_id"], w["phase_id"], w["group_id"], w["input_kind"])].append(w)
    for key, members in populations.items():
        for metric, share_key in (("base_rows", "base_rows_share"),
                                  ("temp_written_blocks", "temp_written_share")):
            stats = distribution([m[metric] for m in members])
            tables["distributions"].append({"coordinator_id": key[0], "phase_id": key[1],
                "group_id": key[2], "metric": metric,
                "input_kind": key[3],
                "population": "observed_workers_not_configured_cluster", **stats})
            for m in members:
                m[share_key] = ratio(m[metric], stats["total"])
    for p in tables["paths"]:
        if p["attribution"] != "attributed":
            tables["issues"].append({"source": "TIR", "detail": "unresolved FDW path", "id": p["path_id"]})
    ownership_notes = defaultdict(list)
    for s in tables["statements"]:
        if s["layer"] == "worker" and s["attribution"] != "attributed":
            ownership_notes[(s["attribution"], s["group_id"])].append(s["owner_node_id"])
    for (status, group), ids in ownership_notes.items():
        tables["issues"].append({"source": "TIR", "detail": status, "group_id": group,
                                "affected_execution_ids": ids, "level": "attribution_limit"})
    if not tables["settings"]:
        tables["issues"].append({"source": "TIR", "detail": "no_statement_scoped_effective_settings",
            "meaning": "block counts retained, no inferred byte conversion or memory budget"})
    if not tables["intervals"]:
        tables["issues"].append({"source": "TIR", "detail": "no_executor_segments",
            "meaning": "no worker occupancy or finish-order inference"})
    tables["percentiles"] = percentile_tables(tables)
    validate_tables(tables)
    return tables


def cell(v):
    return json.dumps(v, ensure_ascii=False, sort_keys=True) if isinstance(v, (dict, list)) else v


def write_csv(path, records, fields=None):
    fields = fields or list(dict.fromkeys(k for row in records for k in row)) or ["empty_table"]
    with Path(path).open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows({k: cell(v) for k, v in row.items()} for row in records)


def display(value):
    if value is None:
        return "?"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value:,.6f}".rstrip("0").rstrip(".").replace(",", "@").replace(".", ",").replace("@", ".")
    return str(cell(value)).replace("|", "\\|").replace("\n", " ")


def md_table(records, columns):
    lines = ["| " + " | ".join(label for _, label in columns) + " |",
             "| " + " | ".join("---" for _ in columns) + " |"]
    lines += ["| " + " | ".join(display(r.get(k)) for k, _ in columns) + " |" for r in records]
    return "\n".join(lines)


def render(tables, title, description):
    coords = {r["coordinator_id"]: f"C{i}" for i, r in enumerate(tables["coordinators"], 1)}
    phases = {r["scope_id"]: f"S{i}" for i, r in enumerate(tables["scopes"], 1)}
    def friendly(rs):
        return [{**r, "coordinator": coords.get(r.get("coordinator_id"), "grupa/nepoznato"),
                 "phase": phases.get(r.get("phase_id"), "grupno/nepoznato")} for r in rs]
    sections = [f"# {title}\n\n{description}\n",
        "Ovo je opis sacuvanog traga, ne automatska dijagnoza pritiska. "
        "`?` znaci da vrijednost nije poznata ili nije primjenjiva, a `0` je poznata nula. "
        "Tacni identiteti i porijeklo ostaju u CSV tabelama.\n",
        "## GAC\n" + md_table(tables["gac"], [("root_type", "Korijen"),
            ("output_rows", "Izlazni redovi"), ("temp_written_blocks", "Temp upis, blokovi"),
            ("operator_types", "Lokalni operatori")]),
        "## FDW putanje\n" + md_table(friendly(tables["paths"]), [("branch", "Grana"),
            ("region", "Region"), ("coordinator", "Naredba"),
            ("worker_base_rows", "Worker osnovni redovi"),
            ("coordinator_output_rows", "Izlaz naredbe, redovi"), ("fdw_bytes", "FDW tok, B"),
            ("fetch_batches", "Fetch pozivi")]),
        "Izlaz naredbe nije nuzno broj redova koje je FDW potrosio. "
        "Posao zajednicke naredbe ne sabira se preko njenih grana. Worker zbir ovdje se "
        "prikazuje samo za potpune direktno pripisane udaljene taskove. Za interne faze "
        "i grupnu pripadnost otvorite worker tabelu, ne tumacite ? kao nulu.\n",
        "## Koordinatorske naredbe\n" + md_table(friendly(tables["coordinators"]),
            [("coordinator", "Naredba"), ("region", "Region"), ("root_type", "Korijen"),
             ("planned_task_count", "Planirani taskovi"),
             ("temp_written_blocks", "Temp upis, blokovi"), ("operator_types", "Lokalni operatori")]),
        "## Workeri po pripisanom opsegu\n" + md_table(friendly(tables["workers"]),
            [("coordinator", "Naredba"), ("phase", "Opseg"), ("worker", "Worker"),
             ("statement_count", "SQL izvrsenja"), ("base_rows", "Osnovni redovi"),
             ("base_rows_share", "Udio rada"), ("temp_written_blocks", "Temp blokovi"),
             ("input_kind", "Vrsta ulaza"), ("attribution", "Pripadnost")]),
        "Udjeli se odnose na opazene workere iste naredbe/faze ili iste nerazrijesene grupe. "
        "Ne dokazuju pokrivenost svih konfiguriranih cvorova. Root temp brojac se ne sabira "
        "s potomcima. Zbir trajanja SQL naredbi nije wall-clock.\n"]
    intermediate = [w for w in tables["workers"] if w["input_kind"] in
                    {"intermediate_result", "base_and_intermediate"}]
    if intermediate:
        sections.append("### Citanje medjurezultata\n" + md_table(friendly(intermediate),
            [("coordinator", "Naredba"), ("phase", "Opseg"), ("worker", "Worker"),
             ("intermediate_read_rows", "Redovi procitani iz medjurezultata"),
             ("temp_written_blocks", "Temp upis, blokovi")]) +
            "\n\nOvi redovi ne povecavaju osnovno citanje tabela. U istom snimljenom "
            "podplanu odvojene su vrste ulaza, ali to nije potvrda svih vremenskih faza.")
    sections.append("Oznake opsega odnose se na snimljene planove, ne dokazuju potpunu "
                    "vremensku dekompoziciju.\n\n" + md_table(
        [{**r, "label": phases[r["scope_id"]], "coordinator": coords.get(r["owner_id"], "lokalni task")}
         for r in tables["scopes"]], [("label", "Opseg"), ("coordinator", "Naredba"),
            ("layer", "Nivo"), ("root_type", "Korijen"), ("scope_id", "CSV identitet")]))
    transfers = defaultdict(list)
    for t in tables["transfers"]:
        sem = (t.get("measurements") or {}).get("bytes", {}).get("payload_semantics")
        transfers[(t["kind"], t["locality"], sem)].append(t)
    summary = [{"kind": k[0], "locality": k[1], "semantics": k[2], "records": len(rs),
                "bytes": strict_sum(r["bytes"] for r in rs)} for k, rs in transfers.items()]
    sections += ["## Percentili pojedinacnih SQL izvrsenja\n" + md_table(
        friendly([r for r in tables["percentiles"] if r["population"] == "observed_worker_statements"
                  and r["metric"] in {"base_rows", "duration_ms"}]),
        [("coordinator", "Naredba"), ("phase", "Opseg"), ("input_kind", "Ulaz"),
         ("metric", "Mjera"), ("unit", "Jedinica"), ("known_n", "Poznato"), ("n", "Opazeno"),
         ("p50", "p50"), ("p95", "p95"), ("p99", "p99"), ("maximum", "Max")]),
        "Percentili opisuju clanove ovog snimka, ne ponovljena globalna izvrsenja ni SLO. "
        "Metoda je najblizi rang: p95 je vrijednost na poziciji ceil(0,95 n) u sortiranom "
        "nizu poznatih vrijednosti. Za manje od 100 mjerenja p99 je maksimum. "
        "Osnovni redovi su izlazi osnovnih skenova poslije filtera, ne svi pregledani redovi. "
        "Trajanje je trajanje SQL izvrsenja iz oznacenog izvora, ne cijena prenosa taska "
        "ni CPU vrijeme. Nepoznat izvor trajanja ne daje percentil. "
        "Taskovi i SQL izvrsenja imaju odvojene populacije u [percentiles.csv](percentiles.csv). "
        "Grupe bez pripadnosti ne spajaju se proizvoljno.\n",
        "## Granice i razmjena\n" + md_table(summary,
        [("kind", "Granica"), ("locality", "Lokalnost"), ("records", "Zapisi"),
         ("bytes", "Bajtovi istog znacenja"), ("semantics", "Semantika")]),
        "FDW tok, Citus payload i velicina datoteke nisu ista mjera. "
        "Lokalni fragment nije mrezni promet.\n",
        f"## Detaljne tabele\n\nNapomene o pokrivenosti i pripadnosti: {len(tables['issues'])}. "
        "Validan trace ne garantuje jednoznacnu pripadnost svake naredbe.\n\n" +
        "[Centralni rjecnik kolona i enum vrijednosti](COLUMN-DICTIONARY.md).\n\n" +
        "\n".join(f"- [{name}.csv]({name}.csv): {len(tables[name])} redova" for name in TABLES)]
    return "\n\n".join(sections) + "\n"


def export_trace(trace, output, *, title="Trace IR", description=""):
    trace, output = Path(trace).resolve(), Path(output).resolve()
    if trace == output or trace.is_relative_to(output):
        raise ValueError("output must not contain the source trace")
    document = read_trace(trace)
    tables = build_tir(document)
    output.mkdir(parents=True, exist_ok=True)
    for name, records in tables.items():
        write_csv(output / f"{name}.csv", records, TABLE_COLUMNS[name])
    write_dictionary(output)
    (output / "README.md").write_text(render(tables, title, description), encoding="utf-8")
    # Preserve canonical observations for auditing graph references, without copying raw traces.
    provenance = {"trace_validation": document.get("validation"),
        "plan_scope_issues": document.get("canonical_trace", {}).get("plan_scope_index", {}).get("issues"),
        "capabilities": document.get("canonical_trace", {}).get("capability_manifest"),
        "capture_context": document.get("context_snapshot")}
    (output / "context.json").write_text(json.dumps(provenance, indent=2, ensure_ascii=False) + "\n")
    files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(output.iterdir()) if p.is_file() and p.name != "manifest.json"}
    manifest = {"schema": SCHEMA, "source_trace": str(trace),
        "source_sha256": hashlib.sha256(trace.read_bytes()).hexdigest(),
        "trace_document_id": document.get("document_id"), "new_sql_executed": False,
        "implementation_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "dictionary_implementation_sha256": hashlib.sha256(
            Path(__file__).with_name("trace_ir_schema.py").read_bytes()).hexdigest(),
        "tables": {k: len(v) for k, v in tables.items()}, "sha256": files}
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return tables


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    export_trace(args.trace, args.output)


if __name__ == "__main__":
    main()
