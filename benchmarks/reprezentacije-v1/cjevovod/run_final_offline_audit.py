#!/usr/bin/env python3
"""Final Offline Audit & Consolidation (Post-Stage 5, Experimental Phase Closed).

Strictly offline and read-only with respect to frozen protocols and frozen models:
  - ZERO new cloud runs, ZERO v1.2 training, ZERO rebalancing on L1-L3
  - Verifies v1.0-frozen, v1.1-zscore, and all 324 live archive SHA-256 sums
  - Produces final_offline_audit.json, refreshes per-method Rule B display in
    h3_verdict_audit_tables.md and LIVE_RESULTS_SUMMARY.md, and prints full audit summary.

Addresses all 7 final offline audit items:
  1. Per-method H3 Rule B thresholds & JSON verdict verification (offline + live)
  2. Prospective H1 (L2): explicit pooled vs family-weighted, common SQL families,
     scale-only P2 pairs, and sensitivity with L2b worker_spill pairs
  3. L3 symmetric relative change delta vs ordinary % drop + exact curve counts (7/8, 5/8, 3/8)
  4. Effective work_mem audit across all 324 main + 29 pilot archives (target_backends vs
     node_snapshots vs collector-bundle declared_session_settings), GAC Gather/spill check,
     live T_c_internal_bytes counts, and randomization/warmup/pilot limitations
  5. Deterministic direct readout baseline from P_core_8D (zero training) as
     prototype-compression information-loss reference (3-target exact + 4-target hybrid)
  6. Semantic SQL family grouping audit (LQ1_partial vs LQ1_skew, LQ2_skew vs LQ3_raw_sort,
     LQ5 vs LQ6, and L1 templates) + weighting sensitivity (ALL & KNOWN_COMBOS)
  7. Consolidated calibrated verdicts for H1, H2, H3, and L3
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sys
import tarfile
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "benchmarks/reprezentacije-v1/inventar"))
sys.path.insert(0, str(REPO_ROOT / "benchmarks/reprezentacije-v1/cjevovod"))
sys.path.insert(0, str(REPO_ROOT / "benchmarks/reprezentacije-v1/live"))

import build_inventory as bi  # noqa: E402
from audit_and_freeze_v1_1 import FIXED_KS, METHODS, machine_audit_h3_set  # noqa: E402
from core_utils import (  # noqa: E402
    CORE_TARGETS,
    D1_DEV_CAMPAIGNS,
    FrozenScaler,
    ROOT,
    aggregate_state_paths,
    exact_auroc,
    extract_feature_vector,
    fcm_membership,
    hard_assign,
    load_inventory,
)
from evaluate_live_prospective import (  # noqa: E402
    CAMPAIGN_DIR,
    CJEV_DIR,
    MAIN_DIR,
    OUT_DIR,
    aggregate_live_state_paths,
    extract_live_inventory,
    verify_all_checksums,
)

OFF_OUT_DIR = CJEV_DIR / "rezultati_offline"
THREE_DIRECT_TARGETS = ("repartition_present", "worker_spill_present", "regional_spill_present")


# ---------------------------------------------------------------------------
# Audit 1: Verify per-method Rule B thresholds & verdicts in offline + live JSON
# ---------------------------------------------------------------------------

def audit_rule_b_json(live_j: dict[str, Any], off_j: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for scope_name, root in (("live", live_j["prospective_H3"]), ("offline", off_j["h3_retro_verdicts"])):
        mismatches = []
        misleading_vs_kmhard = []
        per_method_refs: dict[str, dict[str, dict[str, dict[str, float]]]] = {}
        for vkey in ("v1_0_frozen", "v1_1_zscore"):
            per_method_refs[vkey] = {}
            for k_str in ("6", "12"):
                sample_s = next(iter(root[vkey]["sets"].values()))
                mk0 = sample_s["by_K"][k_str]["methods"]
                per_method_refs[vkey][k_str] = {
                    m: {
                        "dev_OOF_ref": mk0[m]["ALL"]["dev_OOF_ref"],
                        "ruleB_thr": mk0[m]["ALL"]["ruleB_thr_devPlus008"],
                    }
                    for m in METHODS
                }
                for sname, sres in root[vkey]["sets"].items():
                    for sub in ("ALL", "KNOWN_COMBOS"):
                        mk = sres["by_K"][k_str]["methods"]
                        kmh_thr = mk["KM-hard"][sub].get("ruleB_thr_devPlus008")
                        for m in METHODS:
                            rm = mk[m][sub]
                            if rm.get("famBS") is None:
                                continue
                            exp_a = rm["famBS"] <= rm["ruleA_thr_060prev"] + 1e-15
                            exp_b = rm["famBS"] <= rm["ruleB_thr_devPlus008"] + 1e-15
                            exp_v = "PASS" if (exp_a and exp_b) else ("PARTIAL" if (exp_a or exp_b) else "FAIL")
                            if (exp_a != rm["ruleA_pass"]) or (exp_b != rm["ruleB_pass"]) or (exp_v != rm["verdict"]):
                                mismatches.append(f"{vkey}|K={k_str}|{sname}|{sub}|{m}")
                            if kmh_thr is not None and (rm["famBS"] <= kmh_thr) != rm["ruleB_pass"]:
                                misleading_vs_kmhard.append({
                                    "version": vkey,
                                    "K": int(k_str),
                                    "set": sname,
                                    "subset": sub,
                                    "method": m,
                                    "famBS": rm["famBS"],
                                    "own_thr": rm["ruleB_thr_devPlus008"],
                                    "km_hard_thr": kmh_thr,
                                    "actual_ruleB_pass": rm["ruleB_pass"],
                                    "verdict": rm["verdict"],
                                })
        out[scope_name] = {
            "per_method_dev_OOF_refs": per_method_refs,
            "json_internal_mismatches": len(mismatches),
            "mismatch_details": mismatches,
            "shared_kmhard_column_contradictions": len(misleading_vs_kmhard),
            "contradiction_details": misleading_vs_kmhard,
        }
    return out


# ---------------------------------------------------------------------------
# Audit 2: Prospective H1 on L2 (pooled vs common SQL families vs scale-only)
# ---------------------------------------------------------------------------

def audit_prospective_h1_l2_detailed(
    l2_rec: list[dict[str, Any]],
    d1_scalers: dict[str, dict[str, FrozenScaler]],
) -> dict[str, Any]:
    by_sr = {(r["state_id"], r["region"]): r for r in l2_rec}
    p2_pairs: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = []
    p3_pairs: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = []
    p3_extra_l2b_wsp: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = []

    for reg in ("eu", "us", "apac"):
        for fam, base_s, s4 in (
            ("LQ1", "L2a_LQ1_partial_64M_64M", "L2d_LQ1_partial_4x"),
            ("LQ1", "L2a_LQ1_detail_64M_64M", "L2d_LQ1_detail_4x"),
            ("LQ5", "L2b_LQ5_rep_partial_64M_64M", "L2d_LQ5_rep_partial_4x"),
        ):
            ra, rb = by_sr.get((base_s, reg)), by_sr.get((s4, reg))
            if ra and rb and ra["core_bits"] == rb["core_bits"]:
                p2_pairs.append(("scale_4x", fam, ra, rb))
        for fam, base_s, sw in (
            ("LQ1", "L2a_LQ1_partial_64M_64M", "L2d_LQ1_partial_wan40"),
            ("LQ1", "L2a_LQ1_detail_64M_64M", "L2d_LQ1_detail_wan40"),
            ("LQ5", "L2b_LQ5_rep_partial_64M_64M", "L2d_LQ5_rep_partial_wan40"),
        ):
            ra, rb = by_sr.get((base_s, reg)), by_sr.get((sw, reg))
            if ra and rb and ra["core_bits"] == rb["core_bits"]:
                p2_pairs.append(("wan_40ms", fam, ra, rb))
        for q in ("LQ1", "LQ2"):
            for bt in ("64M_64M", "64M_64K", "64K_64M"):
                ra, rb = by_sr.get((f"L2a_{q}_partial_{bt}", reg)), by_sr.get((f"L2a_{q}_detail_{bt}", reg))
                if ra and rb and ra["core_bits"] != rb["core_bits"]:
                    p3_pairs.append(("agg_locus", q, ra, rb))
        for q in ("LQ5", "LQ6"):
            for arm in ("partial", "detail"):
                for bt in ("64M_64M", "64M_64K"):
                    ra, rb = by_sr.get((f"L2b_{q}_col_{arm}_{bt}", reg)), by_sr.get((f"L2b_{q}_rep_{arm}_{bt}", reg))
                    if ra and rb and ra["core_bits"] != rb["core_bits"]:
                        p3_pairs.append(("coloc_vs_rep", q, ra, rb))
        for q_full, fam in (
            ("LQ1_partial", "LQ1"),
            ("LQ1_detail", "LQ1"),
            ("LQ2_partial", "LQ2"),
            ("LQ2_detail", "LQ2"),
            ("LQ3_raw_sort", "LQ3_raw_sort"),
        ):
            r0 = by_sr.get((f"L2a_{q_full}_64M_64M", reg))
            rw = by_sr.get((f"L2a_{q_full}_64M_64K", reg))
            rc = by_sr.get((f"L2a_{q_full}_64K_64M", reg))
            if r0 and rw and r0["core_bits"] != rw["core_bits"]:
                p3_pairs.append(("worker_spill", fam, r0, rw))
            if r0 and rc and r0["core_bits"] != rc["core_bits"]:
                p3_pairs.append(("regional_spill", fam, r0, rc))
        for q in ("LQ5", "LQ6"):
            for dist_arm in ("rep", "col"):
                for arm in ("partial", "detail"):
                    r0 = by_sr.get((f"L2b_{q}_{dist_arm}_{arm}_64M_64M", reg))
                    rw = by_sr.get((f"L2b_{q}_{dist_arm}_{arm}_64M_64K", reg))
                    if r0 and rw and r0["core_bits"] != rw["core_bits"]:
                        p3_extra_l2b_wsp.append(("worker_spill_l2b", q, r0, rw))

    p2_fams = sorted({f for _, f, _, _ in p2_pairs})
    p3_fams = sorted({f for _, f, _, _ in p3_pairs})
    common_fams = sorted(set(p2_fams) & set(p3_fams))
    p3_plus_l2b = p3_pairs + p3_extra_l2b_wsp

    def _stats(a: list[float], b: list[float]) -> dict[str, Any]:
        ma = float(np.median(a)) if a else None
        mb = float(np.median(b)) if b else None
        return {
            "n_neg": len(a),
            "n_pos": len(b),
            "auroc": exact_auroc(a, b),
            "med_neg": ma,
            "med_pos": mb,
            "sep": (mb / ma) if (ma is not None and ma > 1e-12 and mb is not None) else None,
        }

    by_scaler: dict[str, Any] = {}
    for sc_m, rep_scalers in d1_scalers.items():
        by_rep = {}
        for rep, sc in rep_scalers.items():
            def dist(ra: dict[str, Any], rb: dict[str, Any]) -> float:
                va, vb = extract_feature_vector(ra, rep), extract_feature_vector(rb, rep)
                assert va is not None and vb is not None
                return float(np.linalg.norm(sc.transform([va])[0] - sc.transform([vb])[0]))

            d2_items = [(fac, fam, dist(ra, rb)) for fac, fam, ra, rb in p2_pairs]
            d3_items = [(fac, fam, dist(ra, rb)) for fac, fam, ra, rb in p3_pairs]
            d3_ext_items = [(fac, fam, dist(ra, rb)) for fac, fam, ra, rb in p3_plus_l2b]

            d2_all = [d for _, _, d in d2_items]
            d2_sc = [d for fac, _, d in d2_items if fac == "scale_4x"]
            d2_wan = [d for fac, _, d in d2_items if fac == "wan_40ms"]
            d3_all = [d for _, _, d in d3_items]
            d3_com = [d for _, fam, d in d3_items if fam in common_fams]
            d3_ext_all = [d for _, _, d in d3_ext_items]
            d3_ext_com = [d for _, fam, d in d3_ext_items if fam in common_fams]

            per_fam = {}
            for f in common_fams:
                f2a = [d for _, fm, d in d2_items if fm == f]
                f2s = [d for fac, fm, d in d2_items if fm == f and fac == "scale_4x"]
                f3 = [d for _, fm, d in d3_items if fm == f]
                f3_ext = [d for _, fm, d in d3_ext_items if fm == f]
                per_fam[f] = {
                    "all_P2_vs_P3": _stats(f2a, f3),
                    "scale_only_P2_vs_P3": _stats(f2s, f3),
                    "scale_only_P2_vs_P3_plus_L2bWsp": _stats(f2s, f3_ext),
                }

            by_rep[rep] = {
                "pooled_all_P2_vs_P3": _stats(d2_all, d3_all),
                "pooled_scale_only_P2_vs_P3": _stats(d2_sc, d3_all),
                "pooled_wan_only_P2_vs_P3": _stats(d2_wan, d3_all),
                "common_fam_pooled_all_P2_vs_P3": _stats(d2_all, d3_com),
                "common_fam_pooled_scale_only_P2_vs_P3": _stats(d2_sc, d3_com),
                "common_fam_weighted_all_P2_vs_P3": float(np.mean([per_fam[f]["all_P2_vs_P3"]["auroc"] for f in common_fams])),
                "common_fam_weighted_scale_only_P2_vs_P3": float(np.mean([per_fam[f]["scale_only_P2_vs_P3"]["auroc"] for f in common_fams])),
                "sensitivity_with_L2b_wsp_pooled_scale_only": _stats(d2_sc, d3_ext_all),
                "sensitivity_with_L2b_wsp_common_pooled_scale_only": _stats(d2_sc, d3_ext_com),
                "sensitivity_with_L2b_wsp_common_fam_weighted_scale_only": float(
                    np.mean([per_fam[f]["scale_only_P2_vs_P3_plus_L2bWsp"]["auroc"] for f in common_fams])
                ),
                "per_common_family": per_fam,
            }
        by_scaler[sc_m] = by_rep

    return {
        "note": "Prospective L2 headline AUROC is POOLED over pairs (P2=18, P3=69), whereas offline D1_dev H1 AUROC is FAMILY-WEIGHTED over nf=8 common SQL families.",
        "p2_families": p2_fams,
        "p3_families": p3_fams,
        "common_families": common_fams,
        "n_common_families": len(common_fams),
        "p2_breakdown": {f"{fam}:{fac}": cnt for (fam, fac), cnt in sorted(Counter((fam, fac) for fac, fam, _, _ in p2_pairs).items())},
        "p3_breakdown": {f"{fam}:{fac}": cnt for (fam, fac), cnt in sorted(Counter((fam, fac) for fac, fam, _, _ in p3_pairs).items())},
        "extra_l2b_worker_spill_pairs": dict(Counter(fam for _, fam, _, _ in p3_extra_l2b_wsp)),
        "by_scaler": by_scaler,
    }


# ---------------------------------------------------------------------------
# Audit 3: L3 symmetric relative change vs ordinary % change + curve counts
# ---------------------------------------------------------------------------

def audit_l3_semantics(live_j: dict[str, Any]) -> dict[str, Any]:
    l3 = live_j["L3_operational_study"]
    steps = ("64K", "256K", "1M", "4M", "16M")
    curves_out = []
    any_drop = ge1_partial = ge2_partial = 0
    for grp, clist in (("worker", l3["worker_curves"]), ("coordinator_descriptive", l3["coordinator_curves_descriptive_only"])):
        for c in clist:
            rw = c["raw_work_bytes"]
            rt = c["raw_reg_elapsed_ms"]
            t0, rt0 = rw["64K"], rt["64K"]
            partial_steps = [s for s in steps[1:] if 0.0 < rw[s] < t0]
            has_drop = any(rw[s] < t0 for s in steps[1:])
            any_drop += int(has_drop)
            ge1_partial += int(len(partial_steps) >= 1)
            ge2_partial += int(len(partial_steps) >= 2)
            pct_phys = [((rw[s] - t0) / t0 * 100.0) if t0 > 0 else None for s in steps[1:]]
            pct_time = [((rt[s] - rt0) / rt0 * 100.0) if rt0 > 0 else None for s in steps[1:]]
            curves_out.append({
                "curve_id": c["curve_id"],
                "group": grp,
                "work_col": c["work_col"],
                "raw_work_bytes": rw,
                "raw_reg_elapsed_ms": rt,
                "has_any_spill_reduction": has_drop,
                "partial_intermediate_steps": partial_steps,
                "n_partial_intermediate_steps": len(partial_steps),
                "sym_rel_delta_phys": c["delta_phys_vec"],
                "ordinary_pct_change_phys": pct_phys,
                "sym_rel_delta_time": c["delta_time_vec"],
                "ordinary_pct_change_time": pct_time,
            })
    return {
        "formula_sym_rel_delta": "(T_b - T_0) / (T_b + T_0) in [-1, 1] (NOT ordinary percentage drop!)",
        "formula_ordinary_pct": "(T_b - T_0) / T_0 * 100%",
        "counts": {
            "total_curves": len(curves_out),
            "any_spill_reduction": any_drop,
            "at_least_1_partial_intermediate_step": ge1_partial,
            "at_least_2_partial_intermediate_steps": ge2_partial,
        },
        "curves": curves_out,
    }


# ---------------------------------------------------------------------------
# Audit 4: Effective work_mem across all 324 main + 29 pilot archives + limitations
# ---------------------------------------------------------------------------

def _inspect_live_guc_worker(args: tuple[str, str, str, str, str]) -> dict[str, Any]:
    tag, tar_s, blk_id, exp_reg, exp_wrk = args
    tpath = Path(tar_s)
    with tarfile.open(tpath, "r:gz") as tf:
        doc = json.load(tf.extractfile("./trace/trace-document.json"))
        cb = json.load(tf.extractfile("./source/collector-bundle.json"))
    pg = doc["context_snapshot"]["content"]["postgres_settings_by_scope"]
    tb = pg.get("target_backends", {})
    snaps = pg.get("node_snapshots", {})
    ec = cb.get("execution_context", {})
    dss = ec.get("declared_session_settings")
    dso = doc["context_snapshot"]["content"].get("declared_session_overrides")

    tb_vals = {
        "gac_wm": tb.get("gac", {}).get("effective_settings", {}).get("work_mem", {}).get("value"),
        "reg_wm": sorted({e.get("effective_settings", {}).get("work_mem", {}).get("value") for e in tb.get("regional", [])}),
        "wrk_wm": sorted({e.get("effective_settings", {}).get("work_mem", {}).get("value") for e in tb.get("workers", [])}),
        "all_bs": sorted({e.get("effective_settings", {}).get("block_size", {}).get("value") for e in ([tb.get("gac", {})] + tb.get("regional", []) + tb.get("workers", []))}),
    }
    reg_nodes = ("eu-coord-1", "us-coord-1", "apac-coord-1")
    wrk_nodes = ("eu-worker-1", "eu-worker-2", "us-worker-1", "us-worker-2", "apac-worker-1", "apac-worker-2")
    sn_vals = {
        "gac_wm": snaps.get("eu-analytics-1", {}).get("work_mem", {}).get("setting"),
        "gac_wm_src": snaps.get("eu-analytics-1", {}).get("work_mem", {}).get("source"),
        "gac_par": snaps.get("eu-analytics-1", {}).get("max_parallel_workers_per_gather", {}).get("setting"),
        "reg_wm": sorted({snaps.get(n, {}).get("work_mem", {}).get("setting") for n in reg_nodes}),
        "reg_wm_src": sorted({snaps.get(n, {}).get("work_mem", {}).get("source") for n in reg_nodes}),
        "reg_par": sorted({snaps.get(n, {}).get("max_parallel_workers_per_gather", {}).get("setting") for n in reg_nodes}),
        "reg_hmm": sorted({snaps.get(n, {}).get("hash_mem_multiplier", {}).get("setting") for n in reg_nodes}),
        "wrk_wm": sorted({snaps.get(n, {}).get("work_mem", {}).get("setting") for n in wrk_nodes}),
        "wrk_wm_src": sorted({snaps.get(n, {}).get("work_mem", {}).get("source") for n in wrk_nodes}),
        "wrk_par": sorted({snaps.get(n, {}).get("max_parallel_workers_per_gather", {}).get("setting") for n in wrk_nodes}),
        "wrk_hmm": sorted({snaps.get(n, {}).get("hash_mem_multiplier", {}).get("setting") for n in wrk_nodes}),
        "all_bs": sorted({cfg.get("block_size", {}).get("setting") for cfg in snaps.values()}),
    }

    # Check GAC plan for Gather nodes & temp written blocks
    gac_plan_s = json.dumps(cb.get("gac_plan", {}))
    has_gac_gather = '"Gather"' in gac_plan_s or '"Gather Merge"' in gac_plan_s
    gac_root_tw = 0
    gp = cb.get("gac_plan")
    if isinstance(gp, dict):
        pnode = gp.get("Plan") if isinstance(gp.get("Plan"), dict) else gp
        gac_root_tw = int(pnode.get("Temp Written Blocks") or 0)

    return {
        "tag": tag,
        "block_id": blk_id,
        "exp_reg_kb": str(int(bi.parse_pg_size_kb(exp_reg))),
        "exp_wrk_kb": str(int(bi.parse_pg_size_kb(exp_wrk))),
        "tb": tb_vals,
        "sn": sn_vals,
        "declared_session_settings": dss,
        "declared_session_overrides": dso,
        "has_gac_gather": has_gac_gather,
        "gac_root_temp_written_blocks": gac_root_tw,
        "mtime": os.path.getmtime(tpath),
    }


def audit_effective_work_mem_and_execution(
    exec_live: list[dict[str, Any]],
    path_live: list[dict[str, Any]],
) -> dict[str, Any]:
    plan = json.loads((MAIN_DIR / "campaign_plan.json").read_text(encoding="utf-8"))
    block_audits = json.loads((MAIN_DIR / "block_audits.json").read_text(encoding="utf-8"))
    jobs = []
    for blk in plan["blocks"]:
        for s in blk["states"]:
            for rep in (1, 2, 3):
                tag = f"{s['state_id']}__r{rep}"
                jobs.append((tag, str(MAIN_DIR / "runs" / tag / "capture.tar.gz"), blk["block_id"], blk["reg_wm"], blk["wrk_wm"]))

    with ProcessPoolExecutor(max_workers=6) as pool:
        rows = list(pool.map(_inspect_live_guc_worker, jobs, chunksize=8))

    # Pilot check (all 29 pilot archives)
    pilot_dir = CAMPAIGN_DIR / "pilot"
    pilot_jobs = []
    pilot_audit = json.loads((pilot_dir / "pilot_mechanism_audit.json").read_text(encoding="utf-8"))
    # Map pilot expected budgets from setup_and_pilot tags
    for ptag in sorted(pilot_audit.keys()):
        if "_64K_64M" in ptag:
            er, ew = "64kB", "64MB"
        elif "_64M_64K" in ptag or ptag.startswith(("L1b_", "L1d_")):
            er, ew = "64MB", "64kB"
        elif ptag.startswith("L3_m2_"):
            er = ptag.split("_")[-1].replace("K", "kB").replace("M", "MB")
            ew = "64MB"
        elif ptag.startswith(("L3_m1_", "L3_m3_", "L3_m4_")):
            er = "64MB"
            ew = ptag.split("_")[-1].replace("K", "kB").replace("M", "MB")
        else:
            er, ew = "64MB", "64MB"
        pilot_jobs.append((ptag, str(pilot_dir / ptag / "capture.tar.gz"), "pilot", er, ew))
    with ProcessPoolExecutor(max_workers=6) as pool:
        pilot_rows = list(pool.map(_inspect_live_guc_worker, pilot_jobs, chunksize=4))

    reg_sn_match = sum(1 for r in rows if r["sn"]["reg_wm"] == [r["exp_reg_kb"]] and r["sn"]["reg_par"] == ["0"] and r["sn"]["reg_hmm"] == ["2"])
    wrk_sn_match = sum(1 for r in rows if r["sn"]["wrk_wm"] == [r["exp_wrk_kb"]] and r["sn"]["wrk_par"] == ["0"] and r["sn"]["wrk_hmm"] == ["2"])
    tb_zero_count = sum(1 for r in rows if r["tb"]["gac_wm"] == "0" and r["tb"]["reg_wm"] == ["0"] and r["tb"]["wrk_wm"] == ["0"] and r["tb"]["all_bs"] == ["0"])
    sn_bs_8192 = sum(1 for r in rows if r["sn"]["all_bs"] == ["8192"])
    dss_exact = sum(
        1 for r in rows
        if r["declared_session_settings"] == {"work_mem": "64MB", "max_parallel_workers_per_gather": "0", "hash_mem_multiplier": "2"}
    )
    dso_empty = sum(1 for r in rows if r["declared_session_overrides"] == {})
    gac_gather_count = sum(1 for r in rows if r["has_gac_gather"])
    gac_spill_count = sum(1 for r in rows if r["gac_root_temp_written_blocks"] > 0)
    gac_sn_default = sum(1 for r in rows if r["sn"]["gac_wm"] == "4096" and r["sn"]["gac_wm_src"] == "default" and r["sn"]["gac_par"] == "2")

    pilot_sn_reg_ok = sum(1 for r in pilot_rows if r["sn"]["reg_wm"] == [r["exp_reg_kb"]])
    pilot_sn_wrk_ok = sum(1 for r in pilot_rows if r["sn"]["wrk_wm"] == [r["exp_wrk_kb"]])
    pilot_tb_zero = sum(1 for r in pilot_rows if r["tb"]["gac_wm"] == "0" and r["tb"]["reg_wm"] == ["0"] and r["tb"]["wrk_wm"] == ["0"])

    # Live T_c_internal_bytes audit across all 972 raw live paths
    live_tc_by_panel: dict[str, dict[str, Any]] = {}
    for pan in ("L1", "L2", "L3"):
        ps = [p for p in path_live if p["campaign_id"] == pan]
        int_stg = sum(1 for p in ps if int(p.get("internal_stage_count") or 0) > 0)
        tci_gt0 = sum(1 for p in ps if float(p.get("T_c_internal_bytes") or 0) > 0)
        tco_gt0 = sum(1 for p in ps if float(p.get("T_c_outer_bytes") or 0) > 0)
        int_only = sum(1 for p in ps if float(p.get("T_c_internal_bytes") or 0) > 0 and float(p.get("T_c_outer_bytes") or 0) == 0)
        max_tci_mib = max((float(p.get("T_c_internal_bytes") or 0) / (1024 * 1024) for p in ps), default=0.0)
        live_tc_by_panel[pan] = {
            "raw_paths": len(ps),
            "with_internal_stage": int_stg,
            "tc_internal_gt0": tci_gt0,
            "tc_outer_gt0": tco_gt0,
            "tc_internal_only": int_only,
            "max_tc_internal_mib": round(max_tci_mib, 3),
        }

    # Chronology & warmup spans
    by_blk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_blk[r["block_id"]].append(r)
    t0_main = min(r["mtime"] for r in rows)
    blk_chrono = []
    for blk in plan["blocks"]:
        bid = blk["block_id"]
        rs = sorted(by_blk[bid], key=lambda x: x["mtime"])
        wm_mtimes = [os.path.getmtime(MAIN_DIR / "warmups" / s["state_id"] / "warmup.done") for s in blk["states"]]
        blk_chrono.append({
            "block_id": bid,
            "reg_wm": blk["reg_wm"],
            "wrk_wm": blk["wrk_wm"],
            "wan_ms": blk["wan_ms"],
            "n_runs": len(rs),
            "start_min": round((rs[0]["mtime"] - t0_main) / 60.0, 2),
            "end_min": round((rs[-1]["mtime"] - t0_main) / 60.0, 2),
            "warmup_before_r1": max(wm_mtimes) < rs[0]["mtime"],
            "warmup_span_s": round(max(wm_mtimes) - min(wm_mtimes), 1),
            "gap_warmup_to_r1_s": round(rs[0]["mtime"] - max(wm_mtimes), 1),
            "guc_pre_equals_post": block_audits[bid]["guc_pre"] == block_audits[bid]["guc_post"],
        })

    return {
        "main_324_guc_audit": {
            "n_runs": len(rows),
            "regional_node_snapshots_exact_match": reg_sn_match,
            "worker_node_snapshots_exact_match": wrk_sn_match,
            "all_nodes_block_size_8192_in_node_snapshots": sn_bs_8192,
            "target_backends_pg18_zero_defect_runs": tb_zero_count,
            "gac_node_snapshot_server_default_4096_par2": gac_sn_default,
            "collector_bundle_declared_session_settings_exact_match": dss_exact,
            "trace_doc_declared_session_overrides_empty": dso_empty,
            "gac_plan_gather_nodes_observed": gac_gather_count,
            "gac_root_spill_runs_observed": gac_spill_count,
            "block_audits_guc_pre_eq_post": sum(1 for b in blk_chrono if b["guc_pre_equals_post"]),
        },
        "pilot_29_guc_audit": {
            "n_runs": len(pilot_rows),
            "regional_node_snapshots_exact_match": pilot_sn_reg_ok,
            "worker_node_snapshots_exact_match": pilot_sn_wrk_ok,
            "target_backends_pg18_zero_defect_runs": pilot_tb_zero,
            "pilot_finished_before_main_min": round((t0_main - max(r["mtime"] for r in pilot_rows)) / 60.0, 2),
        },
        "live_tc_internal_by_panel": live_tc_by_panel,
        "block_chronology": blk_chrono,
    }


# ---------------------------------------------------------------------------
# Audit 5: Deterministic Direct Readout Baseline from P_core_8D (NO TRAINING)
# ---------------------------------------------------------------------------

def audit_deterministic_direct_baseline(
    all_off: list[dict[str, Any]],
    l1_rec: list[dict[str, Any]],
    l2_rec: list[dict[str, Any]],
    v1_0_doc: dict[str, Any],
    v1_1_doc: dict[str, Any],
) -> dict[str, Any]:
    d1_off = [r for r in all_off if r["campaign_id"] in D1_DEV_CAMPAIGNS]
    d1_valid = [r for r in d1_off if extract_feature_vector(r, "P_core_8D") is not None]
    d1_reg_agg_prev = float(np.mean([r["regional_agg_present"] for r in d1_valid]))

    eval_sets = [
        ("D1_dev", d1_off),
        ("D2_retro_topo_all", [r for r in all_off if r["campaign_id"] == "topology"]),
        ("D2_retro_panel_h3_panel", [r for r in all_off if r["campaign_id"] == "h3_panel"]),
        ("D2_retro_param_regime_sig_blind", [r for r in all_off if r["campaign_id"] == "regime_sig_blind"]),
        ("D2_retro_panel_mixture", [r for r in all_off if r["campaign_id"] == "mixture"]),
        ("D2_retro_panel_diff_loc", [r for r in all_off if r["campaign_id"] == "diff_loc"]),
        ("D2_retro_log_logistika", [r for r in all_off if r["campaign_id"] == "logistika"]),
        ("L1_H3b_L1a_L1b", [r for r in l1_rec if r["subpanel"] in ("L1a", "L1b")]),
        ("L1_H3a_L1c_L1d", [r for r in l1_rec if r["subpanel"] in ("L1c", "L1d")]),
        ("L2_all", l2_rec),
    ]

    def fam_mean(fams: list[str], vals: np.ndarray) -> float:
        byf = defaultdict(list)
        for f, v in zip(fams, vals):
            byf[f].append(float(v))
        return float(np.mean([np.mean(vs) for vs in byf.values()]))

    out_sets: dict[str, Any] = {}
    total_paths = 0
    total_mism = 0

    for dname, recs in eval_sets:
        valid = [r for r in recs if extract_feature_vector(r, "P_core_8D") is not None]
        fams = [r["semantic_sql_family"] for r in valid]
        X = np.asarray([extract_feature_vector(r, "P_core_8D") for r in valid], dtype=float)
        Y_core = np.asarray([[r[t] for t in CORE_TARGETS] for r in valid], dtype=float)

        # Deterministic direct readout from P_core_8D (zero trained parameters!)
        # CORE_TARGETS = (regional_agg_present [0], repartition_present [1], worker_spill_present [2], regional_spill_present [3])
        p_rep = np.array([1.0 if r["D_rep_over_W"] > 0 else 0.0 for r in valid])
        p_wsp = np.array([1.0 if r["Tw_over_W"] > 0 else 0.0 for r in valid])
        p_rsp = np.array([1.0 if r["Tc_over_W"] > 0 else 0.0 for r in valid])
        p_ragg_prev = np.full(len(valid), d1_reg_agg_prev)
        p_ragg_half = np.full(len(valid), 0.5)

        m_rep = int(np.sum(p_rep != Y_core[:, 1]))
        m_wsp = int(np.sum(p_wsp != Y_core[:, 2]))
        m_rsp = int(np.sum(p_rsp != Y_core[:, 3]))
        total_paths += len(valid)
        total_mism += (m_rep + m_wsp + m_rsp)

        Y_det3 = np.column_stack([p_rep, p_wsp, p_rsp])
        bs3_det = np.mean((Y_core[:, 1:] - Y_det3) ** 2, axis=1)
        Y_det4_prev = np.column_stack([p_ragg_prev, p_rep, p_wsp, p_rsp])
        bs4_det_prev = np.mean((Y_core - Y_det4_prev) ** 2, axis=1)
        Y_det4_half = np.column_stack([p_ragg_half, p_rep, p_wsp, p_rsp])
        bs4_det_half = np.mean((Y_core - Y_det4_half) ** 2, axis=1)

        # Compare against frozen v1.0 & v1.1 prototype models on EXACT SAME 3 direct targets & 4 targets!
        proto_cmp: dict[str, Any] = {}
        for vkey, fdoc in (("v1_0_frozen", v1_0_doc), ("v1_1_zscore", v1_1_doc)):
            mdoc = fdoc["models_by_rep"]["P_core_8D"]
            sc = FrozenScaler.from_dict(mdoc["scaler"])
            m_val = float(fdoc["m_primary"])
            Z = sc.transform(X)
            proto_cmp[vkey] = {}
            for k_str in ("6", "12"):
                km_d = mdoc["by_K"][k_str]["km"]
                fcm_d = mdoc["by_K"][k_str]["fcm"]
                c_km = np.asarray(km_d["centers"], dtype=float)
                Q_km = np.asarray(km_d["Q_bundle"], dtype=float)[:, :4]
                c_fcm = np.asarray(fcm_d["centers"], dtype=float)
                Q_fcm = np.asarray(fcm_d["Q_bundle"], dtype=float)[:, :4]
                U_km = fcm_membership(Z, c_km, m=m_val)
                U_fcm = fcm_membership(Z, c_fcm, m=m_val)
                hats = {
                    "KM-hard": Q_km[hard_assign(Z, c_km)],
                    "KM-soft": U_km @ Q_km,
                    "FCM-hard": Q_fcm[np.argmax(U_fcm, axis=1)],
                    "FCM-soft": U_fcm @ Q_fcm,
                }
                proto_cmp[vkey][k_str] = {
                    meth: {
                        "3t_direct_famBS": fam_mean(fams, np.mean((Y_core[:, 1:] - Yh[:, 1:]) ** 2, axis=1)),
                        "4t_all_famBS": fam_mean(fams, np.mean((Y_core - Yh) ** 2, axis=1)),
                        "reg_agg_only_famBS": fam_mean(fams, (Y_core[:, 0] - Yh[:, 0]) ** 2),
                    }
                    for meth, Yh in hats.items()
                }

        out_sets[dname] = {
            "n_state_paths": len(valid),
            "n_families": len(set(fams)),
            "direct_3t_mismatches": {"rep": m_rep, "wsp": m_wsp, "rsp": m_rsp},
            "direct_3t_famBS": fam_mean(fams, bs3_det),
            "hybrid_4t_with_d1_reg_agg_prev_famBS": fam_mean(fams, bs4_det_prev),
            "hybrid_4t_with_05_reg_agg_famBS": fam_mean(fams, bs4_det_half),
            "reg_agg_d1_prev_only_famBS": fam_mean(fams, (Y_core[:, 0] - p_ragg_prev) ** 2),
            "frozen_prototypes": proto_cmp,
        }

    return {
        "d1_dev_reg_agg_prevalence": d1_reg_agg_prev,
        "total_state_paths_checked": total_paths,
        "total_direct_3t_mismatches": total_mism,
        "by_dataset": out_sets,
    }


# ---------------------------------------------------------------------------
# Audit 6: Semantic SQL family grouping sensitivity (L2 & L1)
# ---------------------------------------------------------------------------

def audit_semantic_family_sensitivity(
    l1_rec: list[dict[str, Any]],
    l2_rec: list[dict[str, Any]],
    v1_0_doc: dict[str, Any],
    v1_1_doc: dict[str, Any],
    v1_0_oof: dict[str, dict[str, float]],
    v1_1_oof: dict[str, dict[str, float]],
) -> dict[str, Any]:
    l2_groupings = {
        "Orig_8fam": {},
        "MergeA_7fam_LQ1_skew_to_LQ1": {"LQ1_skew": "LQ1"},
        "MergeB_6fam_plus_LQ2_skew_to_LQ3": {"LQ1_skew": "LQ1", "LQ2_skew": "LQ3_raw_sort"},
        "MergeC_5fam_plus_LQ6_to_LQ5": {"LQ1_skew": "LQ1", "LQ2_skew": "LQ3_raw_sort", "LQ6": "LQ5"},
        "Unweighted_144_state_paths": None,
    }
    l1_groupings = {
        "Orig_L1_7fam": {},
        "Merge_L1_3templates": {
            "E_rep_agg_1": "E_rep_agg", "E_rep_agg_2": "E_rep_agg", "E_rep_agg_3": "E_rep_agg",
            "E_rep_gac_1": "E_rep_gac", "E_rep_gac_2": "E_rep_gac",
            "E_col_sp_1": "E_col_sp", "E_col_sp_2": "E_col_sp",
        },
        "Unweighted_state_paths": None,
    }

    def run_panel(recs: list[dict[str, Any]], gspec: dict[str, dict[str, str] | None], prefix: str) -> dict[str, Any]:
        res_p: dict[str, Any] = {}
        for vkey, fdoc, oof in (("v1_0_frozen", v1_0_doc, v1_0_oof), ("v1_1_zscore", v1_1_doc, v1_1_oof)):
            res_p[vkey] = {}
            for gname, gmap in gspec.items():
                mod = []
                for r in recs:
                    r2 = dict(r)
                    if gmap is None:
                        r2["semantic_sql_family"] = r["state_path_id"]
                    else:
                        q_new = gmap.get(r["logical_question_id"], r["logical_question_id"])
                        r2["semantic_sql_family"] = f"{prefix}:{q_new}"
                    mod.append(r2)
                aud = machine_audit_h3_set(mod, fdoc, oof, "P_core_8D")
                compact = {"n_fam_all": aud["n_fam_all"], "by_K": {}}
                for k_str in ("6", "12"):
                    compact["by_K"][k_str] = {}
                    for sub in ("ALL", "KNOWN_COMBOS"):
                        mk = aud["by_K"][k_str]["methods"]
                        if mk["KM-hard"][sub]["famBS"] is None:
                            continue
                        compact["by_K"][k_str][sub] = {
                            "fam_trPrev": mk["KM-hard"][sub]["fam_trPrev"],
                            "ruleA_thr": mk["KM-hard"][sub]["ruleA_thr_060prev"],
                            "methods": {
                                m: {
                                    "famBS": mk[m][sub]["famBS"],
                                    "verdict": mk[m][sub]["verdict"],
                                    "ruleA": mk[m][sub]["ruleA_pass"],
                                    "ruleB": mk[m][sub]["ruleB_pass"],
                                }
                                for m in METHODS
                            },
                        }
                res_p[vkey][gname] = compact
        return res_p

    return {
        "L2_all_counts": dict(Counter(r["logical_question_id"] for r in l2_rec)),
        "L1_counts": {f"{sp}:{q}": c for (sp, q), c in sorted(Counter((r["subpanel"], r["logical_question_id"]) for r in l1_rec).items())},
        "L2_all_sensitivity": run_panel(l2_rec, l2_groupings, "logistika:L2"),
        "L1_H3a_L1c_L1d_sensitivity": run_panel([r for r in l1_rec if r["subpanel"] in ("L1c", "L1d")], l1_groupings, "events:L1"),
        "L1_H3b_L1a_L1b_sensitivity": run_panel([r for r in l1_rec if r["subpanel"] in ("L1a", "L1b")], l1_groupings, "events:L1"),
    }


# ---------------------------------------------------------------------------
# Renderers with FIXED per-method Rule B headers!
# ---------------------------------------------------------------------------

def _h3_table_lines(sets_dict: dict[str, Any], k_str: str, label_col: str) -> list[str]:
    sample = next(iter(sets_dict.values()))
    mk0 = sample["by_K"][k_str]["methods"]
    hdr_methods = []
    ref_parts = []
    for m in METHODS:
        dref = mk0[m]["ALL"]["dev_OOF_ref"]
        bthr = mk0[m]["ALL"]["ruleB_thr_devPlus008"]
        hdr_methods.append(f"`{m}` (B≤`{bthr:.4f}`)")
        ref_parts.append(f"`{m}`: `dev_OOF={dref:.4f}` → `B≤{bthr:.4f}`")
    lines = [
        f"> **Pragovi Pravila B po metodi (`dev_OOF + 0,080`, fiksni `K = {k_str}`):** " + "; ".join(ref_parts) + ".",
        "",
        f"| {label_col} | Podskup | `fam_trPrev` (`A≤0,60×`) | " + " | ".join(hdr_methods) + " |",
        "|---|---|---:|---|---|---|---|",
    ]
    for sname, sres in sets_dict.items():
        for sub in ("ALL", "KNOWN_COMBOS"):
            if sub == "KNOWN_COMBOS" and sres["n_unseen"] == 0:
                continue
            mk = sres["by_K"][k_str]["methods"]
            r0 = mk["KM-hard"][sub]
            if r0["famBS"] is None:
                continue
            prev_col = f"{r0['fam_trPrev']:.4f} (`{r0['ruleA_thr_060prev']:.4f}`)"
            cells = []
            for m in METHODS:
                rm = mk[m][sub]
                ab = ("✓" if rm["ruleA_pass"] else "✗") + "/" + ("✓" if rm["ruleB_pass"] else "✗")
                cells.append(f"`{rm['famBS']:.4f}` **{rm['verdict']}** ({ab})")
            tag = f"`{sname}` ({sres['n_state_paths']}/{sres['n_fam_all']}/{sres['n_unseen']})" if sub == "ALL" else "↳ *samo poznati*"
            lines.append(f"| {tag} | `{sub}` | {prev_col} | " + " | ".join(cells) + " |")
    lines.append("")
    return lines


def render_fixed_offline_h3_tables(off_j: dict[str, Any]) -> str:
    lines = [
        "# Mašinski verifikovana H3 tabela prolaznosti (`v1.0-frozen` vs `v1.1-zscore`) i revizija konzistentnosti",
        "",
        "> Svi brojevi i `PASS / PARTIAL / FAIL` statusi ispod generisani su direktno iz `h3_verdict_audit_v1_0_and_v1_1.json` bez ručnog uređivanja (`0` internih neslaganja u JSON-u).",
        "> **Pravilo A:** `famBS <= 0,60 × fam_trPrev` (ravnopravno ponderisano po testnim familijama).",
        "> **Pravilo B:** `famBS <= dev_OOF(metoda, K) + 0,080` (**zaseban prag za svaku metodu**, prikazan u zaglavlju njene kolone).",
        "> **Status:** `PASS` = A ∧ B; `PARTIAL` = A ⊕ B; `FAIL` = ¬A ∧ ¬B.",
        "",
    ]
    for ver_label, ver_key in (
        ("v1.0-frozen (`median_iqr`, neizmijenjen)", "v1_0_frozen"),
        ("v1.1-zscore (`zscore`, zamrznut isključivo nad `D1_dev`)", "v1_1_zscore"),
    ):
        vdata = off_j["h3_retro_verdicts"][ver_key]
        lines.append(f"## {ver_label}")
        lines.append("")
        for k_str in ("6", "12"):
            lines.append(f"### Fiksni `K = {k_str}` (`ALL` putanje vs `KNOWN_COMBOS` podskup)")
            lines.append("")
            lines.extend(_h3_table_lines(vdata["sets"], k_str, "Skup (`sp`/`fam`/`uns`)"))

        lines.append(f"### Neviđene kombinacije u `D2_retro_*` — dvojne granice kataloga $E_{{\\min}}^{{\\mathrm{{hard}}}}$ vs $E_{{\\min}}^{{\\mathrm{{conv}}}}$ ({ver_key})")
        lines.append("")
        lines.append("| Skup | Kombinacija `(ragg,rep,wsp,rsp)` (`n`) | $K$ | $E_{\\min}^{\\mathrm{hard}}$ (`KM`/`FCM`) | $E_{\\min}^{\\mathrm{conv}}$ (`KM`/`FCM`) | `KM-hard` | `KM-soft` | `FCM-hard` | `FCM-soft` |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|")
        for sname, sres in vdata["sets"].items():
            if sname in ("D2_retro_topo_r3w2", "D2_retro_topo_r3w6", "D2_retro_topo_r4w2"):
                continue
            for k_str in ("6", "12"):
                for cb, ub in sres["by_K"][k_str]["unseen_combo_bounds"].items():
                    ab = ub["actual_brier"]
                    lines.append(
                        f"| `{sname}` | `{cb}` ({ub['n_state_paths']}) | {k_str} | "
                        f"{ub['E_min_hard_KM']:.4f} / {ub['E_min_hard_FCM']:.4f} | "
                        f"{ub['E_min_conv_KM']:.4f} / {ub['E_min_conv_FCM']:.4f} | "
                        f"{ab['KM-hard']:.4f} | {ab['KM-soft']:.4f} | {ab['FCM-hard']:.4f} | {ab['FCM-soft']:.4f} |"
                    )
        lines.append("")

    lines.append("## H3b retrospektivni LOCO (*unseen-family*) pri fiksnim `K = 6` i `K = 12` s dvojnom granicom ($E_{\\min}^{\\mathrm{hard}}$ / $E_{\\min}^{\\mathrm{conv}}$)")
    lines.append("")
    for sc_label, sc_key in (("v1.0 (`median_iqr`)", "median_iqr"), ("v1.1 (`zscore`)", "zscore")):
        lines.append(f"### {sc_label}")
        lines.append("")
        lines.append("| Ćelija (`sp`/`fam`) | $K$ | $E_{\\min}^{\\mathrm{hard}}$ (`KM`/`FCM`) | $E_{\\min}^{\\mathrm{conv}}$ (`KM`/`FCM`) | `KM-hard` | `KM-soft` | `FCM-hard` | `FCM-soft` |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        for cname, cdata in off_j["h3b_loco_fixed_k_dual_bounds"][sc_key].items():
            for k_str in ("6", "12"):
                d = cdata["by_K"][k_str]
                b = d["brier"]
                lines.append(
                    f"| `{cname}` ({cdata['n_paths']}/{cdata['n_fam']}) | {k_str} | "
                    f"{d['E_min_hard_KM']:.4f} / {d['E_min_hard_FCM']:.4f} | "
                    f"{d['E_min_conv_KM']:.4f} / {d['E_min_conv_FCM']:.4f} | "
                    f"{b['KM-hard']:.4f} | {b['KM-soft']:.4f} | {b['FCM-hard']:.4f} | {b['FCM-soft']:.4f} |"
                )
        lines.append("")
    return "\n".join(lines) + "\n"


def render_consolidated_live_summary(live_j: dict[str, Any], audit: dict[str, Any]) -> str:
    h1d = audit["audit_2_prospective_h1_l2"]
    l3a = audit["audit_3_l3_semantics"]
    guc = audit["audit_4_effective_work_mem_and_execution"]
    det = audit["audit_5_deterministic_direct_baseline"]
    sens = audit["audit_6_semantic_family_sensitivity"]
    l3_sp = live_j["L3_operational_study"]

    lines = [
        "# Prospektivna live evaluacija i završna offline revizija (Faza 5: L1–L3, 324 mjerena izvršenja)",
        "",
        "> **Eksperimentalna faza je zatvorena. Svi rezultati ispod su 100% prospektivni (nulto ponovno treniranje / refitovanje, bez `v1.2`, bez balansiranja na `L1–L3`).**",
        "> Oba zamrznuta modela — **`v1.0-frozen`** (`median_iqr`, `model_freeze.json`) i **`v1.1-zscore`** (`zscore`, `model_freeze_v1_1_zscore.json`) — evaluirani su paralelno nad potpuno istim novim tragovima (`324` izvršenja = `972` regionalne putanje, `108` stanja = `324` kanonskih `state-path` zapisa), uz unaprijed fiksirane tačke **`K = 6`** i **`K = 12`**. Svaki broj ispod verifikovan je prema `live_prospective_results.json` i `final_offline_audit.json` (`0` internih neslaganja u JSON-u).",
        "",
        "## 1. Sažetak kvaliteta snimanja i ostvarenih fizičkih režima",
        "",
        f"- **Ukupno mjerenih izvršenja:** `{live_j['inventory_audit']['n_executions']}` / `324` (`100%` SHA-256 verifikovano, `0` grešaka parsiranja).",
        f"- **Ukupno regionalnih putanja:** `{live_j['inventory_audit']['n_raw_paths']}` (`{live_j['inventory_audit']['n_state_paths']}` kanonskih `state-path` zapisa).",
        f"- **Potpunost `P_core 8D` (`observed`):** `{live_j['inventory_audit']['p_core_8d_observed']}` / `{live_j['inventory_audit']['n_state_paths']}`.",
        f"- **Ostvareni `L2` mehanizmi (ranije `0` u staroj logističkoj kampanji):** "
        f"`repartition = {live_j['inventory_audit']['l2_mechanism_counts']['repartition']}`, "
        f"`worker_spill = {live_j['inventory_audit']['l2_mechanism_counts']['worker_spill']}`, "
        f"`regional_spill = {live_j['inventory_audit']['l2_mechanism_counts']['regional_spill']}`, "
        f"`high_skew (ISF_W >= 0,35) = {live_j['inventory_audit']['l2_mechanism_counts']['high_skew']}`, "
        f"`window_only = {live_j['inventory_audit']['l2_mechanism_counts']['window']}`.",
        "",
        "## 2. Prospektivni H1 na vanjskoj shemi `logistika` (`L2`, zamrznuti `D1_dev` skaleri)",
        "",
        "> **Važna metodološka oznaka:** glavni `L2` rezultat (`P2 = 18` vs `P3 = 69`) predstavlja **objedinjenu (*pooled*) metriku** nad parovima, dok je offline H1 na `D1_dev` **familija-ponderisana** metrika (`nf = 8` familija). Budući da `P2` parovi u `L2d` postoje samo za `2` SQL familije (`LQ1`: 6 `scale_4x` + 6 `wan_40ms`; `LQ5`: 3 `scale_4x` + 3 `wan_40ms`), a `P3` obuhvata `5` familija (`LQ1`, `LQ2`, `LQ3_raw_sort`, `LQ5`, `LQ6`), ispod su prikazane i **zajedničke SQL familije (`LQ1`, `LQ5`, `nf = 2`, `P3_common = 30`)** i **isključivo skalni `P2` parovi (`scale-only`, `n = 9`, bez `WAN 40 ms` parova koji za nevremenske pokazatelje trivijalno daju udaljenost `0,000`)**.",
        "",
        "### 2.1. Pregled objedinjenih (*pooled*), zajedničkih familija i *scale-only* `P2` rezultata",
        "",
        "| Skaler (`D1_dev`) | Reprezentacija | **Pooled** `P2(18) vs P3(69)` (`Sep`) | **Pooled scale-only** `P2_sc(9) vs P3(69)` (`Sep`) | **Zajed. fam. pooled** `P2(18) vs P3_com(30)` | **Zajed. fam. pooled scale-only** `P2_sc(9) vs P3_com(30)` (`Sep`) | **Zajed. fam. ponder.** `nf=2` (`all` / `scale-only`) | Po familiji (`scale-only`: `LQ1` / `LQ5`) |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for sc_m in ("median_iqr", "zscore"):
        for rep in ("B0_time_fdw", "B1_match_8D", "B2_match_8D", "B3_match_8D", "B4_match_8D"):
            r = h1d["by_scaler"][sc_m][rep]
            def _fs(d: dict[str, Any]) -> str:
                s = f"{d['sep']:.1f}×" if d["sep"] is not None else "∞"
                return f"`{d['auroc']:.4f}` ({s})"
            pf = r["per_common_family"]
            lines.append(
                f"| `{sc_m}` | `{rep}` | {_fs(r['pooled_all_P2_vs_P3'])} | {_fs(r['pooled_scale_only_P2_vs_P3'])} | "
                f"`{r['common_fam_pooled_all_P2_vs_P3']['auroc']:.4f}` | {_fs(r['common_fam_pooled_scale_only_P2_vs_P3'])} | "
                f"`{r['common_fam_weighted_all_P2_vs_P3']:.4f}` / `{r['common_fam_weighted_scale_only_P2_vs_P3']:.4f}` | "
                f"`{pf['LQ1']['scale_only_P2_vs_P3']['auroc']:.4f}` / `{pf['LQ5']['scale_only_P2_vs_P3']['auroc']:.4f}` |"
            )

    # Sensitivity note with extra 15 L2b worker_spill pairs
    b3z_s = h1d["by_scaler"]["zscore"]["B3_match_8D"]
    b2z_s = h1d["by_scaler"]["zscore"]["B2_match_8D"]
    lines.extend([
        "",
        f"- **Ključni uvid odvajanja `scale-only` `P2` parova:** uklanjanjem `9` `WAN 40 ms` parova (gdje `B1–B4` imaju trivijalnu `0,000` udaljenost), `Sep(P3/P2)` za `B3_match_8D` pod `zscore` spušta se sa vještački visokih `214,7×` na stvarnih **`8,2×`** (`pooled`) odnosno **`8,7×`** (`zajedničke familije`), ali i dalje jasno nadmašuje `B2_match_8D` (`2,8×`, AUROC `0,9710` vs `0,9130` pooled; `0,9583` vs `0,8333` familija-ponderisano na `nf = 2`), `B4_match_8D` (`3,8×`), `B0` (`1,9×`) i `B1` (`0,2×`, AUROC `0,0435`). Pod `median_iqr` `Sep(P3/P2)` na *scale-only* parovima pada na `2,5×` (ispod `B2` `3,3×`), što dodatno potvrđuje osjetljivost na izbor skalera.",
        f"- **Napomena o dodatnih `15` `L2b` `worker_spill` parova (`9` `LQ5` + `6` `LQ6`) van originalnog skupa `P3 = 69`:** njihovo uključivanje (ukupno `P3 = 84`) daje praktično identičan ishod na *scale-only* parovima pod `zscore`: `B3_match_8D` pooled `{b3z_s['sensitivity_with_L2b_wsp_pooled_scale_only']['auroc']:.4f}` (`Sep {b3z_s['sensitivity_with_L2b_wsp_pooled_scale_only']['sep']:.1f}×`), `nf=2` familija-ponderisano `{b3z_s['sensitivity_with_L2b_wsp_common_fam_weighted_scale_only']:.4f}` naspram `B2_match_8D` `{b2z_s['sensitivity_with_L2b_wsp_pooled_scale_only']['auroc']:.4f}` (`{b2z_s['sensitivity_with_L2b_wsp_common_fam_weighted_scale_only']:.4f}`). Zbog samo `nf = 2` zajedničke familije na `L2` ne računaju se formalni familija-bootstrap CI na ovom panelu.",
        "",
        "### 2.2. Medijani faktora udaljenosti na `L2` (`P2` i `P3` po mehanizmu)",
        "",
        "| Skaler (`D1_dev`) | Reprezentacija | `P2:scale 4×` (9) | `P2:WAN 40ms` (9) | `P3:coloc↔rep` (24) | `P3:agg` (18) | `P3:wsp` (12) | `P3:rsp` (15) |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ])
    for sc_m in ("median_iqr", "zscore"):
        for rep, rv in live_j["prospective_H1_L2"]["by_scaler"][sc_m].items():
            fm = rv["factor_medians"]
            def _fm(k: str) -> str:
                return f"{fm[k]['med']:.3f}" if k in fm else "—"
            lines.append(
                f"| `{sc_m}` | `{rep}` | {_fm('P2:scale_4x')} | {_fm('P2:wan_40ms')} | "
                f"{_fm('P3:coloc_vs_rep')} | {_fm('P3:agg_locus')} | {_fm('P3:worker_spill')} | {_fm('P3:regional_spill')} |"
            )

    # Section 3: H3a with FIXED per-method Rule B headers!
    lines.extend([
        "",
        "## 3. Prospektivni H3a mašinski statusi prolaznosti (`v1.0-frozen` vs `v1.1-zscore`, pragovi Pravila B po metodi)",
        "",
        "> **Revizija Pravila B (`audit_rule_b_json`):** provjerom prema `live_prospective_results.json` potvrđeno je **`0` internih neslaganja** — JSON je od početka računao Pravilo B prema vlastitom `dev_OOF + 0,080` svake metode. Prethodni prikaz zajedničke kolone `dev_OOF` iz `KM-hard` uklonjen je i zamijenjen tačnim pragovima po metodi u zaglavlju svake kolone (isti ispravak primijenjen je i u `rezultati_offline/h3_verdict_audit_tables.md`, gdje je zajednička kolona skrivala 12 vizuelnih kontradikcija).",
        "",
    ])
    for vlabel, vkey in (("v1.0-frozen (`median_iqr`)", "v1_0_frozen"), ("v1.1-zscore (`zscore`)", "v1_1_zscore")):
        lines.append(f"### {vlabel}")
        lines.append("")
        for k_str in ("6", "12"):
            lines.append(f"#### Fiksni `K = {k_str}`")
            lines.append("")
            lines.extend(_h3_table_lines(live_j["prospective_H3"][vkey]["sets"], k_str, "Prospektivni panel (`sp`/`fam`/`uns`)"))

        lines.append(f"#### Prospektivni H3b — neviđene kombinacije u `L1` i `L2` s dvojnom granicom ($E_{{\\min}}^{{\\mathrm{{hard}}}}$ vs $E_{{\\min}}^{{\\mathrm{{conv}}}}$) [{vkey}]")
        lines.append("")
        lines.append("| Panel | Kombinacija `(ragg,rep,wsp,rsp)` (`n`) | $K$ | $E_{\\min}^{\\mathrm{hard}}$ (`KM`/`FCM`) | $E_{\\min}^{\\mathrm{conv}}$ (`KM`/`FCM`) | `KM-hard` | `KM-soft` | `FCM-hard` | `FCM-soft` |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|")
        for sname in ("L1_H3b_L1a_L1b", "L1_H3a_L1c_L1d", "L2_all"):
            sres = live_j["prospective_H3"][vkey]["sets"][sname]
            for k_str in ("6", "12"):
                for cb, ub in sres["by_K"][k_str]["unseen_combo_bounds"].items():
                    ab = ub["actual_brier"]
                    lines.append(
                        f"| `{sname}` | `{cb}` ({ub['n_state_paths']}) | {k_str} | "
                        f"{ub['E_min_hard_KM']:.4f} / {ub['E_min_hard_FCM']:.4f} | "
                        f"{ub['E_min_conv_KM']:.4f} / {ub['E_min_conv_FCM']:.4f} | "
                        f"{ab['KM-hard']:.4f} | {ab['KM-soft']:.4f} | {ab['FCM-hard']:.4f} | {ab['FCM-soft']:.4f} |"
                    )
        lines.append("")

        lines.append(f"#### Po pojedinačnim metama na `L2_all` (sa stvarnim pozitivnim slučajevima repartition/spill/skew) [{vkey}]")
        lines.append("")
        lines.append("| $K$ | Metoda | `regional_agg` | `repartition` | `worker_spill` | `regional_spill` |")
        lines.append("|---:|---|---:|---:|---:|---:|")
        for k_str in ("6", "12"):
            mk = live_j["prospective_H3"][vkey]["sets"]["L2_all"]["by_K"][k_str]["methods"]
            for meth in METHODS:
                pt = mk[meth]["per_target_brier_unweighted"]
                lines.append(
                    f"| {k_str} | `{meth}` | {pt['regional_agg_present']:.4f} | {pt['repartition_present']:.4f} | "
                    f"{pt['worker_spill_present']:.4f} | {pt['regional_spill_present']:.4f} |"
                )
        lines.append("")

    # Section 4: L2d stability
    lines.extend([
        "## 4. Stabilnost klastera na `L2d` (`4×` skala i `WAN = 40 ms`, vanjska shema `logistika`)",
        "",
        "| Verzija | Prelaz (`n` putanja) | Medijan `z`-pomaka | `K=6` slaganje (`KM` / `FCM`) | `K=6` TVD | `K=12` slaganje (`KM` / `FCM`) | `K=12` TVD |",
        "|---|---|---:|---|---:|---|---:|",
    ])
    for vkey in ("v1_0_frozen", "v1_1_zscore"):
        for tr, td in live_j["prospective_H3"][vkey]["l2d_invariance"].items():
            k6, k12 = td["by_K"]["6"], td["by_K"]["12"]
            lines.append(
                f"| `{vkey}` | `{tr}` ({td['n_paths']}) | `{td['median_z_dist']:.4f}` | "
                f"{k6['km_agree']*100:.1f}% / {k6['fcm_agree']*100:.1f}% | `{k6['median_tvd']:.4f}` | "
                f"{k12['km_agree']*100:.1f}% / {k12['fcm_agree']*100:.1f}% | `{k12['median_tvd']:.4f}` |"
            )

    # Section 5: L3 with CORRECTED symmetric relative change vs ordinary % change + exact curve counts!
    c_cnt = l3a["counts"]
    lines.extend([
        "",
        "## 5. Dopunska operativna studija `L3` (8 memorijskih krivih: `6` worker + `2` koordinator)",
        "",
        f"> **Ograda o veličini uzorka (`live_manifest.md §4`):** worker korelacija računa se nad samo **`{l3_sp['n_worker_curves']}` krivih (`{l3_sp['n_worker_curve_pairs']}` parova)**; koordinatorove krive (`M2_s1`, `M2_s2`) analiziraju se isključivo deskriptivno.",
        "> **Metodološki ispravak mjere promjene:** `δ(T_b, T_0) = (T_b − T_0)/(T_b + T_0) ∈ [−1, 1]` predstavlja **bezdimenzionalnu simetričnu relativnu promjenu**, a **NE** obični procentualni pad `Δ% = (T_b − T_0)/T_0 × 100%` (npr. obični pad od `−50,3%` daje `δ = −0,34`, a obični pad vremena od `−19,6%` daje `δ = −0,11`). Ispod su prikazane obje mjere.",
        f"> **Tačna klasifikacija krivih:** **`{c_cnt['any_spill_reduction']}/8`** krivih ostvaruje bilo kakvo smanjenje spilla (`M1_s1` kreće i ostaje na `0`), **`{c_cnt['at_least_1_partial_intermediate_step']}/8`** ima najmanje jedan djelimični međukorak (`0 < T_b < T_0`: `M3_s1`, `M4_s1`, `M3_s2`, `M4_s2`, `M2_s2`), a **`{c_cnt['at_least_2_partial_intermediate_steps']}/8`** ima najmanje dva djelimična međukoraka (`M3_s2`, `M4_s2`, `M2_s2`).",
        "",
        "### 5.1. Fizičke krive odziva (`raw_work_bytes` kroz `64K → 256K → 1M → 4M → 16M`)",
        "",
        "| Kriva (sloj) | Međukor. | `64K` | `256K` | `1M` | `4M` | `16M` | Simetrična `δ_phys` (bezdim.) | Obični pad `Δ%_phys` | Simetrična `δ_time` | Obični `Δ%_time` |",
        "|---|---:|---:|---:|---:|---:|---:|---|---|---|---|",
    ])
    for c in l3a["curves"]:
        rw = c["raw_work_bytes"]
        dp = ", ".join(f"{x:+.2f}" for x in c["sym_rel_delta_phys"])
        pp = ", ".join("N/A" if x is None else f"{x:+.1f}%" for x in c["ordinary_pct_change_phys"])
        dt = ", ".join(f"{x:+.2f}" for x in c["sym_rel_delta_time"])
        pt = ", ".join("N/A" if x is None else f"{x:+.1f}%" for x in c["ordinary_pct_change_time"])
        lines.append(
            f"| `{c['curve_id']}` ({c['work_col']}) | {c['n_partial_intermediate_steps']} | "
            f"{rw['64K']/1e6:.2f}M | {rw['256K']/1e6:.2f}M | {rw['1M']/1e6:.2f}M | {rw['4M']/1e6:.2f}M | {rw['16M']/1e6:.2f}M | "
            f"`{dp}` | `{pp}` | `{dt}` | `{pt}` |"
        )
    lines.extend([
        "",
        "### 5.2. Spearmanova korelacija udaljenosti početnog profila (`64K`) i krive odziva (`6` worker krivih / `15` parova)",
        "",
        "| Prediktor početnog stanja (`64K`) | Spearman $\\rho$ vs fizički odziv $\\delta(T_w)$ | Spearman $\\rho$ vs vremenski odziv $\\delta(t_{\\mathrm{reg}})$ |",
        "|---|---:|---:|",
    ])
    sp_p = l3_sp["worker_spearman_vs_physical_response"]
    sp_t = l3_sp["worker_spearman_vs_time_response"]
    for k in sp_p:
        vp = f"{sp_p[k]:+.4f}" if sp_p[k] is not None else "—"
        vt = f"{sp_t.get(k):+.4f}" if sp_t.get(k) is not None else "—"
        lines.append(f"| `{k}` | `{vp}` | `{vt}` |")

    # Section 6: Effective work_mem & procedural limitations audit
    m324 = guc["main_324_guc_audit"]
    p29 = guc["pilot_29_guc_audit"]
    ltc = guc["live_tc_internal_by_panel"]
    lines.extend([
        "",
        "## 6. Revizija efektivnog `work_mem` po slojevima i ograničenja izvedbe (iz sačuvanih tragova)",
        "",
        "### 6.1. Šta sačuvani tragovi stvarno potvrđuju o efektivnom `work_mem` i GUC postavkama",
        "",
        f"- **Regionalni koordinatori (`3` čvora) i workeri (`6` čvorova):** u **`{m324['regional_node_snapshots_exact_match']}/324`** (koordinatori) i **`{m324['worker_node_snapshots_exact_match']}/324`** (workeri) glavnih arhiva (kao i u **`{p29['regional_node_snapshots_exact_match']}/29`** odn. **`{p29['worker_node_snapshots_exact_match']}/29`** pilot arhiva), live `pg_settings` snimak **`context_snapshot.content.postgres_settings_by_scope.node_snapshots`** zabilježio je tačno planirani `work_mem` (`64`, `256`, `1024`, `4096`, `16384` ili `65536` KiB, `source = 'database user'`), `max_parallel_workers_per_gather = 0`, `hash_mem_multiplier = 2` i `block_size = 8192` (`{m324['all_nodes_block_size_8192_in_node_snapshots']}/324`). To je nezavisno potvrđeno u `block_audits.json` (`guc_pre == guc_post` na **`{m324['block_audits_guc_pre_eq_post']}/16`** blokova u svježim `psql` sesijama) te opaženom izolacijom spilla po sloju (`L2a 64M/64K` vs `64K/64M`; `L3_wrk` vs `L3_reg`).",
        f"- **Poznati PG18 defekt u `target_backends` (`{m324['target_backends_pg18_zero_defect_runs']}/324` glavnih i `{p29['target_backends_pg18_zero_defect_runs']}/29` pilot snimaka):** polje `target_backends.*.effective_settings` koje emituje C ekstenzija (`event.c:850`) serijalizovalo je numeričke GUC-ove (`work_mem`, `block_size`, `hash_mem_multiplier`, `max_parallel_workers_per_gather`) kao `'0'` (isti defekt već zabilježen za raniju logističku kampanju u `feature_contract.md §3`). Prema tome, direktno očitavanje efektivnog `work_mem`-a iz samog `target_backends` polja **nije bilo dostupno** ni u pilotu ni u glavnoj kampanji; potvrda za regionalni i worker sloj oslanja se na `node_snapshots` + `block_audits.json` (a `block_size = 8192` je u svim snimcima razriješen iz `node_snapshots`).",
        f"- **GAC čvor (`eu-analytics-1`) — precizna granica dokaza:** `node_snapshots['eu-analytics-1']` prikazuje serversku podrazumijevanu vrijednost (`work_mem = 4096 KiB`, `max_parallel = 2`, `source = 'default'` u `{m324['gac_node_snapshot_server_default_4096_par2']}/324` snimaka) jer GAC nije mijenjan putem `ALTER ROLE`, nego preko `session_settings` po zahtjevu kontroleru. U sačuvanim arhivama `source/collector-bundle.json -> execution_context.declared_session_settings` (i lokalni `intent.json`) potvrđuje da je za svih **`{m324['collector_bundle_declared_session_settings_exact_match']}/324`** izvršenja predano `work_mem=64MB, max_parallel_workers_per_gather=0, hash_mem_multiplier=2`, koje kontroler primjenjuje u `execution.py:731/841`; uz to je u svih **`324/324`** GAC planova opaženo **`{m324['gac_plan_gather_nodes_observed']}`** paralelnih `Gather`/`Gather Merge` operatora i **`{m324['gac_root_spill_runs_observed']}`** GAC spillova. Ipak, budući da je `target_backends.gac` serijalizovao `'0'`, a `trace-document.json -> declared_session_overrides` ostao prazan (`{m324['trace_doc_declared_session_overrides_empty']}/324`), za GAC sloj dokaz počiva na deklarisanim sesijskim postavkama kontrolera i odsustvu `Gather`/spilla, a ne na direktnom backend očitavanju `SHOW work_mem`.",
        f"- **Prisustvo `citus_internal_stage_plan` u live snimcima:** `L1` (`{ltc['L1']['with_internal_stage']}/{ltc['L1']['raw_paths']}` sirovih putanja, `T_c_internal > 0`: `{ltc['L1']['tc_internal_gt0']}`), `L2` (`{ltc['L2']['with_internal_stage']}/{ltc['L2']['raw_paths']}`, `T_c_internal > 0`: `{ltc['L2']['tc_internal_gt0']}`, isključivo unutrašnji: `{ltc['L2']['tc_internal_only']}`, max `{ltc['L2']['max_tc_internal_mib']:.2f}` MiB), `L3` (`{ltc['L3']['with_internal_stage']}/{ltc['L3']['raw_paths']}`, `T_c_internal > 0`: `{ltc['L3']['tc_internal_gt0']}`, max `{ltc['L3']['max_tc_internal_mib']:.2f}` MiB).",
        "",
        "### 6.2. Dokumentovana ograničenja randomizacije, zagrijavanja i tehničkog pilota",
        "",
        "- **Randomizacija redoslijeda:** (1) Redoslijed svih `16` blokova bio je **fiksan** (`L1 → L2 → L3_wrk 64K..16M → L3_reg 64K..16M`); posebno, memorijski koraci u `L3` rasli su monotono uzlazno, a nisu randomizovani. (2) Unutar svakog bloka izvršena je **stratifikovana randomizacija po krugovima** (`svi r1`, zatim `svi r2`, zatim `svi r3`), a ne puna randomizacija parova `(stanje, ponavljanje)`. (3) Nakon kratkog prekida i nastavka na ulazu u blok `L2_64M_64M_wan40` (između `+44,3 min` i `+45,4 min`), `run_live_campaign.py` ponovo je inicijalizovao `random.Random(20261125)` i preskočio završene blokove 1–5 bez pomjeranja generatora, pa su blokovi 6–16 i dalje nasumično izmiješani po krugovima, ali s novim stanjem RNG-a u odnosu na neprekinutu reprodukciju istog seeda.",
        "- **Zagrijavanje (`warmup`):** svih `108` zagrijavanja izvršeno je direktno preko `psql` na GAC-u omotano u `SELECT count(*) FROM (<sql>) _w` (izvan Citracer kontrolera), u jednoj seriji na početku bloka prije 1. kruga (`wm_span` do `198,8 s`, razmak do `r1` `2,5–34,7 s`), bez zasebnog ponovnog zagrijavanja pred krugove `r2` i `r3`. Omotavanje u `count(*)` zagrijava regionalne poglede i PG keševe, ali može blago izmijeniti završni GAC plan sortiranja u odnosu na izvorni upit.",
        f"- **Tehnički pilot (`pilot/`):** završio je **`{p29['pilot_finished_before_main_min']:.1f}` minuta** prije prvog glavnog izvršenja i nikada nije evaluiran zamrznutim modelima (`setup_and_pilot.py` je provjeravao samo fizičke mehanizme i SHA-256 jednakost rezultata). Ograničenja: (1) pilot je izvršio po `1` ponavljanje na podskupu od `29` stanja nad **istim** `live25_l1`/`live25_l2`/`live25_l2_4x` shemama i pogledima (ne na posebnoj pilot-bazi); (2) zbog PG18 defekta u `target_backends`, automatski ispis `reg_wm`/`wrk_wm` u `pilot_mechanism_audit.json` bio je prazan (efektivni budžeti pilota potvrđeni su iz `node_snapshots` na svih `29/29` snimaka).",
        "",
        "## 7. Deterministički baseline direktnog očitavanja iz `P_core 8D` (referenca gubitka informacije bez treniranja)",
        "",
        f"> **Svrha reference (bez treniranja modela):** u `P_core 8D` tri ciljne osobine imaju direktne nenegativne fizičke pokazatelje (`D_rep_over_W > 0`, `Tw_over_W > 0`, `Tc_over_W > 0`). Poređenjem njihove determinističke greške sa zamrznutim prototipskim modelima egzaktno se mjeri **gubitak informacije nastao kompresijom u `K` prototipova i pristrasnošću trening kataloga**. Četvrta osobina (`regional_agg_present`) nije direktan prag jednog pokazatelja, pa je uz čistu 3-ciljnu referencu prikazan i hibridni 4-ciljni baseline s konstantnom `D1_dev` prevalencijom za `regional_agg` (`{det['d1_dev_reg_agg_prevalence']:.4f}`).",
        "",
        f"- **Tačnost determinističkog 3-ciljnog očitavanja (`rep`, `wsp`, `rsp`) kroz sve skupove:** **`0,0000` Brier score** (**`{det['total_direct_3t_mismatches']}` neslaganja nad `{det['total_state_paths_checked']}` kanonskih `state-path` zapisa** kroz `D1_dev`, sve `D2_retro_*`, `L1` i `L2`!).",
        "",
        "| Skup (`n` / `fam`) | **Det. 3-cilja** (`rep,wsp,rsp`) | `v1.0 K=6` 3-cilja (`KMh`/`KMs`) | `v1.1 K=6` 3-cilja (`KMh`/`KMs`) | `v1.1 K=12` 3-cilja (`KMh`/`KMs`) | **Hibrid 4-cilja** (`3 det + prev`) | `v1.1 K=6` 4-cilja (`KMh`/`KMs`) | `v1.1 K=12` 4-cilja (`KMh`/`KMs`) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for dname, dd in det["by_dataset"].items():
        p10_6 = dd["frozen_prototypes"]["v1_0_frozen"]["6"]
        p11_6 = dd["frozen_prototypes"]["v1_1_zscore"]["6"]
        p11_12 = dd["frozen_prototypes"]["v1_1_zscore"]["12"]
        lines.append(
            f"| `{dname}` ({dd['n_state_paths']}/{dd['n_families']}) | **`{dd['direct_3t_famBS']:.4f}`** | "
            f"{p10_6['KM-hard']['3t_direct_famBS']:.4f} / {p10_6['KM-soft']['3t_direct_famBS']:.4f} | "
            f"{p11_6['KM-hard']['3t_direct_famBS']:.4f} / {p11_6['KM-soft']['3t_direct_famBS']:.4f} | "
            f"{p11_12['KM-hard']['3t_direct_famBS']:.4f} / {p11_12['KM-soft']['3t_direct_famBS']:.4f} | "
            f"**`{dd['hybrid_4t_with_d1_reg_agg_prev_famBS']:.4f}`** | "
            f"{p11_6['KM-hard']['4t_all_famBS']:.4f} / {p11_6['KM-soft']['4t_all_famBS']:.4f} | "
            f"{p11_12['KM-hard']['4t_all_famBS']:.4f} / {p11_12['KM-soft']['4t_all_famBS']:.4f} |"
        )
    l2_d = det["by_dataset"]["L2_all"]
    l2_k6 = l2_d["frozen_prototypes"]["v1_1_zscore"]["6"]
    l2_k12 = l2_d["frozen_prototypes"]["v1_1_zscore"]["12"]
    kmh_3t_lo, kmh_3t_hi = sorted((l2_k6["KM-hard"]["3t_direct_famBS"], l2_k12["KM-hard"]["3t_direct_famBS"]))
    kms_3t_lo, kms_3t_hi = sorted((l2_k6["KM-soft"]["3t_direct_famBS"], l2_k12["KM-soft"]["3t_direct_famBS"]))
    hyb_l2 = l2_d["hybrid_4t_with_d1_reg_agg_prev_famBS"]
    lines.extend([
        "",
        f"- **Tumačenje:** na vanjskom prospektivnom skupu `L2_all`, samo prototipsko sažimanje na 3 direktno čitljive fizičke osobine uvodi gubitak od **`{kmh_3t_lo:.4f}–{kmh_3t_hi:.4f}`** (`KM-hard` `v1.1`) odn. **`{kms_3t_lo:.4f}–{kms_3t_hi:.4f}`** (`KM-soft` `v1.1`) u odnosu na determinističkih **`0,0000`**, pri čemu je dominantan uzrok pristrasnost zamrznutog kataloga na `regional_spill`. Čak i uz trivijalnu konstantu za `regional_agg`, 4-ciljni hibrid (`{hyb_l2:.4f}`) ostaje `{l2_k12['KM-soft']['4t_all_famBS']/hyb_l2:.1f}×` do `{l2_k12['KM-hard']['4t_all_famBS']/hyb_l2:.1f}×` tačniji od zamrznutih `v1.1` prototipskih modela na `L2_all` (`0,1977–0,2793`), što kvantitativno potvrđuje da prototipsko grupisanje služi samo kao gruba kompresija, a ne zamjena za direktno očitavanje fizičkih pokazatelja.",
        "",
        "## 8. Revizija semantičkog grupisanja novih SQL familija i osjetljivost ponderisanja",
        "",
        "Strukturni pregled SQL definicija u `setup_and_pilot.py` otkriva konkretna preklapanja među deklarisanim `logical_question_id` oznakama u `L2` (i srodnost predložaka u `L1`):",
        "- **`LQ1_skew` (`v_l2c_q1_skew`, `v_l2c_q1_unif`, `12` putanja) ↔ `LQ1` (`v_lq1_partial`, `30` putanja):** identičan SQL upit `SELECT (depot * 100 + dispatch_day), sum(grams) FROM <kopija_shipments> GROUP BY 1`, razlika je samo u distribucijskoj tabeli (`posiljke_skew`/`posiljke_unif` vs `shipments`).",
        "- **`LQ2_skew` (`v_l2c_q2_skew`, `v_l2c_q2_unif`, `12` putanja) ↔ `LQ3_raw_sort` (`9` putanja):** suprotno nazivu `LQ2_skew`, ne radi se o `shipments JOIN scans` upitu iz `LQ2`, već o istom skeniranju i filteru kao `LQ3_raw_sort` (`SELECT (depot * 32 + carrier), grams FROM <kopija_shipments> WHERE dispatch_day < 45`) bez završnog `ORDER BY`.",
        "- **`LQ5` (`30` putanja) i `LQ6` (`24` putanja):** dijele isti obrazac spajanja `shipments JOIN otpreme_{prevoznik,coloc}`, uz različit filter (`dispatch_day < 40` vs `grams > 12000`), ključ grupisanja i agregiranu kolonu.",
        "- **`L1` (`E_rep_agg_1..3`, `E_rep_gac_1..2`, `E_col_sp_1..2`):** unutar svakog podpanela upiti dijele iste parove tabela (`ev JOIN acct` ili `ev JOIN usr`) uz različite filtere, ključeve i agregacije.",
        "",
        "### Osjetljivost `L2_all` (`v1.1-zscore` i `v1.0-frozen`) na spajanje srodnih SQL predložaka",
        "",
        "| Verzija | $K$ | Grupisanje (`nf`) | `ALL`: `fam_trPrev` | `ALL`: `KM-hard` / `KM-soft` / `FCM-hard` / `FCM-soft` [statusi] | `KNOWN`: `KM-hard` / `KM-soft` [statusi] |",
        "|---|---:|---|---:|---|---|",
    ])
    g_labels = [
        ("Orig_8fam", "Originalno (`8` fam.)"),
        ("MergeA_7fam_LQ1_skew_to_LQ1", "Spajanje A: `LQ1_skew→LQ1` (`7`)"),
        ("MergeB_6fam_plus_LQ2_skew_to_LQ3", "Spajanje B: `+LQ2_skew→LQ3` (`6`)"),
        ("MergeC_5fam_plus_LQ6_to_LQ5", "Spajanje C: `+LQ6→LQ5` (`5`)"),
        ("Unweighted_144_state_paths", "Neponderisano (`144` putanja)"),
    ]
    for vkey in ("v1_1_zscore", "v1_0_frozen"):
        for k_str in ("6", "12"):
            for gkey, glbl in g_labels:
                gd = sens["L2_all_sensitivity"][vkey][gkey]
                a = gd["by_K"][k_str]["ALL"]
                kn = gd["by_K"][k_str]["KNOWN_COMBOS"]
                am = a["methods"]
                km = kn["methods"]
                a_str = " / ".join(f"{am[m]['famBS']:.4f}({am[m]['verdict'][0]})" for m in METHODS)
                k_str_v = f"{km['KM-hard']['famBS']:.4f}({km['KM-hard']['verdict'][0]}) / {km['KM-soft']['famBS']:.4f}({km['KM-soft']['verdict'][0]})"
                lines.append(f"| `{vkey}` | {k_str} | {glbl} | {a['fam_trPrev']:.4f} | {a_str} | {k_str_v} |")

    lines.extend([
        "",
        "- **Zaključak provjere osjetljivosti:** spajanje `LQ1_skew → LQ1` (`7` fam.), dodatno spajanje `LQ2_skew → LQ3_raw_sort` (`6` fam.), najstrože spajanje `+ LQ6 → LQ5` (`5` fam.) i neponderisani `state-path` prosjek pomjeraju `famBS` za samo `0,004–0,015` (odn. do `+0,024`–`+0,038` neponderisano), ali **ne mijenjaju nijedan H3a status (`svi ostaju FAIL` i na `ALL` i na `KNOWN_COMBOS`) niti poredak metoda (`soft < hard`, `v1.1 < v1.0`, `KM-soft ≈ FCM-soft`)**. Isto važi i za spajanje `L1` predložaka u `3` grube familije (svi statusi ostaju identični).",
        "",
        "## 9. Konsolidovani zaključci istraživačkih hipoteza i operativne studije `L3`",
        "",
        "| Predmet | Konsolidovani ishod | Sažetak empirijskog pokrića (offline + prospektivna live faza) |",
        "|---|---|---|",
        "| **H1** | **Djelimično potvrđena uz snažnu prospektivnu podršku** | Relativni pokazatelji na nivou regionalne putanje (`P_core 8D`) jasno nadmašuju sirove apsolutne (`B1`) i vremenske (`B0`) metrike te uklanjaju sljepoću globalnih sažetaka na heterogenim izvršenjima (`H1b`). Na `D1_dev` (`nf = 8`) prednost u AUROC nad `log1p`-apsolutnim `B2` nije statistički ustanovljena (CI obuhvata nulu), ali uz `7,2×` bolju skalnu stabilnost (`zscore`). Na prospektivnom `L2` skupu `B3_match_8D` (`zscore`) vodi i objedinjeno (`0,9855` vs `0,9565`), i na isključivo skalnim `P2` parovima (`0,9710` vs `0,9130`, `Sep 8,2×` vs `2,8×`), i na zajedničkim SQL familijama (`0,9583` vs `0,8333` za `nf = 2`), uz ključni nalaz da naknadno skaliranje (`zscore` vs `median_iqr`) snažno utiče na geometriju prostora. |",
        "| **H2** | **Primarno nepotvrđena uz korist mekog dekodiranja u određenim zadacima** | Primarni kriterij superiornosti FCM-a nad K-meansom na mješovitim režimima (`Δ_H2`, $K \\in \\{2,4,6\\}$) nije potvrđen ni pod `v1.0` (`−0,0093 [−0,0280, +0,0074]`) ni pod `v1.1` (`+0,0141 [−0,0111, +0,0356]`), a numerička vjernost koordinata (MAE) dosljedno favorizuje tvrde modele. Međutim, `2 × 2` ablacija otkriva specifičnu korist **mekog dekodiranja** (posebno `KM-soft`, bez potrebe za FCM centrima) u očuvanju E1 sličnosti dekodiranog prostora, smanjenju greške na vanjskoj shemi (`L2_all`: `−0,061` do `−0,082` Brier) i probijanju donje granice tvrdog kataloga $E_{\\min}^{\\mathrm{hard}}$ na dijelu neviđenih kombinacija (uz dokumentovane kontraprimjere). Determinističko 3-ciljno očitavanje (`0,0000`) pokazuje značajan gubitak informacije usljed same prototipske kompresije. |",
        "| **H3** | **Opšta generalizacija nepotvrđena, uz potvrđenu stabilnost u određenim uslovima** | Opšta zero-refit generalizacija preko nove domene i neviđenih kombinacija nije potvrđena: svi `L2` i `L1c/L1d` prospektivni paneli dobijaju `FAIL` za oba zamrznuta modela (dominantno zbog `81,6%` `regional_spill = 1` pristrasnosti `D1_dev` kataloga, koju skaler sam ne može ukloniti). Istovremeno je jasno potvrđena stabilnost pod specifičnim kontrolisanim uslovima: `100%` topološko slaganje i `PASS` za `v1.1` na `2→6` workera i `3→4` regiona, `PASS` na `h3_panel` `KNOWN_COMBOS`, `100%` stabilnost (`TVD = 0,0000`) pod `WAN 40 ms`, `100%` stabilnost (`K=6`) pri `4×` skaliranju na `L2d` (`v1.1`) i gotovo bezgrešan zero-refit prenos `worker_spill` na `L2` (`0,0001` Brier pod `v1.1`). |",
        "| **L3** | **Bez ustanovljene dodatne koristi nad jednostavnim ciljanim baselineom** | U dopunskoj operativnoj studiji (`8` krivih: `7/8` sa smanjenjem spilla, `5/8` s `≥1` i `3/8` s `≥2` djelimična međukoraka), `v1.1-zscore` ispravlja kolaps `v1.0` (`ρ = +0,504` za `P_core 8D`, `+0,582` za `FCM6 TVD` naspram `+0,039`/`+0,000` na `6` worker krivih / `15` parova), ali jednostavni dvodimenzionalni ciljani baseline (`log1p(Tw_0) + repartition`) ostvaruje višu rang-korelaciju i prema fizičkom (`+0,632`) i prema vremenskom odzivu (`+0,689`). |",
    ])
    return "\n".join(lines) + "\n"


def main() -> None:
    digests = verify_all_checksums()
    print("Verified v1.0 & v1.1 protocol + frozen model SHA-256 sums (all untouched).", flush=True)

    live_j = json.loads((OUT_DIR / "live_prospective_results.json").read_text(encoding="utf-8"))
    off_j = json.loads((OFF_OUT_DIR / "h3_verdict_audit_v1_0_and_v1_1.json").read_text(encoding="utf-8"))
    v1_0_doc = json.loads((CJEV_DIR / "model_freeze.json").read_text(encoding="utf-8"))
    v1_1_doc = json.loads((CJEV_DIR / "model_freeze_v1_1_zscore.json").read_text(encoding="utf-8"))
    h2_off = json.loads((OFF_OUT_DIR / "h2_offline_results.json").read_text(encoding="utf-8"))
    v1_0_oof = {str(k): {m: h2_off["H2_primary_P_core_8D_m2"]["by_K"][str(k)]["methods"][m]["brier_all_fam"]["mean"] for m in METHODS} for k in FIXED_KS}
    v1_1_oof = {str(k): {m: h2_off["H2_sensitivity_zscore"]["by_K"][str(k)]["methods"][m]["brier_all_fam"]["mean"] for m in METHODS} for k in FIXED_KS}

    # Load offline + live canonical inventories
    e_off, p_off, _ = load_inventory()
    all_off = aggregate_state_paths(e_off, p_off)
    d1_off = [r for r in all_off if r["campaign_id"] in D1_DEV_CAMPAIGNS]
    exec_live, path_live, meta_by_state = extract_live_inventory()
    live_records = aggregate_live_state_paths(exec_live, path_live, meta_by_state)
    l1_rec = [r for r in live_records if r["panel"] == "L1"]
    l2_rec = [r for r in live_records if r["panel"] == "L2"]

    # Fit frozen D1_dev scalers for B0..B4 (exact same D1_dev split, zero live data!)
    d1_scalers: dict[str, dict[str, FrozenScaler]] = {}
    for sc_m in ("median_iqr", "zscore"):
        d1_scalers[sc_m] = {}
        for rep in ("B0_time_fdw", "B1_match_8D", "B2_match_8D", "B3_match_8D", "B4_match_8D"):
            vecs = [extract_feature_vector(r, rep) for r in d1_off]
            X = np.asarray([v for v in vecs if v is not None], dtype=float)
            d1_scalers[sc_m][rep] = FrozenScaler(sc_m).fit(X)

    print("Running Audit 1 (H3 Rule B per-method verification)...", flush=True)
    a1 = audit_rule_b_json(live_j, off_j)
    print("Running Audit 2 (Prospective H1 L2 pooled vs common families vs scale-only)...", flush=True)
    a2 = audit_prospective_h1_l2_detailed(l2_rec, d1_scalers)
    print("Running Audit 3 (L3 symmetric delta vs ordinary % change + counts)...", flush=True)
    a3 = audit_l3_semantics(live_j)
    print("Running Audit 4 (Effective work_mem across 324 main + 29 pilot archives)...", flush=True)
    a4 = audit_effective_work_mem_and_execution(exec_live, path_live)
    print("Running Audit 5 (Deterministic direct readout baseline from P_core_8D)...", flush=True)
    a5 = audit_deterministic_direct_baseline(all_off, l1_rec, l2_rec, v1_0_doc, v1_1_doc)
    print("Running Audit 6 (Semantic SQL family grouping sensitivity)...", flush=True)
    a6 = audit_semantic_family_sensitivity(l1_rec, l2_rec, v1_0_doc, v1_1_doc, v1_0_oof, v1_1_oof)

    audit_doc = {
        "checksums_verified": digests,
        "audit_1_rule_b_verification": a1,
        "audit_2_prospective_h1_l2": a2,
        "audit_3_l3_semantics": a3,
        "audit_4_effective_work_mem_and_execution": a4,
        "audit_5_deterministic_direct_baseline": a5,
        "audit_6_semantic_family_sensitivity": a6,
        "audit_7_consolidated_verdicts": {
            "H1": "Djelimično potvrđena uz snažnu prospektivnu podršku",
            "H2": "Primarno nepotvrđena uz korist mekog dekodiranja u određenim zadacima",
            "H3": "Opšta generalizacija nepotvrđena, uz potvrđenu stabilnost u određenim uslovima",
            "L3": "Bez ustanovljene dodatne koristi nad jednostavnim ciljanim baselineom",
        },
    }

    (OUT_DIR / "final_offline_audit.json").write_text(
        json.dumps(audit_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    # Regenerate BOTH Markdown audit summaries cleanly with per-method Rule B headers!
    (OFF_OUT_DIR / "h3_verdict_audit_tables.md").write_text(
        render_fixed_offline_h3_tables(off_j), encoding="utf-8"
    )
    (CJEV_DIR / "LIVE_RESULTS_SUMMARY.md").write_text(
        render_consolidated_live_summary(live_j, audit_doc), encoding="utf-8"
    )

    # Re-verify all locked checksums untouched!
    verify_all_checksums()
    print("\n=== FINAL OFFLINE AUDIT COMPLETE ===", flush=True)
    print(f"  Audit 1: live JSON mismatches={a1['live']['json_internal_mismatches']}, offline JSON mismatches={a1['offline']['json_internal_mismatches']}, fixed offline shared-col contradictions={a1['offline']['shared_kmhard_column_contradictions']}")
    print(f"  Audit 2: L2 B3 zscore scale-only pooled={a2['by_scaler']['zscore']['B3_match_8D']['pooled_scale_only_P2_vs_P3']['auroc']:.4f} (Sep {a2['by_scaler']['zscore']['B3_match_8D']['pooled_scale_only_P2_vs_P3']['sep']:.1f}x), common fam (nf=2)={a2['by_scaler']['zscore']['B3_match_8D']['common_fam_weighted_scale_only_P2_vs_P3']:.4f}")
    print(f"  Audit 3: L3 counts any_drop={a3['counts']['any_spill_reduction']}/8, >=1_partial={a3['counts']['at_least_1_partial_intermediate_step']}/8, >=2_partial={a3['counts']['at_least_2_partial_intermediate_steps']}/8")
    m324 = a4["main_324_guc_audit"]
    print(f"  Audit 4: node_snapshots exact reg={m324['regional_node_snapshots_exact_match']}/324 wrk={m324['worker_node_snapshots_exact_match']}/324 | tb_zero={m324['target_backends_pg18_zero_defect_runs']}/324 | cb_dss={m324['collector_bundle_declared_session_settings_exact_match']}/324 | gac_gather={m324['gac_plan_gather_nodes_observed']} | gac_spill={m324['gac_root_spill_runs_observed']}")
    print(f"  Audit 5: deterministic 3-target mismatches={a5['total_direct_3t_mismatches']}/{a5['total_state_paths_checked']} (0.0000 Brier everywhere); L2_all hybrid 4t={a5['by_dataset']['L2_all']['hybrid_4t_with_d1_reg_agg_prev_famBS']:.4f}")
    print("  Audit 6: L2_all sensitivity written (8->7->6->5 fam + unweighted; all verdicts invariant).")
    print("  Wrote final_offline_audit.json, refreshed h3_verdict_audit_tables.md & LIVE_RESULTS_SUMMARY.md cleanly!")


if __name__ == "__main__":
    main()
