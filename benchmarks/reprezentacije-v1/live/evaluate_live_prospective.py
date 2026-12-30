#!/usr/bin/env python3
"""Prospective Stage 5 Evaluation (L1 + L2 + L3 = 324 measured runs).

Strictly zero-refit parallel evaluation of BOTH locked models:
  - v1.0-frozen (median_iqr, model_freeze.json)
  - v1.1-zscore (zscore, model_freeze_v1_1_zscore.json)

All H3a PASS/PARTIAL/FAIL verdicts and H3b dual bounds (E_min^hard vs E_min^conv)
are 100% machine-generated at pre-registered fixed K=6 and K=12.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "benchmarks/reprezentacije-v1/inventar"))
sys.path.insert(0, str(REPO_ROOT / "benchmarks/reprezentacije-v1/cjevovod"))

import build_inventory as bi  # noqa: E402
from audit_and_freeze_v1_1 import (  # noqa: E402
    FIXED_KS,
    METHODS,
    hard_catalog_brier_lower_bound,
    machine_audit_h3_set,
)
from core_utils import (  # noqa: E402
    CORE_TARGETS,
    FrozenScaler,
    ROOT,
    convex_hull_brier_lower_bound,
    exact_auroc,
    extract_feature_vector,
    fcm_membership,
    hard_assign,
)

CAMPAIGN_DIR = REPO_ROOT / "local" / "live-reprezentacije-v1"
MAIN_DIR = CAMPAIGN_DIR / "main"
PROTO_DIR = ROOT / "protokol"
CJEV_DIR = ROOT / "cjevovod"
OUT_DIR = CJEV_DIR / "rezultati_live"


def verify_all_checksums() -> dict[str, str]:
    """Verify v1.0 protocol, v1.1 addendum, v1.0 frozen model, and v1.1 frozen model SHA-256 sums."""
    digests = {}
    for sha_file, base_dir in (
        (PROTO_DIR / "PROTOCOL_SHA256SUMS", PROTO_DIR),
        (PROTO_DIR / "PROTOCOL_V1_1_SHA256SUMS", PROTO_DIR),
        (CJEV_DIR / "MODEL_FREEZE.sha256", CJEV_DIR),
        (CJEV_DIR / "MODEL_FREEZE_V1_1.sha256", CJEV_DIR),
    ):
        for line in sha_file.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            exp, fname = line.split()
            got = hashlib.sha256((base_dir / fname).read_bytes()).hexdigest()
            assert got == exp, f"SHA-256 mismatch for {fname}: expected {exp}, got {got}"
            digests[fname] = got
    return digests


def _extract_worker(entry: dict[str, Any]) -> dict[str, Any]:
    return bi.extract_one_trace(entry)


def extract_live_inventory() -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Extract all 324 measured live runs via canonical build_inventory.extract_one_trace."""
    plan = json.loads((MAIN_DIR / "campaign_plan.json").read_text(encoding="utf-8"))
    entries: list[dict[str, Any]] = []
    meta_by_state: dict[str, dict[str, Any]] = {}
    archive_sha_ok = 0

    for blk in plan["blocks"]:
        for s in blk["states"]:
            sid = s["state_id"]
            meta_by_state[sid] = {
                **s,
                "block_id": blk["block_id"],
                "reg_wm": blk["reg_wm"],
                "wrk_wm": blk["wrk_wm"],
                "wan_ms": blk["wan_ms"],
            }
            for rep in (1, 2, 3):
                tag = f"{sid}__r{rep}"
                rdir = MAIN_DIR / "runs" / tag
                tar_path = rdir / "capture.tar.gz"
                sha_path = rdir / "archive.sha256"
                assert tar_path.exists() and sha_path.exists(), f"Missing archived run: {tag}"
                exp_sha = sha_path.read_text(encoding="utf-8").split()[0]
                got_sha = hashlib.sha256(tar_path.read_bytes()).hexdigest()
                assert got_sha == exp_sha, f"Corrupt archive for {tag}!"
                archive_sha_ok += 1
                entries.append({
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

    print(f"Verified {archive_sha_ok}/324 archive SHA-256 checksums. Extracting traces in parallel...", flush=True)
    exec_rows: list[dict[str, Any]] = []
    path_rows: list[dict[str, Any]] = []
    errors: list[str] = []
    with ProcessPoolExecutor(max_workers=6) as pool:
        for res in pool.map(_extract_worker, entries, chunksize=4):
            if res.get("error"):
                errors.append(str(res["error"]))
                continue
            exec_rows.append(res["exec"])
            path_rows.extend(res["paths"])

    assert not errors, f"Extraction errors ({len(errors)}): {errors[:5]}"
    assert len(exec_rows) == 324, f"Expected 324 exec rows, got {len(exec_rows)}"
    return exec_rows, path_rows, meta_by_state


def aggregate_live_state_paths(
    exec_rows: list[dict[str, Any]],
    path_rows: list[dict[str, Any]],
    meta_by_state: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Deduplicate 3 repetitions into canonical state-path records matching core_utils.aggregate_state_paths."""
    exec_map = {e["execution_id"]: e for e in exec_rows}
    by_er: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for p in path_rows:
        by_er[(p["execution_id"], p["region"])].append(p)

    grouped: dict[tuple[str, str, str, int], list[dict[str, Any]]] = defaultdict(list)
    for (eid, reg), ps in by_er.items():
        for idx, p in enumerate(sorted(ps, key=lambda x: (str(x.get("fdw_branch_id") or ""), str(x["path_id"])))):
            grouped[(p["campaign_id"], p["state_id"], reg, idx)].append(p)

    num_cols = [
        "W", "R_g", "T_w_bytes", "T_w_max_worker_bytes", "T_c_bytes",
        "T_c_outer_bytes", "T_c_internal_bytes", "D_rep_bytes", "D_remote_bytes",
        "B", "E", "R_f", "C", "K_fetch", "S_fetch", "K_times_S",
        "W_max_worker_rows", "W_spread_abs", "W_isf_denom_abs", "I_c",
        "fdw_elapsed_ms", "reg_elapsed_ms",
        "DRF", "Tw_over_W", "Tw_max_over_W", "Tc_over_W", "Tc_over_Ic", "Tr_over_Rg",
        "D_rep_over_W", "B_over_W", "B_over_C", "fdw_visit_cap", "fdw_local_rej",
        "ISF_W", "U_T", "L", "N_D_eff",
    ]
    bool_cols = [
        "regional_agg_present", "gac_agg_present", "window_present",
        "worker_join_present", "intermediate_exchange_present",
        "repartition_present", "broadcast_present", "exchange_type_unknown",
        "worker_spill_present", "regional_spill_present", "multiphase_pipeline",
    ]

    def _num(v: Any) -> float | None:
        if v is None or v == "":
            return None
        try:
            x = float(v)
            return x if math.isfinite(x) else None
        except (TypeError, ValueError):
            return None

    def _bool(v: Any) -> int:
        if isinstance(v, bool):
            return 1 if v else 0
        return 1 if str(v).lower() == "true" else 0

    records: list[dict[str, Any]] = []
    for (camp, sid, reg, b_ord), ps in sorted(grouped.items()):
        p0 = ps[0]
        m = meta_by_state[sid]
        rec: dict[str, Any] = {
            "state_path_id": f"{camp}:{sid}:{reg}:b{b_ord}",
            "campaign_id": camp,
            "panel": m["panel"],
            "subpanel": m["subpanel"],
            "block_id": m["block_id"],
            "reg_wm": m["reg_wm"],
            "wrk_wm": m["wrk_wm"],
            "wan_ms": m["wan_ms"],
            "data_scale": m["data_scale"],
            "schema_name": m["schema_name"],
            "state_id": sid,
            "region": reg,
            "branch_ordinal": b_ord,
            "logical_question_id": m["logical_question_id"],
            "semantic_sql_family": f"{m['schema_name']}:{m['panel']}:{m['logical_question_id']}",
            "topology_id": "r3w2",
            "n_reps": len(ps),
            "agg_locus": Counter(p["agg_locus"] for p in ps).most_common(1)[0][0],
            "p_core_8d_status": Counter(p["p_core_8d_status"] for p in ps).most_common(1)[0][0],
            "C_drained": Counter(str(p["C_drained"]).lower() for p in ps).most_common(1)[0][0] == "true",
        }
        gac_durs = [_num(exec_map[p["execution_id"]].get("gac_duration_ms")) for p in ps if p["execution_id"] in exec_map]
        gac_ok = [x for x in gac_durs if x is not None]
        rec["gac_duration_ms"] = float(np.median(gac_ok)) if gac_ok else None
        for col in num_cols:
            vals = [_num(p.get(col)) for p in ps]
            ok = [v for v in vals if v is not None]
            rec[col] = float(np.median(ok)) if len(ok) == len(ps) and ok else None
        for col in bool_cols:
            vb = [_bool(p.get(col)) for p in ps]
            rec[col] = 1 if sum(vb) * 2 >= len(vb) else 0
        rec["high_skew"] = 1 if (rec["ISF_W"] is not None and rec["ISF_W"] >= 0.35) else 0
        rec["core_bits"] = tuple(rec[t] for t in CORE_TARGETS)
        rec["n_active_core"] = sum(rec["core_bits"])
        rec["is_mixed_core"] = int(rec["n_active_core"] >= 2)
        records.append(rec)
    return records


def evaluate_prospective_h1_on_l2(
    l2_records: list[dict[str, Any]],
    d1_scalers: dict[str, dict[str, FrozenScaler]],
) -> dict[str, Any]:
    """Prospective H1a check on external logistika schema (L2) using strictly FROZEN D1_dev scalers."""
    by_sr = {(r["state_id"], r["region"]): r for r in l2_records}
    p2_pairs: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    p3_pairs: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

    for reg in ("eu", "us", "apac"):
        # P2: scale 4x (L2d_scale4x vs base L2a/L2b 64M_64M)
        for base_s, s4 in (
            ("L2a_LQ1_partial_64M_64M", "L2d_LQ1_partial_4x"),
            ("L2a_LQ1_detail_64M_64M", "L2d_LQ1_detail_4x"),
            ("L2b_LQ5_rep_partial_64M_64M", "L2d_LQ5_rep_partial_4x"),
        ):
            ra, rb = by_sr.get((base_s, reg)), by_sr.get((s4, reg))
            if ra and rb and ra["core_bits"] == rb["core_bits"]:
                p2_pairs.append(("scale_4x", ra, rb))
        # P2: WAN 40ms (L2d_wan40 vs base 64M_64M)
        for base_s, sw in (
            ("L2a_LQ1_partial_64M_64M", "L2d_LQ1_partial_wan40"),
            ("L2a_LQ1_detail_64M_64M", "L2d_LQ1_detail_wan40"),
            ("L2b_LQ5_rep_partial_64M_64M", "L2d_LQ5_rep_partial_wan40"),
        ):
            ra, rb = by_sr.get((base_s, reg)), by_sr.get((sw, reg))
            if ra and rb and ra["core_bits"] == rb["core_bits"]:
                p2_pairs.append(("wan_40ms", ra, rb))
        # P3: aggregation location (partial vs detail)
        for q in ("LQ1", "LQ2"):
            for bt in ("64M_64M", "64M_64K", "64K_64M"):
                ra, rb = by_sr.get((f"L2a_{q}_partial_{bt}", reg)), by_sr.get((f"L2a_{q}_detail_{bt}", reg))
                if ra and rb and ra["core_bits"] != rb["core_bits"]:
                    p3_pairs.append(("agg_locus", ra, rb))
        # P3: colocated vs repartition (LQ5, LQ6)
        for q in ("LQ5", "LQ6"):
            for arm in ("partial", "detail"):
                for bt in ("64M_64M", "64M_64K"):
                    ra, rb = by_sr.get((f"L2b_{q}_col_{arm}_{bt}", reg)), by_sr.get((f"L2b_{q}_rep_{arm}_{bt}", reg))
                    if ra and rb and ra["core_bits"] != rb["core_bits"]:
                        p3_pairs.append(("coloc_vs_rep", ra, rb))
        # P3: isolated worker spill & isolated regional spill
        for q in ("LQ1_partial", "LQ1_detail", "LQ2_partial", "LQ2_detail", "LQ3_raw_sort"):
            r0 = by_sr.get((f"L2a_{q}_64M_64M", reg))
            rw = by_sr.get((f"L2a_{q}_64M_64K", reg))
            rc = by_sr.get((f"L2a_{q}_64K_64M", reg))
            if r0 and rw and r0["core_bits"] != rw["core_bits"]:
                p3_pairs.append(("worker_spill", r0, rw))
            if r0 and rc and r0["core_bits"] != rc["core_bits"]:
                p3_pairs.append(("regional_spill", r0, rc))

    out: dict[str, Any] = {"n_P2": len(p2_pairs), "n_P3": len(p3_pairs), "by_scaler": {}}
    for sc_mode, rep_scalers in d1_scalers.items():
        res_m = {}
        for rep, sc in rep_scalers.items():
            d_p2: list[float] = []
            d_p3: list[float] = []
            by_fac: dict[str, list[float]] = defaultdict(list)
            for fac, ra, rb in p2_pairs:
                va, vb = extract_feature_vector(ra, rep), extract_feature_vector(rb, rep)
                if va is None or vb is None:
                    continue
                d = float(np.linalg.norm(sc.transform([va])[0] - sc.transform([vb])[0]))
                d_p2.append(d)
                by_fac[f"P2:{fac}"].append(d)
            for fac, ra, rb in p3_pairs:
                va, vb = extract_feature_vector(ra, rep), extract_feature_vector(rb, rep)
                if va is None or vb is None:
                    continue
                d = float(np.linalg.norm(sc.transform([va])[0] - sc.transform([vb])[0]))
                d_p3.append(d)
                by_fac[f"P3:{fac}"].append(d)
            mp2 = float(np.median(d_p2)) if d_p2 else None
            mp3 = float(np.median(d_p3)) if d_p3 else None
            res_m[rep] = {
                "pooled_P2_vs_P3_auroc": exact_auroc(d_p2, d_p3),
                "med_P2": mp2,
                "med_P3": mp3,
                "Sep_P3_over_P2": (mp3 / mp2) if (mp2 and mp2 > 1e-12 and mp3 is not None) else None,
                "factor_medians": {k: {"n": len(v), "med": float(np.median(v))} for k, v in sorted(by_fac.items())},
            }
        out["by_scaler"][sc_mode] = res_m
    return out


def evaluate_l2d_invariance(
    l2_records: list[dict[str, Any]],
    freeze_doc: dict[str, Any],
) -> dict[str, Any]:
    """Check cluster stability and FCM TVD under 4x scale and WAN 40ms on external logistika schema."""
    m_doc = freeze_doc["models_by_rep"]["P_core_8D"]
    sc = FrozenScaler.from_dict(m_doc["scaler"])
    m_val = float(freeze_doc["m_primary"])
    by_sr = {(r["state_id"], r["region"]): r for r in l2_records}
    out = {}
    for label, pairs_spec in (
        ("scale_4x", [("L2a_LQ1_partial_64M_64M", "L2d_LQ1_partial_4x"), ("L2a_LQ1_detail_64M_64M", "L2d_LQ1_detail_4x"), ("L2b_LQ5_rep_partial_64M_64M", "L2d_LQ5_rep_partial_4x")]),
        ("wan_40ms", [("L2a_LQ1_partial_64M_64M", "L2d_LQ1_partial_wan40"), ("L2a_LQ1_detail_64M_64M", "L2d_LQ1_detail_wan40"), ("L2b_LQ5_rep_partial_64M_64M", "L2d_LQ5_rep_partial_wan40")]),
    ):
        z_dists = []
        agree = {str(k): {"km": [], "fcm": [], "tvd": []} for k in FIXED_KS}
        for sa, sb in pairs_spec:
            for reg in ("eu", "us", "apac"):
                ra, rb = by_sr.get((sa, reg)), by_sr.get((sb, reg))
                if not ra or not rb:
                    continue
                va, vb = extract_feature_vector(ra, "P_core_8D"), extract_feature_vector(rb, "P_core_8D")
                if va is None or vb is None:
                    continue
                za, zb = sc.transform([va])[0], sc.transform([vb])[0]
                z_dists.append(float(np.linalg.norm(za - zb)))
                for k in FIXED_KS:
                    ckm = np.asarray(m_doc["by_K"][str(k)]["km"]["centers"], dtype=float)
                    cfcm = np.asarray(m_doc["by_K"][str(k)]["fcm"]["centers"], dtype=float)
                    agree[str(k)]["km"].append(int(hard_assign(za[None, :], ckm)[0] == hard_assign(zb[None, :], ckm)[0]))
                    ua = fcm_membership(za[None, :], cfcm, m=m_val)[0]
                    ub = fcm_membership(zb[None, :], cfcm, m=m_val)[0]
                    agree[str(k)]["fcm"].append(int(np.argmax(ua) == np.argmax(ub)))
                    agree[str(k)]["tvd"].append(0.5 * float(np.sum(np.abs(ua - ub))))
        out[label] = {
            "n_paths": len(z_dists),
            "median_z_dist": float(np.median(z_dists)) if z_dists else None,
            "by_K": {
                k: {
                    "km_agree": float(np.mean(v["km"])) if v["km"] else None,
                    "fcm_agree": float(np.mean(v["fcm"])) if v["fcm"] else None,
                    "median_tvd": float(np.median(v["tvd"])) if v["tvd"] else None,
                }
                for k, v in agree.items()
            },
        }
    return out


def spearman_corr(x: list[float], y: list[float]) -> float | None:
    """Exact tie-aware Spearman rank correlation."""
    n = len(x)
    if n < 3:
        return None

    def ranks(a: list[float]) -> np.ndarray:
        arr = np.asarray(a, dtype=float)
        order = np.argsort(arr, kind="mergesort")
        r = np.empty(n, dtype=float)
        i = 0
        while i < n:
            j = i
            while j + 1 < n and arr[order[j + 1]] == arr[order[i]]:
                j += 1
            r[order[i : j + 1]] = 0.5 * (i + j) + 1.0
            i = j + 1
        return r

    rx, ry = ranks(x), ranks(y)
    sx, sy = float(np.std(rx)), float(np.std(ry))
    if sx < 1e-12 or sy < 1e-12:
        return None
    return float(np.corrcoef(rx, ry)[0, 1])


def sym_rel_change(tb: float, t0: float) -> float:
    denom = tb + t0
    return 0.0 if denom <= 0.0 else (tb - t0) / denom


def evaluate_l3_operational(
    l3_records: list[dict[str, Any]],
    v1_0_doc: dict[str, Any],
    v1_1_doc: dict[str, Any],
) -> dict[str, Any]:
    """Supplementary operational memory-response study L3 (live_manifest.md §4).

    - 6 worker work_mem curves (M1_s1, M1_s2, M3_s1, M3_s2, M4_s1, M4_s2):
      model-free Spearman correlation over 15 curve pairs with explicit small-sample caveat
    - 2 coordinator work_mem curves (M2_s1, M2_s2): strictly descriptive (no correlation!)
    - Physical work delta(T_b, T_0) strictly separated from timing delta(t_reg_b, t_reg_0).
    """
    steps = ("64K", "256K", "1M", "4M", "16M")
    by_state: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in l3_records:
        by_state[r["state_id"]].append(r)

    sc0 = FrozenScaler.from_dict(v1_0_doc["models_by_rep"]["P_core_8D"]["scaler"])
    sc1 = FrozenScaler.from_dict(v1_1_doc["models_by_rep"]["P_core_8D"]["scaler"])
    fcm0_k6 = np.asarray(v1_0_doc["models_by_rep"]["P_core_8D"]["by_K"]["6"]["fcm"]["centers"], dtype=float)
    fcm1_k6 = np.asarray(v1_1_doc["models_by_rep"]["P_core_8D"]["by_K"]["6"]["fcm"]["centers"], dtype=float)

    def summarize_curve(curve_id: str, prefix: str, sweep_char: str, work_col: str) -> dict[str, Any]:
        step_work = {}
        step_time = {}
        for stp in steps:
            rs = by_state[f"{prefix}_{sweep_char}{stp}"]
            step_work[stp] = float(np.median([r[work_col] for r in rs if r[work_col] is not None]))
            step_time[stp] = float(np.median([r["reg_elapsed_ms"] for r in rs if r["reg_elapsed_ms"] is not None]))
        t0 = step_work["64K"]
        rt0 = step_time["64K"]
        delta_phys = [sym_rel_change(step_work[s], t0) for s in steps[1:]]
        delta_time = [sym_rel_change(step_time[s], rt0) for s in steps[1:]]

        # Initial state-path profile at 64K (median across 3 regions)
        r0s = by_state[f"{prefix}_{sweep_char}64K"]
        p8_0 = np.median([extract_feature_vector(r, "P_core_8D") for r in r0s], axis=0)
        z0 = sc0.transform([p8_0])[0]
        z1 = sc1.transform([p8_0])[0]
        u0 = fcm_membership(z0[None, :], fcm0_k6, m=2.0)[0]
        u1 = fcm_membership(z1[None, :], fcm1_k6, m=2.0)[0]
        rep0 = float(np.median([r["repartition_present"] for r in r0s]))
        base_vec = np.array([math.log1p(t0), rep0], dtype=float)
        return {
            "curve_id": curve_id,
            "work_col": work_col,
            "raw_work_bytes": step_work,
            "raw_reg_elapsed_ms": step_time,
            "delta_phys_vec": delta_phys,
            "delta_time_vec": delta_time,
            "z0_v1_0": z0.tolist(),
            "z1_v1_1": z1.tolist(),
            "u0_fcm6": u0.tolist(),
            "u1_fcm6": u1.tolist(),
            "baseline_init_vec": base_vec.tolist(),
        }

    wrk_specs = [
        ("M1_s1", "L3_M1_s1", "w", "T_w_bytes"),
        ("M1_s2", "L3_M1_s2", "w", "T_w_bytes"),
        ("M3_s1", "L3_M3_s1", "w", "T_w_bytes"),
        ("M3_s2", "L3_M3_s2", "w", "T_w_bytes"),
        ("M4_s1", "L3_M4_s1", "w", "T_w_bytes"),
        ("M4_s2", "L3_M4_s2", "w", "T_w_bytes"),
    ]
    reg_specs = [
        ("M2_s1", "L3_M2_s1", "r", "T_c_bytes"),
        ("M2_s2", "L3_M2_s2", "r", "T_c_bytes"),
    ]
    wrk_curves = [summarize_curve(*sp) for sp in wrk_specs]
    reg_curves = [summarize_curve(*sp) for sp in reg_specs]

    # Normalize simple baseline across the 6 worker curves (z-score of [log1p(Tw0), rep])
    B_mat = np.array([c["baseline_init_vec"] for c in wrk_curves], dtype=float)
    b_std = np.std(B_mat, axis=0)
    b_std[b_std < 1e-12] = 1.0
    B_norm = (B_mat - np.mean(B_mat, axis=0)) / b_std

    # 15 pairwise distances across the 6 worker curves
    y_phys, y_time = [], []
    x_v10, x_v11, x_u10, x_u11, x_base = [], [], [], [], []
    for i, j in itertools.combinations(range(len(wrk_curves)), 2):
        ci, cj = wrk_curves[i], wrk_curves[j]
        y_phys.append(float(np.linalg.norm(np.array(ci["delta_phys_vec"]) - np.array(cj["delta_phys_vec"]))))
        y_time.append(float(np.linalg.norm(np.array(ci["delta_time_vec"]) - np.array(cj["delta_time_vec"]))))
        x_v10.append(float(np.linalg.norm(np.array(ci["z0_v1_0"]) - np.array(cj["z0_v1_0"]))))
        x_v11.append(float(np.linalg.norm(np.array(ci["z1_v1_1"]) - np.array(cj["z1_v1_1"]))))
        x_u10.append(0.5 * float(np.sum(np.abs(np.array(ci["u0_fcm6"]) - np.array(cj["u0_fcm6"])))))
        x_u11.append(0.5 * float(np.sum(np.abs(np.array(ci["u1_fcm6"]) - np.array(cj["u1_fcm6"])))))
        x_base.append(float(np.linalg.norm(B_norm[i] - B_norm[j])))

    return {
        "status": "supplementary_operational_study",
        "n_worker_curves": len(wrk_curves),
        "n_worker_curve_pairs": len(y_phys),
        "worker_curves": wrk_curves,
        "worker_spearman_vs_physical_response": {
            "v1_0_P_core_8D": spearman_corr(x_v10, y_phys),
            "v1_1_P_core_8D": spearman_corr(x_v11, y_phys),
            "v1_0_FCM6_TVD": spearman_corr(x_u10, y_phys),
            "v1_1_FCM6_TVD": spearman_corr(x_u11, y_phys),
            "baseline_init_spill_plus_rep": spearman_corr(x_base, y_phys),
        },
        "worker_spearman_vs_time_response": {
            "v1_0_P_core_8D": spearman_corr(x_v10, y_time),
            "v1_1_P_core_8D": spearman_corr(x_v11, y_time),
            "baseline_init_spill_plus_rep": spearman_corr(x_base, y_time),
        },
        "coordinator_curves_descriptive_only": reg_curves,
    }


def render_live_summary_md(res: dict[str, Any]) -> str:
    lines = [
        "# Prospektivna live evaluacija (Faza 5: L1–L3, 324 mjerena izvršenja)",
        "",
        "> **Svi rezultati ispod su 100% prospektivni (nulto ponovno treniranje / refitovanje).**",
        "> Oba zamrznuta modela — **`v1.0-frozen`** (`median_iqr`, `model_freeze.json`) i **`v1.1-zscore`** (`zscore`, `model_freeze_v1_1_zscore.json`) — evaluirani su paralelno nad potpuno istim novim tragovima (`324` izvršenja = `972` regionalne putanje, `108` stanja = `324` kanonskih `state-path` zapisa), uz unaprijed fiksirane tačke **`K = 6`** i **`K = 12`**.",
        "",
        "## 1. Sažetak kvaliteta snimanja i ostvarenih fizičkih režima",
        "",
        f"- **Ukupno mjerenih izvršenja:** `{res['inventory_audit']['n_executions']}` / `324` (`100%` SHA-256 verifikovano, `0` grešaka parsiranja).",
        f"- **Ukupno regionalnih putanja:** `{res['inventory_audit']['n_raw_paths']}` (`{res['inventory_audit']['n_state_paths']}` kanonskih `state-path` zapisa).",
        f"- **Potpunost `P_core 8D` (`observed`):** `{res['inventory_audit']['p_core_8d_observed']}` / `{res['inventory_audit']['n_state_paths']}`.",
        f"- **Ostvareni `L2` mehanizmi (ranije `0` u staroj logističkoj kampanji):** "
        f"`repartition = {res['inventory_audit']['l2_mechanism_counts']['repartition']}`, "
        f"`worker_spill = {res['inventory_audit']['l2_mechanism_counts']['worker_spill']}`, "
        f"`regional_spill = {res['inventory_audit']['l2_mechanism_counts']['regional_spill']}`, "
        f"`high_skew (ISF_W >= 0,35) = {res['inventory_audit']['l2_mechanism_counts']['high_skew']}`, "
        f"`window_only = {res['inventory_audit']['l2_mechanism_counts']['window']}`.",
        "",
        "## 2. Prospektivni H1 na vanjskoj shemi `logistika` (`L2`, zamrznuti `D1_dev` skaleri)",
        "",
        f"Parovi iz `L2`: `P2 = {res['prospective_H1_L2']['n_P2']}` (`4×` skala + `WAN 40 ms`), `P3 = {res['prospective_H1_L2']['n_P3']}` (`agg_locus`, `coloc vs repartition`, `worker_spill`, `regional_spill`).",
        "",
        "| Skaler (`D1_dev` zamrznut) | Reprezentacija | `P2 vs P3` AUROC | `Sep(P3/P2)` | `P2:scale 4×` | `P2:WAN 40ms` | `P3:coloc↔rep` | `P3:agg` | `P3:wsp` | `P3:rsp` |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for sc_m in ("median_iqr", "zscore"):
        for rep, rv in res["prospective_H1_L2"]["by_scaler"][sc_m].items():
            fm = rv["factor_medians"]
            def _fm(k: str) -> str:
                return f"{fm[k]['med']:.3f}" if k in fm else "—"
            sep = f"{rv['Sep_P3_over_P2']:.2f}×" if rv["Sep_P3_over_P2"] is not None else "∞"
            lines.append(
                f"| `{sc_m}` | `{rep}` | `{rv['pooled_P2_vs_P3_auroc']:.4f}` | {sep} | "
                f"{_fm('P2:scale_4x')} | {_fm('P2:wan_40ms')} | {_fm('P3:coloc_vs_rep')} | "
                f"{_fm('P3:agg_locus')} | {_fm('P3:worker_spill')} | {_fm('P3:regional_spill')} |"
            )

    lines.extend([
        "",
        "## 3. Prospektivni H3a mašinski statusi prolaznosti (`v1.0-frozen` vs `v1.1-zscore`, fiksni `K = 6` i `K = 12`)",
        "",
    ])
    for vlabel, vkey in (("v1.0-frozen (`median_iqr`)", "v1_0_frozen"), ("v1.1-zscore (`zscore`)", "v1_1_zscore")):
        lines.append(f"### {vlabel}")
        lines.append("")
        for k_str in ("6", "12"):
            lines.append(f"#### Fiksni `K = {k_str}`")
            lines.append("")
            sample_s = next(iter(res["prospective_H3"][vkey]["sets"].values()))
            mk0 = sample_s["by_K"][k_str]["methods"]
            hdr_m = [f"`{m}` (B≤`{mk0[m]['ALL']['ruleB_thr_devPlus008']:.4f}`)" for m in METHODS]
            ref_p = [f"`{m}`: `dev_OOF={mk0[m]['ALL']['dev_OOF_ref']:.4f}` → `B≤{mk0[m]['ALL']['ruleB_thr_devPlus008']:.4f}`" for m in METHODS]
            lines.append(f"> **Pragovi Pravila B po metodi (`dev_OOF + 0,080`):** " + "; ".join(ref_p) + ".")
            lines.append("")
            lines.append("| Prospektivni panel (`sp`/`fam`/`uns`) | Podskup | `fam_trPrev` (`A≤0,60×`) | " + " | ".join(hdr_m) + " |")
            lines.append("|---|---|---:|---|---|---|---|")
            for sname, sres in res["prospective_H3"][vkey]["sets"].items():
                for sub in ("ALL", "KNOWN_COMBOS"):
                    if sub == "KNOWN_COMBOS" and sres["n_unseen"] == 0:
                        continue
                    mk = sres["by_K"][k_str]["methods"]
                    r0 = mk["KM-hard"][sub]
                    if r0["famBS"] is None:
                        continue
                    prev_col = f"{r0['fam_trPrev']:.4f} (`{r0['ruleA_thr_060prev']:.4f}`)"
                    cells = []
                    for meth in METHODS:
                        rm = mk[meth][sub]
                        ab = ("✓" if rm["ruleA_pass"] else "✗") + "/" + ("✓" if rm["ruleB_pass"] else "✗")
                        cells.append(f"`{rm['famBS']:.4f}` **{rm['verdict']}** ({ab})")
                    tag = f"`{sname}` ({sres['n_state_paths']}/{sres['n_fam_all']}/{sres['n_unseen']})" if sub == "ALL" else "↳ *samo poznati*"
                    lines.append(f"| {tag} | `{sub}` | {prev_col} | " + " | ".join(cells) + " |")
            lines.append("")

        lines.append(f"#### Prospektivni H3b — neviđene kombinacije u `L1` i `L2` s dvojnom granicom ($E_{{\\min}}^{{\\mathrm{{hard}}}}$ vs $E_{{\\min}}^{{\\mathrm{{conv}}}}$) [{vkey}]")
        lines.append("")
        lines.append("| Panel | Kombinacija `(ragg,rep,wsp,rsp)` (`n`) | $K$ | $E_{\\min}^{\\mathrm{hard}}$ (`KM`/`FCM`) | $E_{\\min}^{\\mathrm{conv}}$ (`KM`/`FCM`) | `KM-hard` | `KM-soft` | `FCM-hard` | `FCM-soft` |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|")
        for sname in ("L1_H3b_L1a_L1b", "L1_H3a_L1c_L1d", "L2_all"):
            sres = res["prospective_H3"][vkey]["sets"][sname]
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

        # Per-target Brier on L2_all (with real positive cases!)
        lines.append(f"#### Po pojedinačnim metama na `L2_all` (sa stvarnim pozitivnim slučajevima repartition/spill/skew) [{vkey}]")
        lines.append("")
        lines.append("| $K$ | Metoda | `regional_agg` | `repartition` | `worker_spill` | `regional_spill` |")
        lines.append("|---:|---|---:|---:|---:|---:|")
        for k_str in ("6", "12"):
            mk = res["prospective_H3"][vkey]["sets"]["L2_all"]["by_K"][k_str]["methods"]
            for meth in METHODS:
                pt = mk[meth]["per_target_brier_unweighted"]
                lines.append(
                    f"| {k_str} | `{meth}` | {pt['regional_agg_present']:.4f} | {pt['repartition_present']:.4f} | "
                    f"{pt['worker_spill_present']:.4f} | {pt['regional_spill_present']:.4f} |"
                )
        lines.append("")

    # L2d Scale 4x and WAN 40ms invariance
    lines.extend([
        "## 4. Stabilnost klastera na `L2d` (`4×` skala i `WAN = 40 ms`, vanjska shema `logistika`)",
        "",
        "| Verzija | Prelaz (`n` putanja) | Medijan `z`-pomaka | `K=6` slaganje (`KM` / `FCM`) | `K=6` TVD | `K=12` slaganje (`KM` / `FCM`) | `K=12` TVD |",
        "|---|---|---:|---|---:|---|---:|",
    ])
    for vkey in ("v1_0_frozen", "v1_1_zscore"):
        for tr, td in res["prospective_H3"][vkey]["l2d_invariance"].items():
            k6, k12 = td["by_K"]["6"], td["by_K"]["12"]
            lines.append(
                f"| `{vkey}` | `{tr}` ({td['n_paths']}) | `{td['median_z_dist']:.4f}` | "
                f"{k6['km_agree']*100:.1f}% / {k6['fcm_agree']*100:.1f}% | `{k6['median_tvd']:.4f}` | "
                f"{k12['km_agree']*100:.1f}% / {k12['fcm_agree']*100:.1f}% | `{k12['median_tvd']:.4f}` |"
            )

    # L3 Operational Study
    l3 = res["L3_operational_study"]
    lines.extend([
        "",
        "## 5. Dopunska operativna studija `L3` (8 memorijskih krivih: `6` worker + `2` koordinator)",
        "",
        f"> **Ograda o veličini uzorka (`live_manifest.md §4`):** worker korelacija računa se nad samo **`{l3['n_worker_curves']}` krivih (`{l3['n_worker_curve_pairs']}` parova)**; koordinatorove krive (`M2_s1`, `M2_s2`) analiziraju se isključivo deskriptivno.",
        "",
        "### 5.1. Fizičke krive odziva (`raw_work_bytes` kroz `64K → 256K → 1M → 4M → 16M`)",
        "",
        "| Kriva (sloj) | `64K` | `256K` | `1M` | `4M` | `16M` | `δ_phys` (`256K..16M`) | `δ_time` (`256K..16M`) |",
        "|---|---:|---:|---:|---:|---:|---|---|",
    ])
    for c in l3["worker_curves"] + l3["coordinator_curves_descriptive_only"]:
        rw = c["raw_work_bytes"]
        dp = ", ".join(f"{x:+.2f}" for x in c["delta_phys_vec"])
        dt = ", ".join(f"{x:+.2f}" for x in c["delta_time_vec"])
        lines.append(
            f"| `{c['curve_id']}` ({c['work_col']}) | {rw['64K']/1e6:.2f}M | {rw['256K']/1e6:.2f}M | "
            f"{rw['1M']/1e6:.2f}M | {rw['4M']/1e6:.2f}M | {rw['16M']/1e6:.2f}M | `{dp}` | `{dt}` |"
        )
    lines.extend([
        "",
        "### 5.2. Spearmanova korelacija udaljenosti početnog profila (`64K`) i krive odziva (`6` worker krivih / `15` parova)",
        "",
        "| Prediktor početnog stanja (`64K`) | Spearman $\\rho$ vs fizički odziv $\\delta(T_w)$ | Spearman $\\rho$ vs vremenski odziv $\\delta(t_{\\mathrm{reg}})$ |",
        "|---|---:|---:|",
    ])
    sp_p = l3["worker_spearman_vs_physical_response"]
    sp_t = l3["worker_spearman_vs_time_response"]
    for k in sp_p:
        vp = f"{sp_p[k]:+.4f}" if sp_p[k] is not None else "—"
        vt = f"{sp_t.get(k):+.4f}" if sp_t.get(k) is not None else "—"
        lines.append(f"| `{k}` | `{vp}` | `{vt}` |")

    return "\n".join(lines) + "\n"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    digests = verify_all_checksums()
    print("Verified all v1.0 & v1.1 protocol + frozen model SHA-256 checksums!", flush=True)

    exec_rows, path_rows, meta_by_state = extract_live_inventory()
    live_records = aggregate_live_state_paths(exec_rows, path_rows, meta_by_state)
    print(f"Aggregated {len(live_records)} canonical state-paths from {len(exec_rows)} executions ({len(path_rows)} raw paths).", flush=True)

    # Load frozen models (ZERO REFIT!) and their locked D1_dev OOF references
    v1_0_doc = json.loads((CJEV_DIR / "model_freeze.json").read_text(encoding="utf-8"))
    v1_1_doc = json.loads((CJEV_DIR / "model_freeze_v1_1_zscore.json").read_text(encoding="utf-8"))
    h2_off = json.loads((CJEV_DIR / "rezultati_offline" / "h2_offline_results.json").read_text(encoding="utf-8"))
    v1_0_oof = {str(k): {m: h2_off["H2_primary_P_core_8D_m2"]["by_K"][str(k)]["methods"][m]["brier_all_fam"]["mean"] for m in METHODS} for k in FIXED_KS}
    v1_1_oof = {str(k): {m: h2_off["H2_sensitivity_zscore"]["by_K"][str(k)]["methods"][m]["brier_all_fam"]["mean"] for m in METHODS} for k in FIXED_KS}

    # Fit D1_dev scalers for B0, B1, B2, B3, B4 strictly from D1_dev inventory for prospective L2 H1 check!
    from core_utils import D1_DEV_CAMPAIGNS, aggregate_state_paths, load_inventory
    e_off, p_off, _ = load_inventory()
    d1_off = [r for r in aggregate_state_paths(e_off, p_off) if r["campaign_id"] in D1_DEV_CAMPAIGNS]
    d1_scalers: dict[str, dict[str, FrozenScaler]] = {}
    for sc_m in ("median_iqr", "zscore"):
        d1_scalers[sc_m] = {}
        for rep in ("B0_time_fdw", "B1_match_8D", "B2_match_8D", "B3_match_8D", "B4_match_8D"):
            vecs = [extract_feature_vector(r, rep) for r in d1_off]
            X = np.asarray([v for v in vecs if v is not None], dtype=float)
            d1_scalers[sc_m][rep] = FrozenScaler(sc_m).fit(X)

    l1_rec = [r for r in live_records if r["panel"] == "L1"]
    l2_rec = [r for r in live_records if r["panel"] == "L2"]
    l3_rec = [r for r in live_records if r["panel"] == "L3"]

    # Mechanism realization audit
    l2_mechs = {
        "repartition": sum(r["repartition_present"] for r in l2_rec),
        "worker_spill": sum(r["worker_spill_present"] for r in l2_rec),
        "regional_spill": sum(r["regional_spill_present"] for r in l2_rec),
        "regional_agg": sum(r["regional_agg_present"] for r in l2_rec),
        "high_skew": sum(r["high_skew"] for r in l2_rec),
        "window": sum(r["window_present"] for r in l2_rec),
    }
    inv_audit = {
        "n_executions": len(exec_rows),
        "n_raw_paths": len(path_rows),
        "n_state_paths": len(live_records),
        "p_core_8d_observed": sum(1 for r in live_records if r["p_core_8d_status"] == "observed"),
        "by_subpanel_core_bits": {
            sp: {str(k): v for k, v in sorted(Counter(r["core_bits"] for r in live_records if r["subpanel"] == sp).items())}
            for sp in sorted({r["subpanel"] for r in live_records})
        },
        "l2_mechanism_counts": l2_mechs,
    }

    # Prospective H1 on L2
    h1_l2 = evaluate_prospective_h1_on_l2(l2_rec, d1_scalers)

    # Prospective H3a / H3b evaluation sets (strictly separating L1a+L1b H3b from L1c+L1d H3a!)
    eval_sets = {
        "L1_H3b_L1a_L1b": [r for r in l1_rec if r["subpanel"] in ("L1a", "L1b")],
        "L1_H3a_L1c_L1d": [r for r in l1_rec if r["subpanel"] in ("L1c", "L1d")],
        "L2_all": l2_rec,
        "L2a_spill_agg_win": [r for r in l2_rec if r["subpanel"] == "L2a"],
        "L2b_rep_vs_coloc": [r for r in l2_rec if r["subpanel"] == "L2b"],
        "L2c_skew_vs_unif": [r for r in l2_rec if r["subpanel"] == "L2c"],
        "L2d_scale4x_wan40": [r for r in l2_rec if r["subpanel"] in ("L2d_scale4x", "L2d_wan40")],
    }
    h3_prosp = {}
    for vkey, fdoc, oof_map in (
        ("v1_0_frozen", v1_0_doc, v1_0_oof),
        ("v1_1_zscore", v1_1_doc, v1_1_oof),
    ):
        h3_prosp[vkey] = {
            "sets": {sn: machine_audit_h3_set(sr, fdoc, oof_map, "P_core_8D") for sn, sr in eval_sets.items()},
            "l2d_invariance": evaluate_l2d_invariance(l2_rec, fdoc),
        }

    # Supplementary operational study L3
    l3_eval = evaluate_l3_operational(l3_rec, v1_0_doc, v1_1_doc)

    # Include cluster restoration status if available
    rest_path = CAMPAIGN_DIR / "restoration_verified.json"
    rest_status = json.loads(rest_path.read_text(encoding="utf-8")) if rest_path.exists() else None

    full_res = {
        "checksums_verified": digests,
        "inventory_audit": inv_audit,
        "prospective_H1_L2": h1_l2,
        "prospective_H3": h3_prosp,
        "L3_operational_study": l3_eval,
        "cluster_restoration": rest_status,
    }
    (OUT_DIR / "live_prospective_results.json").write_text(
        json.dumps(full_res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    md = render_live_summary_md(full_res)
    (CJEV_DIR / "LIVE_RESULTS_SUMMARY.md").write_text(md, encoding="utf-8")
    print("\nWrote live_prospective_results.json and LIVE_RESULTS_SUMMARY.md cleanly!", flush=True)


if __name__ == "__main__":
    main()
