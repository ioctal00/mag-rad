#!/usr/bin/env python3
"""Phase 1 Pre-Freeze Audits (Reviewer Corrections #2, #3, #7, #10).

Strictly read-only over frozen artifacts and existing Phase 1 extractions.
Produces `prefreeze_audits.json` answering:
  - Correction #2: Full 3x2 matrix (B1/B2/P_rel x {8D, 11D-BRg, 11D-BW}) with matched
    14-operand B1_match_11D / B2_match_11D (no duplicate operands).
  - Correction #3: S+ constant-spill stratum with ALL spill coordinates removed
    (8D_no_spill, 8D_no_spill_eq_group, 11D_BRg_no_spill) + spill-intensity diagnostics +
    sub-pattern breakdown ((0,1) vs (1,1)) + explicit cross-stratum labeling on L2 S+.
  - Correction #7: Archival audit of existing `fetch_size` (C/(K_f*S_f)) and late-GAC-filter
    (R_f/C) controlled pairs across D1_dev, D2_retro, and L1-L3.
  - Correction #10: Exact empirical decomposition of old D1_dev P2 pairs (n=3,030) explaining
    the 8D -> 11D Sep drop (27.43x -> 8.47x / 7.92x): scan-strategy changes, factor breakdown,
    per-coordinate squared-distance contribution, and concrete pair examples.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[3]
CJEV_DIR = REPO_ROOT / "benchmarks" / "reprezentacije-v1" / "cjevovod"
OUT_DIR = Path(__file__).resolve().parent

sys.path.insert(0, str(CJEV_DIR))
sys.path.insert(0, str(OUT_DIR))

from core_utils import (  # noqa: E402
    D1_DEV_CAMPAIGNS,
    FrozenScaler,
    aggregate_state_paths,
    block_bootstrap_ci,
    exact_auroc,
    extract_feature_vector,
    load_inventory,
)
from run_h1_offline import build_state_path_pairs  # noqa: E402
import run_phase1_analyses as p1  # noqa: E402


def _lp(v: float | None) -> float | None:
    if v is None or not math.isfinite(v) or v < 0:
        return None
    return math.log1p(v)


def get_vec_ext(rec: dict[str, Any], rep: str) -> list[float] | None:
    """Extended vector extractor including matched 14-operand B1_match_11D and B2_match_11D."""
    if rep == "B1_match_11D":
        b1_8 = extract_feature_vector(rec, "B1_match_8D")
        if b1_8 is None:
            return None
        # B1_match_8D already contains W and R_g; append ONLY unique new raw operands: B, A_w_blocks, J_agg_rows
        extra = [rec.get("B"), rec.get("A_w_blocks"), rec.get("J_agg_rows")]
        if any(v is None or not math.isfinite(float(v)) or float(v) < 0 for v in extra):
            return None
        return b1_8 + [float(v) for v in extra]  # type: ignore[arg-type]
    if rep == "B2_match_11D":
        raw = get_vec_ext(rec, "B1_match_11D")
        return [_lp(v) for v in raw] if raw is not None else None  # type: ignore[return-value]
    return p1.get_vec(rec, rep)


def attach_scan_and_join_sigs(records: list[dict[str, Any]], ext_csv: Path) -> None:
    """Attach canonical scan_types & join_types sets/counts per state-path."""
    with ext_csv.open(encoding="utf-8") as f:
        ext_rows = list(csv.DictReader(f))
    by_er: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for r in ext_rows:
        by_er[(r["execution_id"], r["region"])].append(r)
    grouped: dict[tuple[str, str, str, int], list[dict[str, str]]] = defaultdict(list)
    for (eid, reg), ps in by_er.items():
        for idx, r in enumerate(sorted(ps, key=lambda x: (x.get("fdw_branch_id", ""), x["path_id"]))):
            grouped[(r["campaign_id"], r["state_id"], reg, idx)].append(r)
    for rec in records:
        key = (rec["campaign_id"], rec["state_id"], rec["region"], rec["branch_ordinal"])
        ps = grouped.get(key, [])
        scan_sigs = [tuple(sorted(json.loads(p["scan_types_json"]).keys())) for p in ps]
        join_sigs = [tuple(sorted(json.loads(p["join_types_json"]).keys())) for p in ps]
        rec["scan_sig"] = Counter(scan_sigs).most_common(1)[0][0] if scan_sigs else ()
        rec["join_sig"] = Counter(join_sigs).most_common(1)[0][0] if join_sigs else ()
        # Total scan counts from first rep for display
        rec["scan_counts_rep0"] = json.loads(ps[0]["scan_types_json"]) if ps else {}
        rec["join_counts_rep0"] = json.loads(ps[0]["join_types_json"]) if ps else {}
        rec["has_index_or_bitmap_scan"] = any(
            st in ("Index Scan", "Index Only Scan", "Bitmap Heap Scan") for st in rec["scan_sig"]
        )


def fit_d1_oof_ext(
    d1_recs: list[dict[str, Any]],
    rep: str,
    scaler_mode: str = "zscore",
) -> tuple[dict[str, np.ndarray], FrozenScaler]:
    fams = sorted({r["semantic_sql_family"] for r in d1_recs})
    z_oof: dict[str, np.ndarray] = {}
    for hold in fams:
        tr = [get_vec_ext(r, rep) for r in d1_recs if r["semantic_sql_family"] != hold]
        tr_ok = [v for v in tr if v is not None]
        sc = FrozenScaler(scaler_mode).fit(np.asarray(tr_ok, dtype=float))
        for r in d1_recs:
            if r["semantic_sql_family"] == hold:
                v = get_vec_ext(r, rep)
                if v is not None:
                    z_oof[r["state_path_id"]] = sc.transform(np.asarray([v], dtype=float))[0]
    all_ok = [v for v in (get_vec_ext(r, rep) for r in d1_recs) if v is not None]
    full_sc = FrozenScaler(scaler_mode).fit(np.asarray(all_ok, dtype=float))
    return z_oof, full_sc


def safe_sep(med_p3: float, med_p2: float) -> float | str:
    if med_p2 <= 1e-12:
        return "inf" if med_p3 > 1e-12 else "undefined"
    return float(med_p3 / med_p2)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT_DIR / "prefreeze_audits.json")
    output = parser.parse_args().out
    exec_rows, path_rows, pair_rows = load_inventory()
    all_off_recs = aggregate_state_paths(exec_rows, path_rows)
    p1.attach_11d_to_state_paths(all_off_recs, OUT_DIR / "extension_11d_raw_offline.csv")
    attach_scan_and_join_sigs(all_off_recs, OUT_DIR / "extension_11d_raw_offline.csv")

    d1_recs = [r for r in all_off_recs if r["campaign_id"] in D1_DEV_CAMPAIGNS]
    d1_pairs = build_state_path_pairs(all_off_recs, pair_rows, set(D1_DEV_CAMPAIGNS))

    live_recs, _ = p1.load_live_state_paths()
    attach_scan_and_join_sigs(live_recs, OUT_DIR / "extension_11d_raw_live.csv")
    l2_recs = [r for r in live_recs if r["campaign_id"] == "L2"]
    l2_pairs = p1.build_l2_all_pairs(l2_recs)

    # Strict common state-paths across ALL compared representations
    all_base_reps = (
        "B0_time_fdw", "B1_match_8D", "B2_match_8D", "B1_match_11D", "B2_match_11D",
        "P_core_8D", "P_cand_11D_BRg", "P_cand_11D",
    )
    strict_ids = {
        r["state_path_id"] for r in d1_recs
        if all(get_vec_ext(r, rn) is not None for rn in all_base_reps)
    }
    d1_strict = [r for r in d1_recs if r["state_path_id"] in strict_ids]

    oof_z: dict[str, dict[str, np.ndarray]] = {}
    full_sc: dict[str, FrozenScaler] = {}
    for rn in all_base_reps:
        zo, sc = fit_d1_oof_ext(d1_strict, rn, "zscore")
        oof_z[rn] = zo
        full_sc[rn] = sc

    d1_p2 = [p for p in d1_pairs if p["cat"] == "P2" and p["a"]["state_path_id"] in strict_ids and p["b"]["state_path_id"] in strict_ids]
    d1_p3 = [p for p in d1_pairs if p["cat"] == "P3" and p["a"]["state_path_id"] in strict_ids and p["b"]["state_path_id"] in strict_ids]
    d1_p2_scale = [p for p in d1_p2 if p["factor"] == "data_scale"]

    # =========================================================================
    # AUDIT 1 (Correction #2): 3 x 2 Matrix (B1, B2, Rel x {8D, 11D-BRg, 11D-BW})
    # =========================================================================
    w_8d_no_spill = np.array([1, 0, 0, 0, 1, 1, 1, 1], dtype=float)
    w_8d_no_spill_grp = np.array([1.0, 0.0, 0.0, 0.0, 1.0, 0.5, 0.5, 1.0], dtype=float)
    w_11d_no_spill = np.array([1, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1], dtype=float)

    matrix_specs: list[tuple[str, str, np.ndarray | None]] = [
        ("B0_time_fdw", "B0_time_fdw", None),
        ("B1_match_8D", "B1_match_8D", None),
        ("B1_match_11D", "B1_match_11D", None),
        ("B2_match_8D", "B2_match_8D", None),
        ("B2_match_11D", "B2_match_11D", None),
        ("P_core_8D_eq_coord", "P_core_8D", p1.W_8D_COORD),
        ("P_core_8D_eq_group", "P_core_8D", p1.W_8D_GROUP),
        ("P_core_8D_no_spill", "P_core_8D", w_8d_no_spill),
        ("P_core_8D_no_spill_eq_group", "P_core_8D", w_8d_no_spill_grp),
        ("P_cand_11D_BRg_eq_coord", "P_cand_11D_BRg", p1.W_11D_COORD),
        ("P_cand_11D_BRg_eq_group", "P_cand_11D_BRg", p1.W_11D_GROUP),
        ("P_cand_11D_BRg_no_spill", "P_cand_11D_BRg", w_11d_no_spill),
        ("P_cand_11D_BW_eq_coord", "P_cand_11D", p1.W_11D_COORD),
        ("P_cand_11D_BW_eq_group", "P_cand_11D", p1.W_11D_GROUP),
    ]

    def _eval_d1(base: str, w: np.ndarray | None) -> dict[str, Any]:
        zm = oof_z[base]
        fp2, fp3 = defaultdict(list), defaultdict(list)
        ap2, ap3, ap2s = [], [], []
        for p in d1_p2:
            d = p1.weighted_dist(zm[p["a"]["state_path_id"]], zm[p["b"]["state_path_id"]], w)
            fp2[p["family"]].append(d)
            ap2.append(d)
            if p["factor"] == "data_scale":
                ap2s.append(d)
        for p in d1_p3:
            d = p1.weighted_dist(zm[p["a"]["state_path_id"]], zm[p["b"]["state_path_id"]], w)
            fp3[p["family"]].append(d)
            ap3.append(d)
        fa = {f: exact_auroc(fp2[f], fp3[f]) for f in sorted(set(fp2) & set(fp3))}
        fa = {k: v for k, v in fa.items() if v is not None}
        mp2, mp3, mp2s = float(np.median(ap2)), float(np.median(ap3)), float(np.median(ap2s))
        return {
            "family_auroc": block_bootstrap_ci(fa),
            "pooled_auroc": exact_auroc(ap2, ap3),
            "med_P2": mp2, "med_P2_scale": mp2s, "med_P3": mp3,
            "Sep": safe_sep(mp3, mp2),
        }

    def _eval_l2(base: str, w: np.ndarray | None) -> dict[str, Any]:
        sc = full_sc[base]
        def _d(ra: dict[str, Any], rb: dict[str, Any]) -> float:
            va, vb = get_vec_ext(ra, base), get_vec_ext(rb, base)
            assert va is not None and vb is not None
            return p1.weighted_dist(sc.transform([va])[0], sc.transform([vb])[0], w)
        d_sc = [_d(ra, rb) for _, ra, rb in l2_pairs["P2_scale"]]
        d_all = d_sc + [_d(ra, rb) for _, ra, rb in l2_pairs["P2_wan"]]
        d_p3 = [_d(ra, rb) for _, ra, rb in l2_pairs["P3_orig"]]
        d_sk = [_d(ra, rb) for _, ra, rb in l2_pairs["P3_skew"]]
        m_sc, m_p3 = float(np.median(d_sc)), float(np.median(d_p3))
        return {
            "pooled_all_P2_vs_P3": exact_auroc(d_all, d_p3),
            "scale_only_P2_vs_P3": exact_auroc(d_sc, d_p3),
            "med_P2_scale": m_sc, "med_P3": m_p3,
            "Sep_scale_only": safe_sep(m_p3, m_sc),
            "skew_vs_P2_scale_auroc": exact_auroc(d_sc, d_sk),
        }

    audit_3x2 = {
        "d1_n_strict_state_paths": len(d1_strict),
        "b1_match_11d_operands": [
            "W", "R_g", "T_w_bytes", "T_w_max_worker_bytes", "T_c_bytes",
            "W_spread_abs", "W_isf_denom_abs", "C", "K_times_S", "R_f", "D_rep_bytes",
            "B", "A_w_blocks", "J_agg_rows",
        ],
        "results": {
            name: {"d1_dev": _eval_d1(base, w), "l2_prospective": _eval_l2(base, w)}
            for name, base, w in matrix_specs
        },
    }

    # =========================================================================
    # AUDIT 2 (Correction #3): S+ constant-spill stratum WITH & WITHOUT spill coords
    # =========================================================================
    d1_ctrl_skew = [
        p for p in d1_pairs
        if p["factor"] in ("worker_skew", "disperse_hot_shards")
        and p["a"]["state_path_id"] in strict_ids and p["b"]["state_path_id"] in strict_ids
        and abs((p["a"].get("ISF_W") or 0.0) - (p["b"].get("ISF_W") or 0.0)) >= 0.10
    ]

    d1_p2_splus_all = [(p["a"], p["b"]) for p in d1_p2 if p1.spill_stratum(p["a"], p["b"]).startswith("S+_const")]
    d1_p2_splus_sc = [(p["a"], p["b"]) for p in d1_p2_scale if p1.spill_stratum(p["a"], p["b"]).startswith("S+_const")]
    d1_p3_splus = [(p["a"], p["b"]) for p in d1_p3 if p1.spill_stratum(p["a"], p["b"]).startswith("S+_const")]
    d1_sk_splus = [(p["a"], p["b"]) for p in d1_ctrl_skew if p1.spill_stratum(p["a"], p["b"]).startswith("S+_const")]

    # Sub-pattern breakdown: (0,1) only vs (1,1) only
    d1_p2_sp01 = [(a, b) for a, b in d1_p2_splus_sc if p1.spill_stratum(a, b) == "S+_const_01"]
    d1_p3_sp01 = [(a, b) for a, b in d1_p3_splus if p1.spill_stratum(a, b) == "S+_const_01"]
    d1_p2_sp11 = [(a, b) for a, b in d1_p2_splus_sc if p1.spill_stratum(a, b) == "S+_const_11"]
    d1_p3_sp11 = [(a, b) for a, b in d1_p3_splus if p1.spill_stratum(a, b) == "S+_const_11"]

    # Check how much spill intensity (Tw/W, Tc/W) itself actually changes inside D1 S+ P3 vs P2_scale!
    def _spill_delta_stats(pairs_ab: list[tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, Any]:
        d_tw = [abs(math.log1p(a["Tw_over_W"]) - math.log1p(b["Tw_over_W"])) for a, b in pairs_ab]
        d_tc = [abs(math.log1p(a["Tc_over_W"]) - math.log1p(b["Tc_over_W"])) for a, b in pairs_ab]
        return {
            "n": len(pairs_ab),
            "med_abs_dlog1p_Tw_over_W": float(np.median(d_tw)) if d_tw else None,
            "p90_abs_dlog1p_Tw_over_W": float(np.percentile(d_tw, 90)) if d_tw else None,
            "med_abs_dlog1p_Tc_over_W": float(np.median(d_tc)) if d_tc else None,
            "p90_abs_dlog1p_Tc_over_W": float(np.percentile(d_tc, 90)) if d_tc else None,
        }

    def _eval_pair_sets(
        p2_ab: list[tuple[dict[str, Any], dict[str, Any]]],
        p3_ab: list[tuple[dict[str, Any], dict[str, Any]]],
        use_oof: bool,
    ) -> dict[str, Any]:
        res: dict[str, Any] = {"n_P2": len(p2_ab), "n_P3": len(p3_ab), "methods": {}}
        if not p2_ab or not p3_ab:
            return res
        for name, base, w in matrix_specs:
            d2, d3 = [], []
            for a, b in p2_ab:
                if use_oof:
                    za, zb = oof_z[base][a["state_path_id"]], oof_z[base][b["state_path_id"]]
                else:
                    va, vb = get_vec_ext(a, base), get_vec_ext(b, base)
                    if va is None or vb is None:
                        continue
                    za, zb = full_sc[base].transform([va])[0], full_sc[base].transform([vb])[0]
                d2.append(p1.weighted_dist(za, zb, w))
            for a, b in p3_ab:
                if use_oof:
                    za, zb = oof_z[base][a["state_path_id"]], oof_z[base][b["state_path_id"]]
                else:
                    va, vb = get_vec_ext(a, base), get_vec_ext(b, base)
                    if va is None or vb is None:
                        continue
                    za, zb = full_sc[base].transform([va])[0], full_sc[base].transform([vb])[0]
                d3.append(p1.weighted_dist(za, zb, w))
            m2, m3 = float(np.median(d2)), float(np.median(d3))
            res["methods"][name] = {"auroc": exact_auroc(d2, d3), "med_P2": m2, "med_P3": m3, "Sep": safe_sep(m3, m2)}
        return res

    l2_p2_s0 = [(ra, rb) for _, ra, rb in l2_pairs["P2_scale"] if p1.spill_stratum(ra, rb) == "S0_spill_free"]
    l2_p3_s0 = [(ra, rb) for _, ra, rb in l2_pairs["P3_orig"] if p1.spill_stratum(ra, rb) == "S0_spill_free"]
    l2_sk_s0 = [(ra, rb) for _, ra, rb in l2_pairs["P3_skew"] if p1.spill_stratum(ra, rb) == "S0_spill_free"]
    l2_p3_splus = [(ra, rb) for _, ra, rb in l2_pairs["P3_orig"] if p1.spill_stratum(ra, rb).startswith("S+_const")]
    l2_sk_splus = [(ra, rb) for _, ra, rb in l2_pairs["P3_skew"] if p1.spill_stratum(ra, rb).startswith("S+_const")]

    audit_splus = {
        "spill_intensity_change_within_D1_S+": {
            "P2_scale_S+": _spill_delta_stats(d1_p2_splus_sc),
            "P3_nonspill_S+": _spill_delta_stats(d1_p3_splus),
            "P2_scale_S+_01": _spill_delta_stats(d1_p2_sp01),
            "P3_nonspill_S+_01": _spill_delta_stats(d1_p3_sp01),
            "P2_scale_S+_11": _spill_delta_stats(d1_p2_sp11),
            "P3_nonspill_S+_11": _spill_delta_stats(d1_p3_sp11),
        },
        "D1_S+_P2_scale_vs_P3_nonspill": _eval_pair_sets(d1_p2_splus_sc, d1_p3_splus, use_oof=True),
        "D1_S+_01_P2_scale_vs_P3_nonspill": _eval_pair_sets(d1_p2_sp01, d1_p3_sp01, use_oof=True),
        "D1_S+_11_P2_scale_vs_P3_nonspill": _eval_pair_sets(d1_p2_sp11, d1_p3_sp11, use_oof=True),
        "D1_S+_P2_scale_vs_skew": _eval_pair_sets(d1_p2_splus_sc, d1_sk_splus, use_oof=True),
        "L2_S0_P2_scale_vs_P3_nonspill": _eval_pair_sets(l2_p2_s0, l2_p3_s0, use_oof=False),
        "L2_S0_P2_scale_vs_skew": _eval_pair_sets(l2_p2_s0, l2_sk_s0, use_oof=False),
        "L2_S+_EXTERNAL_S0_P2_scale_ref_vs_P3_nonspill": {
            "warning": "Uses external spill-free (S0) L2d P2_scale pairs as scale reference; NOT within-S+ scaling.",
            **_eval_pair_sets(l2_p2_s0, l2_p3_splus, use_oof=False),
        },
        "L2_S+_EXTERNAL_S0_P2_scale_ref_vs_skew": {
            "warning": "Uses external spill-free (S0) L2d P2_scale pairs as scale reference; NOT within-S+ scaling.",
            **_eval_pair_sets(l2_p2_s0, l2_sk_splus, use_oof=False),
        },
    }

    # =========================================================================
    # AUDIT 3 (Correction #10): Empirical decomposition of old D1_dev P2 pairs!
    # =========================================================================
    # For EVERY D1_dev P2 pair (n=3,030), inspect:
    #   - exact scan_sig change (same vs changed)
    #   - exact join_sig change (same vs changed)
    #   - exact factor & campaign
    #   - squared distance in 8D vs 11D-BRg vs 11D-BW, and per-coordinate contribution of coords 8, 9, 10!
    p2_decomp_records: list[dict[str, Any]] = []
    for p in d1_p2:
        a, b = p["a"], p["b"]
        ida, idb = a["state_path_id"], b["state_path_id"]
        z8_a, z8_b = oof_z["P_core_8D"][ida], oof_z["P_core_8D"][idb]
        z11r_a, z11r_b = oof_z["P_cand_11D_BRg"][ida], oof_z["P_cand_11D_BRg"][idb]
        z11w_a, z11w_b = oof_z["P_cand_11D"][ida], oof_z["P_cand_11D"][idb]

        d8 = float(np.linalg.norm(z8_a - z8_b))
        d11r = float(np.linalg.norm(z11r_a - z11r_b))
        d11w = float(np.linalg.norm(z11w_a - z11w_b))

        diff_r = (z11r_a - z11r_b) ** 2
        diff_w = (z11w_a - z11w_b) ** 2

        scan_changed = (a["scan_sig"] != b["scan_sig"])
        join_changed = (a["join_sig"] != b["join_sig"])
        idx_flip = (a["has_index_or_bitmap_scan"] != b["has_index_or_bitmap_scan"])
        same_campaign = (a["campaign_id"] == b["campaign_id"])
        same_lq = (a["logical_question_id"] == b["logical_question_id"])
        brg_a = (a["B"] / a["R_g"]) if (a.get("B") is not None and a.get("R_g")) else None
        brg_b = (b["B"] / b["R_g"]) if (b.get("B") is not None and b.get("R_g")) else None

        p2_decomp_records.append({
            "family": p["family"],
            "factor": p["factor"],
            "a_id": ida, "b_id": idb,
            "a_lq": a["logical_question_id"], "b_lq": b["logical_question_id"],
            "a_scan": list(a["scan_sig"]), "b_scan": list(b["scan_sig"]),
            "a_join": list(a["join_sig"]), "b_join": list(b["join_sig"]),
            "scan_changed": scan_changed,
            "idx_flip": idx_flip,
            "join_changed": join_changed,
            "same_campaign": same_campaign,
            "same_lq": same_lq,
            "d8": d8, "d11_BRg": d11r, "d11_BW": d11w,
            "sq_8d": float(np.sum(diff_r[:8])),
            "sq_BRg": float(diff_r[8]),
            "sq_BW": float(diff_w[8]),
            "sq_Aw": float(diff_r[9]),
            "sq_Jagg": float(diff_r[10]),
            "Aw_a": a.get("A_w_over_W"), "Aw_b": b.get("A_w_over_W"),
            "BRg_a": brg_a, "BRg_b": brg_b,
            "BW_a": a.get("B_over_W"), "BW_b": b.get("B_over_W"),
            "J_a": a.get("J_agg_over_W"), "J_b": b.get("J_agg_over_W"),
            "core_bits": list(a["core_bits"]),
        })

    # Compute overall P3 medians for Sep comparison
    med_p3_8 = float(np.median([
        float(np.linalg.norm(oof_z["P_core_8D"][p["a"]["state_path_id"]] - oof_z["P_core_8D"][p["b"]["state_path_id"]]))
        for p in d1_p3
    ]))
    med_p3_11r = float(np.median([
        float(np.linalg.norm(oof_z["P_cand_11D_BRg"][p["a"]["state_path_id"]] - oof_z["P_cand_11D_BRg"][p["b"]["state_path_id"]]))
        for p in d1_p3
    ]))
    med_p3_11w = float(np.median([
        float(np.linalg.norm(oof_z["P_cand_11D"][p["a"]["state_path_id"]] - oof_z["P_cand_11D"][p["b"]["state_path_id"]]))
        for p in d1_p3
    ]))

    def _summ_p2_subset(sub: list[dict[str, Any]]) -> dict[str, Any]:
        if not sub:
            return {"n": 0}
        d8s = [x["d8"] for x in sub]
        d11rs = [x["d11_BRg"] for x in sub]
        d11ws = [x["d11_BW"] for x in sub]
        # Dominant added coord (among BRg, Aw, Jagg) when d11_BRg > d8 + 0.1
        dom = Counter()
        for x in sub:
            if x["d11_BRg"] - x["d8"] > 0.10:
                best = max((("B/Rg", x["sq_BRg"]), ("A_w/W", x["sq_Aw"]), ("J_agg/W", x["sq_Jagg"])), key=lambda t: t[1])
                dom[best[0]] += 1
        return {
            "n": len(sub),
            "frac_of_all_P2": len(sub) / len(p2_decomp_records),
            "med_d8": float(np.median(d8s)),
            "p75_d8": float(np.percentile(d8s, 75)),
            "med_d11_BRg": float(np.median(d11rs)),
            "p75_d11_BRg": float(np.percentile(d11rs, 75)),
            "med_d11_BW": float(np.median(d11ws)),
            "Sep_8D_vs_all_P3": safe_sep(med_p3_8, float(np.median(d8s))),
            "Sep_11D_BRg_vs_all_P3": safe_sep(med_p3_11r, float(np.median(d11rs))),
            "Sep_11D_BW_vs_all_P3": safe_sep(med_p3_11w, float(np.median(d11ws))),
            "med_sq_8d": float(np.median([x["sq_8d"] for x in sub])),
            "med_sq_BRg": float(np.median([x["sq_BRg"] for x in sub])),
            "med_sq_BW": float(np.median([x["sq_BW"] for x in sub])),
            "med_sq_Aw": float(np.median([x["sq_Aw"] for x in sub])),
            "med_sq_Jagg": float(np.median([x["sq_Jagg"] for x in sub])),
            "mean_sq_share_of_added_BRg": {
                "B/Rg": float(np.mean([x["sq_BRg"] for x in sub])),
                "A_w/W": float(np.mean([x["sq_Aw"] for x in sub])),
                "J_agg/W": float(np.mean([x["sq_Jagg"] for x in sub])),
            },
            "dominant_added_coord_when_delta_gt_0.1": dict(dom),
        }

    # Groupings for decomposition
    by_scan = {
        "all_P2": _summ_p2_subset(p2_decomp_records),
        "scan_strategy_same": _summ_p2_subset([x for x in p2_decomp_records if not x["scan_changed"]]),
        "scan_strategy_changed": _summ_p2_subset([x for x in p2_decomp_records if x["scan_changed"]]),
        "index_or_bitmap_vs_seq_flip": _summ_p2_subset([x for x in p2_decomp_records if x["idx_flip"]]),
        "join_strategy_changed": _summ_p2_subset([x for x in p2_decomp_records if x["join_changed"]]),
        "same_scan_and_same_join": _summ_p2_subset([x for x in p2_decomp_records if not x["scan_changed"] and not x["join_changed"]]),
        "same_scan_same_join_same_lq": _summ_p2_subset([x for x in p2_decomp_records if not x["scan_changed"] and not x["join_changed"] and x["same_lq"]]),
        "cross_lq_within_family": _summ_p2_subset([x for x in p2_decomp_records if not x["same_lq"]]),
        "controlled_data_scale_only": _summ_p2_subset([x for x in p2_decomp_records if x["factor"] == "data_scale"]),
    }

    by_factor = {
        fac: _summ_p2_subset([x for x in p2_decomp_records if x["factor"] == fac])
        for fac in sorted({x["factor"] for x in p2_decomp_records})
    }

    by_family = {
        fam: _summ_p2_subset([x for x in p2_decomp_records if x["family"] == fam])
        for fam in sorted({x["family"] for x in p2_decomp_records})
    }

    # Concrete examples: top scan-strategy-changed P2 pairs AND top B/Rg-changed AND top J_agg-changed P2 pairs!
    top_scan_examples = sorted(
        [x for x in p2_decomp_records if x["scan_changed"]],
        key=lambda x: -(x["sq_Aw"]),
    )[:12]
    top_brg_examples = sorted(
        [x for x in p2_decomp_records if not x["scan_changed"] and x["sq_BRg"] > 0.5],
        key=lambda x: -(x["sq_BRg"]),
    )[:10]
    top_j_examples = sorted(
        [x for x in p2_decomp_records if x["sq_Jagg"] > 0.5],
        key=lambda x: -(x["sq_Jagg"]),
    )[:10]

    audit_p2_decomp = {
        "med_P3_refs": {"8D": med_p3_8, "11D_BRg": med_p3_11r, "11D_BW": med_p3_11w},
        "by_structural_category": by_scan,
        "by_factor": by_factor,
        "by_family": by_family,
        "concrete_examples_scan_changed": top_scan_examples,
        "concrete_examples_BRg_changed_same_scan": top_brg_examples,
        "concrete_examples_Jagg_changed": top_j_examples,
    }

    # =========================================================================
    # AUDIT 4 (Correction #7): Existing fetch_size & late-GAC-filter (R_f/C) audit
    # =========================================================================
    # 1. Inspect ALL state-paths with R_f/C > 0 (late GAC filter) across offline and live
    off_rf_gt0 = [r for r in all_off_recs if (r.get("fdw_local_rej") or 0.0) > 1e-9]
    live_rf_gt0 = [r for r in live_recs if (r.get("fdw_local_rej") or 0.0) > 1e-9]
    off_rf_by_camp = Counter(r["campaign_id"] for r in off_rf_gt0)
    off_rf_vals = sorted([(r["campaign_id"], r["state_id"], r["region"], round(r["fdw_local_rej"], 4), r["R_f"], r["C"]) for r in off_rf_gt0])

    # 2. Inspect ALL controlled fetch_size pairs in pair_manifest.csv!
    by_csrb = {(r["campaign_id"], r["state_id"], r["region"], r["branch_ordinal"]): r for r in all_off_recs}
    fetch_pairs_info = []
    for pr in pair_rows:
        if pr["changed_factor"] not in ("fetch_size", "increase_fetch_size"):
            continue
        camp = pr["campaign_id"]
        for reg in ("eu", "us", "apac", "sa"):
            for bo in (0, 1):
                ra = by_csrb.get((camp, pr["before_state_id"], reg, bo))
                rb = by_csrb.get((camp, pr["after_state_id"], reg, bo))
                if not (ra and rb):
                    continue
                if ra["state_path_id"] not in oof_z["P_core_8D"] or rb["state_path_id"] not in oof_z["P_core_8D"]:
                    continue
                z8a, z8b = oof_z["P_core_8D"][ra["state_path_id"]], oof_z["P_core_8D"][rb["state_path_id"]]
                w_nog5 = np.array([1, 1, 1, 1, 1, 0, 0, 1], dtype=float)
                w_onlyg5 = np.array([0, 0, 0, 0, 0, 1, 1, 0], dtype=float)
                d_full = p1.weighted_dist(z8a, z8b)
                d_nog5 = p1.weighted_dist(z8a, z8b, w_nog5)
                d_g5 = p1.weighted_dist(z8a, z8b, w_onlyg5)
                fetch_pairs_info.append({
                    "campaign": camp, "factor": pr["changed_factor"],
                    "before": pr["before_state_id"], "after": pr["after_state_id"], "region": reg,
                    "S_fetch_a": ra.get("S_fetch"), "S_fetch_b": rb.get("S_fetch"),
                    "K_fetch_a": ra.get("K_fetch"), "K_fetch_b": rb.get("K_fetch"),
                    "C_a": ra.get("C"), "C_b": rb.get("C"),
                    "visit_cap_a": ra.get("fdw_visit_cap"), "visit_cap_b": rb.get("fdw_visit_cap"),
                    "rf_rej_a": ra.get("fdw_local_rej"), "rf_rej_b": rb.get("fdw_local_rej"),
                    "d_8D_full": d_full, "d_8D_minus_G5": d_nog5, "d_G5_only": d_g5,
                    "same_core_bits": ra["core_bits"] == rb["core_bits"],
                })

    # Compare fetch_size pairs against D1_dev P2_scale distances!
    d_p2_sc_8 = [p1.weighted_dist(oof_z["P_core_8D"][p["a"]["state_path_id"]], oof_z["P_core_8D"][p["b"]["state_path_id"]]) for p in d1_p2_scale]
    w_nog5 = np.array([1, 1, 1, 1, 1, 0, 0, 1], dtype=float)
    d_p2_sc_nog5 = [p1.weighted_dist(oof_z["P_core_8D"][p["a"]["state_path_id"]], oof_z["P_core_8D"][p["b"]["state_path_id"]], w_nog5) for p in d1_p2_scale]

    d_fetch_full = [x["d_8D_full"] for x in fetch_pairs_info]
    d_fetch_nog5 = [x["d_8D_minus_G5"] for x in fetch_pairs_info]
    d_fetch_g5 = [x["d_G5_only"] for x in fetch_pairs_info]
    # Check active fetch pairs where visit_cap actually changed materially (|Δvisit_cap| >= 0.05)
    fetch_active = [x for x in fetch_pairs_info if x["visit_cap_a"] is not None and x["visit_cap_b"] is not None and abs(x["visit_cap_a"] - x["visit_cap_b"]) >= 0.05]

    # Also check ALL pairs in D1_dev where R_f/C changed materially (|Δ(R_f/C)| >= 0.05)!
    rf_change_pairs = []
    for p in d1_pairs:
        ra, rb = p["a"], p["b"]
        rfa, rfb = ra.get("fdw_local_rej"), rb.get("fdw_local_rej")
        if rfa is not None and rfb is not None and abs(rfa - rfb) >= 0.05:
            rf_change_pairs.append({
                "cat": p["cat"], "factor": p["factor"], "family": p["family"],
                "a": ra["state_path_id"], "b": rb["state_path_id"],
                "rf_a": round(rfa, 4), "rf_b": round(rfb, 4),
            })

    audit_fdw = {
        "late_filter_Rf_over_C_gt_0_offline_count": len(off_rf_gt0),
        "late_filter_Rf_over_C_gt_0_by_campaign": dict(off_rf_by_camp),
        "late_filter_Rf_over_C_gt_0_examples": off_rf_vals[:20],
        "late_filter_Rf_over_C_gt_0_live_count": len(live_rf_gt0),
        "D1_dev_pairs_with_delta_Rf_over_C_ge_0.05_count": len(rf_change_pairs),
        "D1_dev_pairs_with_delta_Rf_over_C_ge_0.05_samples": rf_change_pairs[:15],
        "controlled_fetch_size_pairs_total": len(fetch_pairs_info),
        "controlled_fetch_size_pairs_active_visit_cap_change": len(fetch_active),
        "fetch_size_eval_vs_D1_P2_scale": {
            "n_P2_scale": len(d_p2_sc_8),
            "n_fetch_all": len(fetch_pairs_info),
            "n_fetch_active": len(fetch_active),
            "all_fetch_8D_full_auroc": exact_auroc(d_p2_sc_8, d_fetch_full),
            "all_fetch_8D_minus_G5_auroc": exact_auroc(d_p2_sc_nog5, d_fetch_nog5),
            "all_fetch_med_d_8D": float(np.median(d_fetch_full)) if d_fetch_full else None,
            "all_fetch_med_d_minus_G5": float(np.median(d_fetch_nog5)) if d_fetch_nog5 else None,
            "all_fetch_med_d_G5_only": float(np.median(d_fetch_g5)) if d_fetch_g5 else None,
            "active_fetch_8D_full_auroc": exact_auroc(d_p2_sc_8, [x["d_8D_full"] for x in fetch_active]) if fetch_active else None,
            "active_fetch_8D_minus_G5_auroc": exact_auroc(d_p2_sc_nog5, [x["d_8D_minus_G5"] for x in fetch_active]) if fetch_active else None,
            "active_fetch_med_d_8D": float(np.median([x["d_8D_full"] for x in fetch_active])) if fetch_active else None,
            "active_fetch_med_d_minus_G5": float(np.median([x["d_8D_minus_G5"] for x in fetch_active])) if fetch_active else None,
        },
        "fetch_size_pair_samples": fetch_pairs_info[:15],
    }

    report = {
        "audit_1_3x2_matrix": audit_3x2,
        "audit_2_Splus_no_spill": audit_splus,
        "audit_3_D1_P2_decomposition": audit_p2_decomp,
        "audit_4_FDW_archive_fetch_and_late_filter": audit_fdw,
    }
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")

    # Compact console printout
    print("=== AUDIT 1: 3x2 MATRIX (B1/B2/Rel x 8D/11D) ===")
    for name, r in audit_3x2["results"].items():
        d1 = r["d1_dev"]
        l2 = r["l2_prospective"]
        print(
            f"  {name:28s} | D1 fam={d1['family_auroc']['mean']:.4f} medP2={d1['med_P2']:.3f} Sep={d1['Sep']} "
            f"| L2 sc={l2['scale_only_P2_vs_P3']:.4f} medP2sc={l2['med_P2_scale']:.3f} Sep={l2['Sep_scale_only']}"
        )

    print("\n=== AUDIT 2: S+ WITH vs WITHOUT SPILL COORDS ===")
    for k in ("D1_S+_P2_scale_vs_P3_nonspill", "D1_S+_01_P2_scale_vs_P3_nonspill", "D1_S+_11_P2_scale_vs_P3_nonspill",
              "D1_S+_P2_scale_vs_skew", "L2_S0_P2_scale_vs_P3_nonspill",
              "L2_S+_EXTERNAL_S0_P2_scale_ref_vs_P3_nonspill", "L2_S+_EXTERNAL_S0_P2_scale_ref_vs_skew"):
        blk = audit_splus[k]
        print(f"  {k} (n={blk['n_P2']},{blk['n_P3']}):")
        for mn in ("B1_match_8D", "B2_match_8D", "B2_match_11D", "P_core_8D_eq_coord", "P_core_8D_no_spill",
                   "P_core_8D_no_spill_eq_group", "P_cand_11D_BRg_eq_coord", "P_cand_11D_BRg_no_spill"):
            if mn in blk["methods"]:
                m = blk["methods"][mn]
                print(f"    {mn:28s}: AUROC={m['auroc']:.4f} medP2={m['med_P2']:.3f} medP3={m['med_P3']:.3f} Sep={m['Sep']}")

    print("\n=== AUDIT 3: D1_dev P2 DECOMPOSITION (8D vs 11D-BRg vs 11D-BW) ===")
    for k, s in by_scan.items():
        if s["n"] == 0:
            continue
        print(
            f"  {k:32s} n={s['n']:4d} ({s['frac_of_all_P2']*100:5.1f}%) | "
            f"med d8={s['med_d8']:.3f} d11r={s['med_d11_BRg']:.3f} d11w={s['med_d11_BW']:.3f} | "
            f"meanSq(BRg={s['mean_sq_share_of_added_BRg']['B/Rg']:.3f}, Aw={s['mean_sq_share_of_added_BRg']['A_w/W']:.3f}, J={s['mean_sq_share_of_added_BRg']['J_agg/W']:.3f}) | "
            f"dom={s['dominant_added_coord_when_delta_gt_0.1']}"
        )
    print("  By factor (n >= 10):")
    for fac, s in by_factor.items():
        if s["n"] >= 10:
            print(
                f"    {fac:28s} n={s['n']:4d} | med d8={s['med_d8']:.3f} d11r={s['med_d11_BRg']:.3f} d11w={s['med_d11_BW']:.3f} | "
                f"dom={s['dominant_added_coord_when_delta_gt_0.1']}"
            )

    print("\n=== AUDIT 4: ARCHIVAL FDW (fetch_size & late GAC filter R_f/C) ===")
    print(f"  Offline state-paths with R_f/C > 0: {audit_fdw['late_filter_Rf_over_C_gt_0_offline_count']} | by_camp={audit_fdw['late_filter_Rf_over_C_gt_0_by_campaign']}")
    print(f"  Live state-paths with R_f/C > 0:    {audit_fdw['late_filter_Rf_over_C_gt_0_live_count']}")
    print(f"  D1_dev pairs with |d(R_f/C)|>=0.05: {audit_fdw['D1_dev_pairs_with_delta_Rf_over_C_ge_0.05_count']}")
    print(f"  Controlled fetch_size pairs: total={audit_fdw['controlled_fetch_size_pairs_total']}, active_visit_cap={audit_fdw['controlled_fetch_size_pairs_active_visit_cap_change']}")
    print(f"  fetch_size vs D1 P2_scale: {audit_fdw['fetch_size_eval_vs_D1_P2_scale']}")


if __name__ == "__main__":
    main()
