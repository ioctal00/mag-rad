#!/usr/bin/env python3
"""Phase 1 — Step 1: Extract candidate 11D physical coordinates (B/W, A_w/W, J_agg/W)
across ALL retained offline (1,962 unique traces / 3,947 raw paths) and prospective live
(324 traces / 972 raw paths) Citracer archives WITHOUT modifying any frozen artifact.

Semantics (strictly adhering to Phase 1 requirements #3 and #4):
  - B/W: FDW application TCP stream bytes per regional base scan emission (already in 9D).
  - A_w/W: Logical shared buffer access intensity on workers (NOT physical disk I/O):
        A_w = sum_{we in W(p)} (Shared Hit Blocks(root_we) + Shared Read Blocks(root_we))
        expressed in 8 KiB blocks per emitted base row (A_w / W).
  - J_agg/W: Aggregated peak JOIN flow per base scan emission across worker tasks and
        regional coordinator plans:
        J_wrk = sum_{we in W(p)} max_{v in Joins(we)} (Actual Rows(v) * Actual Loops(v))
        J_coord = max_{v in Joins(reg_outer)} E(v) + sum_{s in internal_stages} max_{v in Joins(s)} E(v)
        J_agg = J_wrk + J_coord
        (Also extracts single-task max J_max_single for empirical comparison of shard/topology sensitivity.)
  - Four-state availability strictly preserved at raw path, repetition, and canonical state-path levels:
        observed | not_applicable | undefined_zero_denominator | missing
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[3]
INV_DIR = REPO_ROOT / "benchmarks" / "reprezentacije-v1" / "inventar"
CJEV_DIR = REPO_ROOT / "benchmarks" / "reprezentacije-v1" / "cjevovod"
LIVE_DIR = REPO_ROOT / "local" / "live-reprezentacije-v1" / "main"
OUT_DIR = Path(__file__).resolve().parent

sys.path.insert(0, str(INV_DIR))
import build_inventory as bi  # noqa: E402


_ORIG_BUILD_PATH_ROW = bi._build_path_row


def _extract_11d_fields_for_path(
    *,
    g: bi.TraceGraph,
    reg_exec_id: str,
    exclusive_node_ids: list[str],
    prow: dict[str, Any],
) -> dict[str, Any]:
    """Compute A_w, J_agg, J_max_single, filter removals, and scan/join diagnostics for one regional path."""
    # Reconstruct exact same disjoint worker_execs_to_scan and regional plan trees as build_inventory.py
    matched_worker_execs: list[str] = []
    reg_outer_nodes: list[str] = []
    internal_stage_trees: list[list[str]] = []
    reg_plan_missing = False

    if reg_exec_id:
        internal_roots = g.out[reg_exec_id, "citus_internal_stage_plan"]
        r_roots = g.out[reg_exec_id, "regional_plan"]
        if len(r_roots) == 1:
            reg_outer_nodes = g.tree(r_roots[0])
            for ir in internal_roots:
                internal_stage_trees.append(g.tree(ir))
            all_reg_nodes = list(reg_outer_nodes)
            for st in internal_stage_trees:
                all_reg_nodes.extend(st)
            tasks = [t for rn in dict.fromkeys(all_reg_nodes) for t in g.out[rn, "citus_task"]]
            unique_tasks = list(dict.fromkeys(tasks))
            for t in unique_tasks:
                site = g.attrs(t).get("execution_site")
                if site not in ("coordinator", "local", "regional_coordinator"):
                    we = g.out[t, "actual_worker_execution"]
                    if len(we) == 1:
                        matched_worker_execs.append(we[0])
        else:
            reg_plan_missing = True
    else:
        reg_plan_missing = True

    exc_worker_execs = [nid for nid in exclusive_node_ids if g.nodes[nid].get("kind") == "worker_execution"]
    task_closure_ok = bool(prow.get("task_closure_ok"))
    worker_execs_to_scan = matched_worker_execs if task_closure_ok else exc_worker_execs

    # 1. Worker-side logical buffer accesses (A_w), base-scan filter removals, scan types, and JOIN flows
    sh_hit_list: list[float | None] = []
    sh_read_list: list[float | None] = []
    aw_list: list[float | None] = []
    j_wrk_task_peaks: list[float | None] = []
    j_wrk_any_missing = False
    w_filt_removed_sum = 0.0
    w_filt_missing = False
    scan_types: Counter[str] = Counter()
    join_types: Counter[str] = Counter()
    wrk_join_nodes = 0
    wrk_join_max_loops = 0.0

    for we in worker_execs_to_scan:
        w_roots = g.out[we, "actual_worker_plan"]
        if len(w_roots) != 1:
            sh_hit_list.append(None)
            sh_read_list.append(None)
            aw_list.append(None)
            j_wrk_task_peaks.append(None)
            j_wrk_any_missing = True
            continue
        wr = w_roots[0]
        wrp = g.props(wr)
        sh = bi.num_or_none(wrp.get("Shared Hit Blocks"))
        sr = bi.num_or_none(wrp.get("Shared Read Blocks"))
        sh_hit_list.append(sh)
        sh_read_list.append(sr)
        aw_list.append((sh + sr) if (sh is not None and sr is not None) else None)

        task_j_peak = 0.0
        task_j_ok = True
        for wn in g.tree(wr):
            wp = g.props(wn)
            if not bi.op_executed(wp):
                continue
            nt = wp.get("Node Type")
            if nt in bi.BASE_SCANS and wp.get("Relation Name"):
                scan_types[str(nt)] += 1
                if wp.get("Filter"):
                    rem = bi.num_or_none(wp.get("Rows Removed by Filter"))
                    loops = bi.num_or_none(wp.get("Actual Loops"))
                    if rem is not None and loops is not None:
                        w_filt_removed_sum += rem * loops
                    else:
                        w_filt_missing = True
            if nt in bi.JOIN_NODES:
                wrk_join_nodes += 1
                join_types[str(nt)] += 1
                em = bi.op_emissions(wp)
                loops = bi.num_or_none(wp.get("Actual Loops"))
                if loops is not None and loops > wrk_join_max_loops:
                    wrk_join_max_loops = loops
                if em is None:
                    task_j_ok = False
                    j_wrk_any_missing = True
                elif em > task_j_peak:
                    task_j_peak = em
        j_wrk_task_peaks.append(task_j_peak if task_j_ok else None)

    # 2. Regional coordinator JOIN flows (outer plan + disjoint internal stage plans)
    j_coord_outer = 0.0
    j_coord_internal_sum = 0.0
    j_coord_ok = not reg_plan_missing
    coord_join_nodes = 0
    coord_join_max_loops = 0.0

    if not reg_plan_missing:
        for rn in reg_outer_nodes:
            rp = g.props(rn)
            if not bi.op_executed(rp):
                continue
            nt = rp.get("Node Type")
            if nt in bi.JOIN_NODES:
                coord_join_nodes += 1
                join_types[f"coord:{nt}"] += 1
                em = bi.op_emissions(rp)
                loops = bi.num_or_none(rp.get("Actual Loops"))
                if loops is not None and loops > coord_join_max_loops:
                    coord_join_max_loops = loops
                if em is None:
                    j_coord_ok = False
                elif em > j_coord_outer:
                    j_coord_outer = em
        for st_nodes in internal_stage_trees:
            st_peak = 0.0
            for rn in st_nodes:
                rp = g.props(rn)
                if not bi.op_executed(rp):
                    continue
                nt = rp.get("Node Type")
                if nt in bi.JOIN_NODES:
                    coord_join_nodes += 1
                    join_types[f"stage:{nt}"] += 1
                    em = bi.op_emissions(rp)
                    loops = bi.num_or_none(rp.get("Actual Loops"))
                    if loops is not None and loops > coord_join_max_loops:
                        coord_join_max_loops = loops
                    if em is None:
                        j_coord_ok = False
                    elif em > st_peak:
                        st_peak = em
            j_coord_internal_sum += st_peak

    # 3. Assemble A_w, J_agg, J_max_single and explicit four-state statuses
    w_val = bi.num_or_none(prow.get("W"))
    b_val = bi.num_or_none(prow.get("B"))

    if not worker_execs_to_scan:
        aw_blocks = None
        sh_hit_sum = None
        sh_read_sum = None
        aw_over_w = None
        aw_status = "missing"
    elif any(v is None for v in aw_list):
        aw_blocks = None
        sh_hit_sum = None
        sh_read_sum = None
        aw_over_w = None
        aw_status = "missing"
    else:
        aw_blocks = float(sum(v for v in aw_list if v is not None))
        sh_hit_sum = float(sum(v for v in sh_hit_list if v is not None))
        sh_read_sum = float(sum(v for v in sh_read_list if v is not None))
        if w_val is None:
            aw_over_w = None
            aw_status = "missing"
        elif w_val <= 0:
            aw_over_w = None
            aw_status = "undefined_zero_denominator"
        else:
            aw_over_w = aw_blocks / w_val
            aw_status = "observed"

    if not worker_execs_to_scan or j_wrk_any_missing or not j_coord_ok or any(v is None for v in j_wrk_task_peaks):
        j_wrk_agg = None
        j_wrk_max_single = None
        j_coord = None
        j_agg = None
        j_agg_over_w = None
        j_max_single_over_w = None
        j_status = "missing"
    else:
        j_wrk_agg = float(sum(v for v in j_wrk_task_peaks if v is not None))
        j_wrk_max_single = float(max(v for v in j_wrk_task_peaks if v is not None))
        j_coord = float(j_coord_outer + j_coord_internal_sum)
        j_agg = j_wrk_agg + j_coord
        if w_val is None:
            j_agg_over_w = None
            j_max_single_over_w = None
            j_status = "missing"
        elif w_val <= 0:
            j_agg_over_w = None
            j_max_single_over_w = None
            j_status = "undefined_zero_denominator"
        else:
            j_agg_over_w = j_agg / w_val
            j_max_single_over_w = max(j_wrk_max_single, j_coord) / w_val
            j_status = "observed"

    # B/W status
    if prow.get("path_kind") != "fdw_regional_path":
        bw_val = None
        bw_status = "not_applicable"
    elif b_val is None or w_val is None:
        bw_val = None
        bw_status = "missing"
    elif w_val <= 0:
        bw_val = None
        bw_status = "undefined_zero_denominator"
    else:
        bw_val = b_val / w_val
        bw_status = "observed"

    p8_status = str(prow.get("p_core_8d_status") or "missing")
    if p8_status == "observed" and bw_status == "observed" and aw_status == "observed" and j_status == "observed":
        p11_status = "observed"
    elif "missing" in (p8_status, bw_status, aw_status, j_status):
        p11_status = "missing"
    elif "not_applicable" in (p8_status, bw_status, aw_status, j_status):
        p11_status = "not_applicable"
    else:
        p11_status = "undefined_zero_denominator"

    return {
        "execution_id": prow["execution_id"],
        "trace_sha256": prow["trace_sha256"],
        "campaign_id": prow["campaign_id"],
        "schema_name": prow["schema_name"],
        "state_id": prow["state_id"],
        "repetition_id": prow["repetition_id"],
        "semantic_sql_family": prow["semantic_sql_family"],
        "region": prow["region"],
        "path_id": prow["path_id"],
        "fdw_branch_id": prow.get("fdw_branch_id", ""),
        "path_kind": prow.get("path_kind", ""),
        "W_check": w_val,
        "B_over_W_check": bw_val,
        "B_over_W_status": bw_status,
        "A_w_shared_hit_blocks": sh_hit_sum,
        "A_w_shared_read_blocks": sh_read_sum,
        "A_w_blocks": aw_blocks,
        "A_w_over_W": aw_over_w,
        "A_w_status": aw_status,
        "J_wrk_agg_rows": j_wrk_agg,
        "J_wrk_max_single_rows": j_wrk_max_single,
        "J_coord_rows": j_coord,
        "J_agg_rows": j_agg,
        "J_agg_over_W": j_agg_over_w,
        "J_max_single_over_W": j_max_single_over_w,
        "J_status": j_status,
        "coord_join_present": coord_join_nodes > 0,
        "worker_join_node_count": wrk_join_nodes,
        "worker_join_max_loops": wrk_join_max_loops,
        "coord_join_node_count": coord_join_nodes,
        "coord_join_max_loops": coord_join_max_loops,
        "W_rows_removed_filter": None if w_filt_missing else w_filt_removed_sum,
        "worker_task_count_scanned": len(worker_execs_to_scan),
        "scan_types_json": json.dumps(dict(sorted(scan_types.items())), sort_keys=True),
        "join_types_json": json.dumps(dict(sorted(join_types.items())), sort_keys=True),
        "p_core_8d_status": p8_status,
        "p_cand_11d_status": p11_status,
    }


def _wrapped_build_path_row(**kwargs: Any) -> dict[str, Any]:
    prow = _ORIG_BUILD_PATH_ROW(**kwargs)
    ext = _extract_11d_fields_for_path(
        g=kwargs["g"],
        reg_exec_id=kwargs["reg_exec_id"],
        exclusive_node_ids=kwargs["exclusive_node_ids"],
        prow=prow,
    )
    prow["_ext11"] = ext
    return prow


def _worker_extract(entry: dict[str, Any]) -> dict[str, Any]:
    bi._build_path_row = _wrapped_build_path_row
    try:
        res = bi.extract_one_trace(entry)
    finally:
        bi._build_path_row = _ORIG_BUILD_PATH_ROW
    if res.get("error"):
        return res
    exts = [p.pop("_ext11") for p in res["paths"]]
    return {"exec": res["exec"], "exts": exts, "paths": res["paths"]}


EXT_FIELDS = [
    "execution_id", "trace_sha256", "campaign_id", "schema_name", "state_id", "repetition_id",
    "semantic_sql_family", "region", "path_id", "fdw_branch_id", "path_kind",
    "W_check", "B_over_W_check", "B_over_W_status",
    "A_w_shared_hit_blocks", "A_w_shared_read_blocks", "A_w_blocks", "A_w_over_W", "A_w_status",
    "J_wrk_agg_rows", "J_wrk_max_single_rows", "J_coord_rows", "J_agg_rows",
    "J_agg_over_W", "J_max_single_over_W", "J_status",
    "coord_join_present", "worker_join_node_count", "worker_join_max_loops",
    "coord_join_node_count", "coord_join_max_loops",
    "W_rows_removed_filter", "worker_task_count_scanned",
    "scan_types_json", "join_types_json",
    "p_core_8d_status", "p_cand_11d_status",
]


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=EXT_FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            out = {}
            for k in EXT_FIELDS:
                v = r.get(k)
                if v is None:
                    out[k] = ""
                elif isinstance(v, bool):
                    out[k] = "true" if v else "false"
                elif isinstance(v, float):
                    out[k] = f"{v:.8f}".rstrip("0").rstrip(".") if v != 0 else "0"
                else:
                    out[k] = str(v)
            w.writerow(out)


def _summarize_availability(
    ext_rows: list[dict[str, Any]],
    label: str,
) -> dict[str, Any]:
    """Summarize availability at 3 distinct levels: raw paths, repetitions, canonical state-paths."""
    # Level 1: Raw paths
    raw_n = len(ext_rows)
    raw_by_camp = defaultdict(list)
    for r in ext_rows:
        raw_by_camp[r["campaign_id"]].append(r)

    def _status_counts(rs: list[dict[str, Any]], col: str) -> dict[str, int]:
        return dict(Counter(r[col] for r in rs))

    # Assign branch_ordinal matching core_utils.aggregate_state_paths
    by_er: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in ext_rows:
        by_er[(r["execution_id"], r["region"])].append(r)

    grouped: dict[tuple[str, str, str, int], list[dict[str, Any]]] = defaultdict(list)
    for (eid, reg), ps in by_er.items():
        for idx, r in enumerate(sorted(ps, key=lambda x: (str(x.get("fdw_branch_id") or ""), str(x["path_id"])))):
            grouped[(r["campaign_id"], r["state_id"], reg, idx)].append(r)

    # Level 2 (Repetition completeness per state-path) & Level 3 (Canonical state-path: ALL reps observed)
    n_state_paths = len(grouped)
    rep_dist = Counter(len(ps) for ps in grouped.values())
    sp_p8_all_obs = 0
    sp_p11_all_obs = 0
    sp_p11_partial_reps = 0
    sp_coord_statuses: dict[str, Counter[str]] = {
        "B_over_W": Counter(),
        "A_w_over_W": Counter(),
        "J_agg_over_W": Counter(),
        "p_core_8d": Counter(),
        "p_cand_11d": Counter(),
    }
    sp_by_camp: dict[str, dict[str, int]] = defaultdict(lambda: {"n_sp": 0, "p8_obs": 0, "p11_obs": 0, "aw_obs": 0, "j_obs": 0, "bw_obs": 0, "coord_join": 0})

    for (camp, sid, reg, b_ord), ps in grouped.items():
        sp_by_camp[camp]["n_sp"] += 1
        for key, col in (
            ("B_over_W", "B_over_W_status"),
            ("A_w_over_W", "A_w_status"),
            ("J_agg_over_W", "J_status"),
            ("p_core_8d", "p_core_8d_status"),
            ("p_cand_11d", "p_cand_11d_status"),
        ):
            sts = [p[col] for p in ps]
            if all(s == "observed" for s in sts):
                agg_s = "observed"
            elif any(s == "missing" for s in sts):
                agg_s = "missing"
            elif any(s == "not_applicable" for s in sts):
                agg_s = "not_applicable"
            else:
                agg_s = "undefined_zero_denominator"
            sp_coord_statuses[key][agg_s] += 1
            if agg_s == "observed":
                if key == "p_core_8d":
                    sp_p8_all_obs += 1
                    sp_by_camp[camp]["p8_obs"] += 1
                elif key == "p_cand_11d":
                    sp_p11_all_obs += 1
                    sp_by_camp[camp]["p11_obs"] += 1
                elif key == "A_w_over_W":
                    sp_by_camp[camp]["aw_obs"] += 1
                elif key == "J_agg_over_W":
                    sp_by_camp[camp]["j_obs"] += 1
                elif key == "B_over_W":
                    sp_by_camp[camp]["bw_obs"] += 1
        n_obs_11 = sum(1 for p in ps if p["p_cand_11d_status"] == "observed")
        if 0 < n_obs_11 < len(ps):
            sp_p11_partial_reps += 1
        if any(p["coord_join_present"] for p in ps):
            sp_by_camp[camp]["coord_join"] += 1

    # Numeric ranges on observed raw paths
    aw_vals = [r["A_w_over_W"] for r in ext_rows if r["A_w_status"] == "observed"]
    ja_vals = [r["J_agg_over_W"] for r in ext_rows if r["J_status"] == "observed"]
    jm_vals = [r["J_max_single_over_W"] for r in ext_rows if r["J_status"] == "observed"]
    bw_vals = [r["B_over_W_check"] for r in ext_rows if r["B_over_W_status"] == "observed"]

    def _quant(vs: list[float]) -> dict[str, Any]:
        if not vs:
            return {"n": 0}
        arr = np.asarray(vs, dtype=float)
        return {
            "n": len(vs),
            "n_gt_zero": int(np.sum(arr > 0)),
            "min": float(np.min(arr)),
            "p10": float(np.percentile(arr, 10)),
            "median": float(np.median(arr)),
            "p90": float(np.percentile(arr, 90)),
            "p99": float(np.percentile(arr, 99)),
            "max": float(np.max(arr)),
        }

    scan_agg = Counter()
    join_agg = Counter()
    for r in ext_rows:
        scan_agg.update(json.loads(r["scan_types_json"]))
        join_agg.update(json.loads(r["join_types_json"]))

    return {
        "label": label,
        "level_1_raw_paths": {
            "n_raw_paths": raw_n,
            "n_unique_traces": len({r["trace_sha256"] for r in ext_rows}),
            "p_core_8d_status": _status_counts(ext_rows, "p_core_8d_status"),
            "p_cand_11d_status": _status_counts(ext_rows, "p_cand_11d_status"),
            "B_over_W_status": _status_counts(ext_rows, "B_over_W_status"),
            "A_w_status": _status_counts(ext_rows, "A_w_status"),
            "J_status": _status_counts(ext_rows, "J_status"),
            "coord_join_paths": sum(1 for r in ext_rows if r["coord_join_present"]),
            "max_worker_join_loops": max((r["worker_join_max_loops"] for r in ext_rows), default=0.0),
            "max_coord_join_loops": max((r["coord_join_max_loops"] for r in ext_rows), default=0.0),
            "scan_types_total_nodes": dict(scan_agg),
            "join_types_total_nodes": dict(join_agg),
        },
        "level_2_repetitions": {
            "repetition_count_distribution_over_state_paths": {str(k): v for k, v in sorted(rep_dist.items())},
            "state_paths_with_partial_11d_rep_availability": sp_p11_partial_reps,
        },
        "level_3_canonical_state_paths": {
            "n_state_paths": n_state_paths,
            "p_core_8d_all_reps_observed": sp_p8_all_obs,
            "p_cand_11d_all_reps_observed": sp_p11_all_obs,
            "statuses": {k: dict(v) for k, v in sp_coord_statuses.items()},
            "by_campaign": dict(sorted(sp_by_camp.items())),
        },
        "distributions_raw_observed": {
            "B_over_W": _quant(bw_vals),
            "A_w_over_W": _quant(aw_vals),
            "J_agg_over_W": _quant(ja_vals),
            "J_max_single_over_W": _quant(jm_vals),
        },
    }


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # 1. Offline archive extraction (matched 1-to-1 to path_inventory.csv)
    # ------------------------------------------------------------------
    entries = bi.build_source_manifest()
    print(f"[Offline] Discovered {len(entries)} archive entries. Extracting 11D extension in parallel...", flush=True)
    raw_results = []
    with ProcessPoolExecutor(max_workers=8) as pool:
        for res in pool.map(_worker_extract, entries, chunksize=8):
            raw_results.append(res)

    # Deduplicate by trace_sha256 identically to build_inventory.py!
    seen_sha: set[str] = set()
    off_exts: list[dict[str, Any]] = []
    off_errors: list[str] = []
    for res in raw_results:
        if res.get("error"):
            off_errors.append(str(res["error"]))
            continue
        sha = res["exec"]["trace_sha256"]
        if sha in seen_sha:
            continue
        seen_sha.add(sha)
        off_exts.extend(res["exts"])

    assert not off_errors, f"Offline errors: {off_errors[:5]}"

    # Strict 1-to-1 cross-check against frozen path_inventory.csv (3,947 rows)
    with (INV_DIR / "path_inventory.csv").open(encoding="utf-8") as f:
        inv_rows = list(csv.DictReader(f))
    inv_map = {(r["execution_id"], r["path_id"]): r for r in inv_rows}
    ext_map = {(r["execution_id"], r["path_id"]): r for r in off_exts}
    assert len(inv_map) == len(ext_map) == len(inv_rows), (
        f"Mismatch count: inv={len(inv_rows)}, ext={len(off_exts)}"
    )
    w_mismatches = 0
    for k, ir in inv_map.items():
        er = ext_map[k]
        iw = float(ir["W"]) if ir["W"] != "" else None
        ew = er["W_check"]
        if (iw is None) != (ew is None) or (iw is not None and abs(iw - ew) > 1e-6):
            w_mismatches += 1
    assert w_mismatches == 0, f"W mismatches vs path_inventory.csv: {w_mismatches}"
    print(f"[Offline] Verified 100% 1-to-1 match with path_inventory.csv: {len(off_exts)}/{len(inv_rows)} paths, 0 W mismatches.", flush=True)

    # Sort to match path_inventory.csv order
    off_exts_ordered = [ext_map[(r["execution_id"], r["path_id"])] for r in inv_rows]
    _write_csv(OUT_DIR / "extension_11d_raw_offline.csv", off_exts_ordered)

    # ------------------------------------------------------------------
    # 2. Live prospective campaign extraction (324 main archives -> 972 paths)
    # ------------------------------------------------------------------
    plan = json.loads((LIVE_DIR / "campaign_plan.json").read_text(encoding="utf-8"))
    live_entries: list[dict[str, Any]] = []
    for blk in plan["blocks"]:
        for s in blk["states"]:
            sid = s["state_id"]
            for rep in (1, 2, 3):
                tag = f"{sid}__r{rep}"
                rdir = LIVE_DIR / "runs" / tag
                tar_path = rdir / "capture.tar.gz"
                sha_path = rdir / "archive.sha256"
                exp_sha = sha_path.read_text(encoding="utf-8").split()[0]
                got_sha = hashlib.sha256(tar_path.read_bytes()).hexdigest()
                assert got_sha == exp_sha, f"Live SHA mismatch: {tag}"
                live_entries.append({
                    "source_path": str(tar_path),
                    "source_kind": "tar",
                    "tar_member": "./trace/trace-document.json",
                    "campaign_id": s["panel"],
                    "dataset_group": s["subpanel"],
                    "schema_name": s["schema_name"],
                    "state_id": sid,
                    "repetition_id": str(rep),
                    "logical_question_id": s["logical_question_id"],
                    "sql_family": f"{s['schema_name']}:{s['panel']}:{s['logical_question_id']}",
                    "template_or_variant": sid,
                    "declared_scale": s["data_scale"],
                    "declared_wan_ms": blk["wan_ms"],
                    "declared_topology": "r3w2",
                })
    print(f"[Live] Verified 324/324 SHA-256 sums. Extracting 11D extension in parallel...", flush=True)
    live_exts: list[dict[str, Any]] = []
    live_paths_full: list[dict[str, Any]] = []
    live_execs_full: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=8) as pool:
        for res in pool.map(_worker_extract, live_entries, chunksize=4):
            assert not res.get("error"), f"Live extraction error: {res.get('error')}"
            live_execs_full.append(res["exec"])
            live_exts.extend(res["exts"])
            live_paths_full.extend(res["paths"])

    assert len(live_execs_full) == 324 and len(live_exts) == 972, (
        f"Expected 324 execs / 972 paths, got {len(live_execs_full)} / {len(live_exts)}"
    )
    print(f"[Live] Extracted {len(live_execs_full)} executions / {len(live_exts)} raw paths.", flush=True)
    _write_csv(OUT_DIR / "extension_11d_raw_live.csv", live_exts)

    # Also cache live base paths & execs in faza1_prosirivanje for fast Phase 1 analysis without re-reading tarballs!
    (OUT_DIR / "live_extracted_cache.json").write_text(
        json.dumps({"execs": live_execs_full, "paths": live_paths_full}, indent=1),
        encoding="utf-8",
    )

    # ------------------------------------------------------------------
    # 3. Three-level joint availability audit (raw / reps / state-paths)
    # ------------------------------------------------------------------
    off_summary = _summarize_availability(off_exts_ordered, "offline_archive_3947")
    # Also separate D1_dev vs D2_retro
    d1_camps = {"corpus", "h1_physical", "formula"}
    d1_summary = _summarize_availability(
        [r for r in off_exts_ordered if r["campaign_id"] in d1_camps], "offline_D1_dev"
    )
    d2_summary = _summarize_availability(
        [r for r in off_exts_ordered if r["campaign_id"] not in d1_camps], "offline_D2_retro"
    )
    live_summary = _summarize_availability(live_exts, "live_prospective_L1_L2_L3")

    audit = {
        "note": "Phase 1 read-only 11D candidate extension availability audit. Zero frozen artifacts modified.",
        "offline_all": off_summary,
        "offline_D1_dev": d1_summary,
        "offline_D2_retro": d2_summary,
        "live_L1_L2_L3": live_summary,
    }
    (OUT_DIR / "availability_11d_audit.json").write_text(json.dumps(audit, indent=2), encoding="utf-8")

    # Compact console summary
    for blk_name, s in [("OFFLINE ALL", off_summary), ("D1_dev", d1_summary), ("D2_retro", d2_summary), ("LIVE L1-L3", live_summary)]:
        r1 = s["level_1_raw_paths"]
        r3 = s["level_3_canonical_state_paths"]
        print(
            f"  {blk_name:12s} | raw={r1['n_raw_paths']:4d} (8D:{r1['p_core_8d_status'].get('observed',0):4d}, 11D:{r1['p_cand_11d_status'].get('observed',0):4d}) "
            f"| state-paths={r3['n_state_paths']:4d} (8D:{r3['p_core_8d_all_reps_observed']:4d}, 11D:{r3['p_cand_11d_all_reps_observed']:4d}) "
            f"| max_Aw/W={s['distributions_raw_observed']['A_w_over_W'].get('max',0):.2f} "
            f"| max_J_agg/W={s['distributions_raw_observed']['J_agg_over_W'].get('max',0):.3f} "
            f"| coord_joins={r1['coord_join_paths']}",
            flush=True,
        )


if __name__ == "__main__":
    main()
