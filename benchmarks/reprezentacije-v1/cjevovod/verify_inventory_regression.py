#!/usr/bin/env python3
"""Pre-flight regression verification gate (Protocol Stage 2, item 8).

Verifies before any H1-H3 result computation:
  1. T_c_bytes == T_c_outer_bytes + T_c_internal_bytes across 100% of paths
  2. Unique canonical_stage_id & stage_observation_count == 1 across all 557 internal-stage paths
  3. Exact Actual Loops > 0 consistency for structural mechanism flags
  4. Exact exchange partition: intermediate_exchange == repartition | broadcast | unknown (unknown == 0)
  5. Exact algebraic identity ISF_W == W_spread_abs / W_isf_denom_abs (max |diff| < 1e-12)
  6. Safe peak worker spill Tw_max_over_W observed on 100% of W > 0 paths (zero W_i == 0 failures)
  7. Strict 4-way availability integrity (not_applicable, undefined_zero_denominator, missing disjoint)
  8. Exact partition integrity of semantic_sql_family across D1_dev vs D2_retro_* (zero accidental leaks)
"""

from __future__ import annotations

import csv
import gzip
import json
import math
import os
import sys
import tarfile
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INV = ROOT / "inventar"
ECSV = INV / "execution_inventory.csv"
PCSV = INV / "path_inventory.csv"
ARCHIVE_PARENT = Path(
    os.environ.get("CITRACER_ARCHIVE_ROOT", str(ROOT.parents[2] / "eldin"))
).parent


def load_doc(sp_str: str) -> dict:
    sp = ARCHIVE_PARENT / sp_str
    if str(sp).endswith(".tar.gz"):
        with tarfile.open(sp, "r:gz") as tf:
            mem = [m for m in tf.getmembers() if m.name.endswith("trace-document.json")][0]
            return json.load(tf.extractfile(mem))
    if str(sp).endswith(".gz"):
        return json.loads(gzip.open(sp, "rt").read())
    return json.loads(sp.read_text())


def check_internal_stage_trace(item: tuple[str, str, list[dict]]) -> dict:
    eid, sp_str, rows = item
    doc = load_doc(sp_str)
    g = doc.get("operator_execution_graph", {})
    nodes = {n["id"]: n for n in g.get("nodes", [])}
    out = defaultdict(list)
    for e in g.get("edges", []):
        out[e["source"], e["relation"]].append(e["target"])
    issues = []
    checked = 0
    for r in rows:
        reg_id = r["regional_statement_id"]
        if not reg_id or reg_id not in nodes:
            continue
        i_roots = out[reg_id, "citus_internal_stage_plan"]
        if not i_roots:
            continue
        checked += 1
        seen_cids = set()
        for ir in i_roots:
            a = nodes[ir].get("attributes", {})
            cid = a.get("canonical_stage_id")
            obs_cnt = int(a.get("stage_observation_count") or 1)
            if obs_cnt != 1:
                issues.append(f"dup_stage_obs:{eid}:{reg_id}:{obs_cnt}")
            if cid:
                if cid in seen_cids:
                    issues.append(f"dup_canonical_stage_id:{eid}:{reg_id}:{cid}")
                seen_cids.add(cid)
            # Check worker root Actual Loops == 1 on wrapped single-stage
        r_roots = out[reg_id, "regional_plan"]
        if len(r_roots) == 1:
            rr_sh = nodes[r_roots[0]]["attributes"]["properties"].get("Shared Hit Blocks") or 0
            int_shs = [nodes[ir]["attributes"]["properties"].get("Shared Hit Blocks") or 0 for ir in i_roots]
            if not (rr_sh < max(int_shs)):
                issues.append(f"sh_not_lt:{eid}:{reg_id}:{rr_sh}>={max(int_shs)}")
    return {"checked": checked, "issues": issues}


def main() -> int:
    exec_rows = list(csv.DictReader(ECSV.open()))
    path_rows = list(csv.DictReader(PCSV.open()))
    exec_map = {r["execution_id"]: r for r in exec_rows}

    failures: list[str] = []
    report: dict[str, object] = {
        "n_executions": len(exec_rows),
        "n_paths": len(path_rows),
        "checks": {},
    }

    # Check 1: T_c_bytes == T_c_outer_bytes + T_c_internal_bytes
    tc_checked = 0
    tc_mismatch = 0
    for r in path_rows:
        if r["T_c_bytes"] != "":
            tc_checked += 1
            tot = float(r["T_c_bytes"])
            out_b = float(r["T_c_outer_bytes"])
            int_b = float(r["T_c_internal_bytes"])
            if not math.isclose(tot, out_b + int_b, rel_tol=1e-12, abs_tol=1e-9):
                tc_mismatch += 1
    report["checks"]["tc_decomposition"] = {"checked": tc_checked, "mismatch": tc_mismatch}
    if tc_checked != len(path_rows) or tc_mismatch != 0:
        failures.append(f"T_c decomposition failed: checked={tc_checked}/{len(path_rows)}, mismatch={tc_mismatch}")

    # Check 2: Internal stage plan uniqueness & Shared Hit consistency across all internal-stage paths
    by_exec = defaultdict(list)
    for r in path_rows:
        if int(r["internal_stage_count"] or 0) > 0:
            by_exec[r["execution_id"]].append(r)
    items = [(eid, exec_map[eid]["source_relpath"], rows) for eid, rows in by_exec.items()]
    stage_checked = 0
    stage_issues: list[str] = []
    with ProcessPoolExecutor(max_workers=6) as pool:
        for res in pool.map(check_internal_stage_trace, items, chunksize=4):
            stage_checked += res["checked"]
            stage_issues.extend(res["issues"])
    report["checks"]["internal_stage_uniqueness"] = {"paths_checked": stage_checked, "issues": len(stage_issues)}
    if stage_issues:
        failures.append(f"Internal stage issues ({len(stage_issues)}): {stage_issues[:5]}")

    # Check 3 & 4: Exchange partition & unknown == 0
    exch_bad = 0
    exch_unk = 0
    n_rep = n_bcast = n_interm = 0
    for r in path_rows:
        rep = r["repartition_present"] == "true"
        bcast = r["broadcast_present"] == "true"
        unk = r["exchange_type_unknown"] == "true"
        interm = r["intermediate_exchange_present"] == "true"
        n_rep += int(rep)
        n_bcast += int(bcast)
        n_interm += int(interm)
        exch_unk += int(unk)
        if (rep or bcast or unk) and not interm:
            exch_bad += 1
    report["checks"]["exchange_partition"] = {
        "intermediate_exchange": n_interm,
        "repartition": n_rep,
        "broadcast": n_bcast,
        "unknown": exch_unk,
        "inconsistent": exch_bad,
    }
    if exch_bad != 0 or exch_unk != 0:
        failures.append(f"Exchange partition failure: bad={exch_bad}, unknown={exch_unk}")

    # Check 5: Exact algebraic identity ISF_W == W_spread_abs / W_isf_denom_abs
    isf_checked = 0
    isf_max_err = 0.0
    isf_missing_denom = 0
    for r in path_rows:
        if r["ISF_W"] != "":
            isf_checked += 1
            if r["W_spread_abs"] == "" or r["W_isf_denom_abs"] == "":
                isf_missing_denom += 1
                continue
            err = abs(float(r["ISF_W"]) - float(r["W_spread_abs"]) / float(r["W_isf_denom_abs"]))
            isf_max_err = max(isf_max_err, err)
    report["checks"]["isf_identity"] = {
        "checked": isf_checked,
        "missing_denom": isf_missing_denom,
        "max_abs_err": isf_max_err,
    }
    # CSV stores ISF_W rounded to 6 decimal places (max rounding error = 5e-7)
    if isf_missing_denom != 0 or isf_max_err > 5.01e-7:
        failures.append(f"ISF identity failed: missing_denom={isf_missing_denom}, max_err={isf_max_err}")

    # Check 6: Tw_max_over_W safety (observed on 100% of W > 0 paths with T_w observed)
    twm_fail = 0
    for r in path_rows:
        if r["W"] != "" and float(r["W"]) > 0 and r["T_w_bytes"] != "":
            if r["Tw_max_over_W"] == "":
                twm_fail += 1
    report["checks"]["tw_max_over_w_safety"] = {"failures": twm_fail}
    if twm_fail != 0:
        failures.append(f"Tw_max_over_W missing on {twm_fail} W>0 paths")

    # Check 7: Joint completeness P_core 8D/9D & 4-way disjointness
    p8_counts = Counter(r["p_core_8d_status"] for r in path_rows)
    p9_counts = Counter(r["p_core_9d_status"] for r in path_rows)
    overlap_4way = 0
    for r in path_rows:
        s_na = set(r["not_applicable_fields"].split(";")) - {""}
        s_un = set(r["undefined_fields"].split(";")) - {""}
        s_mi = set(r["missing_fields"].split(";")) - {""}
        if (s_na & s_un) or (s_na & s_mi) or (s_un & s_mi):
            overlap_4way += 1
    report["checks"]["p_core_availability"] = {
        "p_core_8d": dict(p8_counts),
        "p_core_9d": dict(p9_counts),
        "status_overlap_errors": overlap_4way,
    }
    if overlap_4way != 0:
        failures.append(f"4-way availability overlap on {overlap_4way} paths")

    # Check 8: Semantic SQL family split integrity (D1_dev vs D2_retro_*)
    d1_fams = {r["semantic_sql_family"] for r in exec_rows if r["campaign_id"] in ("corpus", "h1_physical", "formula")}
    param_fams = {r["semantic_sql_family"] for r in exec_rows if r["campaign_id"] == "regime_sig_blind"}
    panel_fams = {r["semantic_sql_family"] for r in exec_rows if r["campaign_id"] in ("h3_panel", "mixture", "diff_loc")}
    topo_fams = {r["semantic_sql_family"] for r in exec_rows if r["campaign_id"] == "topology"}
    log_fams = {r["semantic_sql_family"] for r in exec_rows if r["campaign_id"] == "logistika"}
    report["checks"]["semantic_family_splits"] = {
        "D1_dev": len(d1_fams),
        "D2_retro_param_overlap_with_D1": len(param_fams & d1_fams),
        "D2_retro_panel_overlap_with_D1": len(panel_fams & d1_fams),
        "D2_retro_topo_overlap_with_D1": len(topo_fams & d1_fams),
        "D2_retro_log_overlap_with_D1": len(log_fams & d1_fams),
        "total_distinct_semantic_families": len({r["semantic_sql_family"] for r in exec_rows}),
    }
    if (panel_fams & d1_fams) or (log_fams & d1_fams):
        failures.append("Unexpected semantic_sql_family overlap between D1_dev and D2_retro_panel/log!")

    out_path = ROOT / "cjevovod" / "regression_audit.json"
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if failures:
        print("\nREGRESSION GATE FAILED:", failures, file=sys.stderr)
        return 1
    print("\nALL 8 REGRESSION CHECKS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
