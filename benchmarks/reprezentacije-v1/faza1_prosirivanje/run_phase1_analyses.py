#!/usr/bin/env python3
"""Phase 1 — Steps 2–4: Exploratory offline analyses over archived traces (D1_dev, D2_retro, L1–L2).

Explicitly labeled as post-hoc exploratory checks over existing archives; leaves all
frozen v1.0/v1.1 artifacts, dokazi/, and teorija/ untouched. Trains NO 11D clustering models.

Implements:
  1. 5-group leave-one-group-out ablation of P_core 8D + fixed equal-group-weight control (Req #1)
     stratified by physical change mechanism (D1_dev + prospective L2 + controlled skew/interventions).
  2. Spill-free (S0: Tw=Tc=0 on both sides) AND constant-spill-background (S+: identical nonzero
     (wsp, rsp) on both sides) evaluation across B0–B2, 8D, 11D, and frozen 8D prototypes (Req #2).
  3. Candidate 11D representation comparison (8D vs 11D, equal-coord & equal-group) and empirical
     scale/WAN/topology invariance audit of B/W, A_w/W, J_agg/W vs J_max_single/W (Req #3, #4, #9).
"""

from __future__ import annotations

import argparse
import csv
import itertools
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[3]
CJEV_DIR = REPO_ROOT / "benchmarks" / "reprezentacije-v1" / "cjevovod"
LIVE_DIR = REPO_ROOT / "dokazi" / "06-reprezentacije-v1" / "rezultati_live"
OUT_DIR = Path(__file__).resolve().parent

sys.path.insert(0, str(CJEV_DIR))
from core_utils import (  # noqa: E402
    CORE_TARGETS,
    D1_DEV_CAMPAIGNS,
    FrozenScaler,
    aggregate_state_paths,
    block_bootstrap_ci,
    exact_auroc,
    extract_feature_vector,
    fcm_membership,
    hard_assign,
    load_inventory,
)
from run_h1_offline import build_state_path_pairs  # noqa: E402


# ---------------------------------------------------------------------------
# Feature definitions & physical groupings (NO weight optimization!)
# ---------------------------------------------------------------------------

# Order of P_core_8D in core_utils.py:
#   0: ln(1 + DRF)           -> G1_reduction
#   1: ln(1 + Tw/W)          -> G2_materialization
#   2: ln(1 + Tw_max/W)      -> G2_materialization
#   3: ln(1 + Tc/W)          -> G2_materialization
#   4: ISF_W                 -> G3_distribution
#   5: ln(1 + C/(Kf*Sf))     -> G5_fdw
#   6: Rf/C                  -> G5_fdw
#   7: ln(1 + D_rep/W)       -> G4_exchange
# Candidate 11D appends:
#   8: ln(1 + B/W)           -> G6_wan_volume
#   9: ln(1 + A_w/W)         -> G7_buffer_access
#  10: ln(1 + J_agg/W)       -> G8_join_flow

GROUPS_8D: dict[str, list[int]] = {
    "G1_reduction": [0],
    "G2_materialization": [1, 2, 3],
    "G3_distribution": [4],
    "G4_exchange": [7],
    "G5_fdw": [5, 6],
}

GROUPS_11D: dict[str, list[int]] = {
    **GROUPS_8D,
    "G6_wan_volume": [8],
    "G7_buffer_access": [9],
    "G8_join_flow": [10],
}

# Fixed nominal weights w_j = 1 / |F_{g(j)}| for squared distance sum_j w_j (x_j - y_j)^2
def _equal_group_weights(groups: dict[str, list[int]], dim: int) -> np.ndarray:
    w = np.zeros(dim, dtype=float)
    for idxs in groups.values():
        for j in idxs:
            w[j] = 1.0 / len(idxs)
    return w


W_8D_COORD = np.ones(8, dtype=float)
W_8D_GROUP = _equal_group_weights(GROUPS_8D, 8)
W_11D_COORD = np.ones(11, dtype=float)
W_11D_GROUP = _equal_group_weights(GROUPS_11D, 11)


def _lp(v: float | None) -> float | None:
    if v is None or not math.isfinite(v) or v < 0:
        return None
    return math.log1p(v)


def _fnum(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def weighted_dist(za: np.ndarray, zb: np.ndarray, weights: np.ndarray | None = None) -> float:
    diff = za - zb
    if weights is None:
        return float(np.linalg.norm(diff))
    return float(math.sqrt(float(np.sum(weights * (diff * diff)))))


def attach_11d_to_state_paths(
    records: list[dict[str, Any]],
    ext_csv: Path,
) -> None:
    """Attach median A_w_over_W, J_agg_over_W, J_max_single_over_W, etc. onto canonical state-paths."""
    with ext_csv.open(encoding="utf-8") as f:
        ext_rows = list(csv.DictReader(f))

    by_er: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for r in ext_rows:
        by_er[(r["execution_id"], r["region"])].append(r)

    grouped: dict[tuple[str, str, str, int], list[dict[str, str]]] = defaultdict(list)
    for (eid, reg), ps in by_er.items():
        for idx, r in enumerate(sorted(ps, key=lambda x: (x.get("fdw_branch_id", ""), x["path_id"]))):
            grouped[(r["campaign_id"], r["state_id"], reg, idx)].append(r)

    num_cols = (
        "A_w_blocks", "A_w_shared_hit_blocks", "A_w_shared_read_blocks", "A_w_over_W",
        "J_wrk_agg_rows", "J_wrk_max_single_rows", "J_coord_rows", "J_agg_rows",
        "J_agg_over_W", "J_max_single_over_W", "W_rows_removed_filter",
    )
    for rec in records:
        key = (rec["campaign_id"], rec["state_id"], rec["region"], rec["branch_ordinal"])
        ps = grouped.get(key, [])
        assert len(ps) == rec["n_reps"], f"Rep count mismatch for {rec['state_path_id']}: {len(ps)} vs {rec['n_reps']}"
        for col in num_cols:
            vals = [_fnum(p.get(col)) for p in ps]
            ok = [v for v in vals if v is not None]
            rec[col] = float(np.median(ok)) if (len(ok) == len(ps) and ok) else None
        rec["p_cand_11d_all_reps_obs"] = all(p.get("p_cand_11d_status") == "observed" for p in ps)


def get_vec(rec: dict[str, Any], rep: str) -> list[float] | None:
    if rep in ("B0_time_fdw", "B1_match_8D", "B2_match_8D", "P_core_8D", "P_core_9D"):
        return extract_feature_vector(rec, rep)
    if rep == "P_cand_11D":
        p8 = extract_feature_vector(rec, "P_core_8D")
        if p8 is None:
            return None
        ext = [_lp(rec.get("B_over_W")), _lp(rec.get("A_w_over_W")), _lp(rec.get("J_agg_over_W"))]
        if any(v is None for v in ext):
            return None
        return p8 + [float(v) for v in ext]  # type: ignore[arg-type]
    if rep == "P_cand_11D_Jmax":
        p8 = extract_feature_vector(rec, "P_core_8D")
        if p8 is None:
            return None
        ext = [_lp(rec.get("B_over_W")), _lp(rec.get("A_w_over_W")), _lp(rec.get("J_max_single_over_W"))]
        if any(v is None for v in ext):
            return None
        return p8 + [float(v) for v in ext]  # type: ignore[arg-type]
    if rep == "P_cand_11D_BRg":
        p8 = extract_feature_vector(rec, "P_core_8D")
        if p8 is None:
            return None
        b_val, rg_val = rec.get("B"), rec.get("R_g")
        brg = (b_val / rg_val) if (b_val is not None and rg_val is not None and rg_val > 0) else None
        ext = [_lp(brg), _lp(rec.get("A_w_over_W")), _lp(rec.get("J_agg_over_W"))]
        if any(v is None for v in ext):
            return None
        return p8 + [float(v) for v in ext]  # type: ignore[arg-type]
    raise ValueError(rep)


def load_live_state_paths() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Build canonical live state-paths from cached extraction + attach 11D extension."""
    cache = json.loads((OUT_DIR / "live_extracted_cache.json").read_text(encoding="utf-8"))
    plan = json.loads((LIVE_DIR / "campaign_plan.json").read_text(encoding="utf-8"))
    meta_by_state: dict[str, dict[str, Any]] = {}
    for blk in plan["blocks"]:
        for s in blk["states"]:
            meta_by_state[s["state_id"]] = {
                **s, "block_id": blk["block_id"], "reg_wm": blk["reg_wm"],
                "wrk_wm": blk["wrk_wm"], "wan_ms": blk["wan_ms"],
            }

    sys.path.insert(0, str(REPO_ROOT / "benchmarks" / "reprezentacije-v1" / "live"))
    from evaluate_live_prospective import aggregate_live_state_paths  # noqa: E402

    recs = aggregate_live_state_paths(cache["execs"], cache["paths"], meta_by_state)
    attach_11d_to_state_paths(recs, OUT_DIR / "extension_11d_raw_live.csv")
    return recs, meta_by_state


def fit_d1_oof_vectors(
    d1_recs: list[dict[str, Any]],
    rep: str,
    scaler_mode: str,
) -> tuple[dict[str, np.ndarray], FrozenScaler]:
    """Return (OOF z-vectors by state_path_id via 20-fold leave-one-family-out, full-D1 frozen scaler)."""
    fams = sorted({r["semantic_sql_family"] for r in d1_recs})
    z_oof: dict[str, np.ndarray] = {}
    for hold in fams:
        tr = [get_vec(r, rep) for r in d1_recs if r["semantic_sql_family"] != hold]
        tr_ok = [v for v in tr if v is not None]
        sc = FrozenScaler(scaler_mode).fit(np.asarray(tr_ok, dtype=float))
        for r in d1_recs:
            if r["semantic_sql_family"] == hold:
                v = get_vec(r, rep)
                if v is not None:
                    z_oof[r["state_path_id"]] = sc.transform(np.asarray([v], dtype=float))[0]
    all_ok = [v for v in (get_vec(r, rep) for r in d1_recs) if v is not None]
    full_sc = FrozenScaler(scaler_mode).fit(np.asarray(all_ok, dtype=float))
    return z_oof, full_sc


def classify_bit_change(cb_a: tuple[int, ...], cb_b: tuple[int, ...]) -> str:
    """Classify core_bits = (reg_agg, repart, w_spill, r_spill) difference between two states."""
    names = ("reg_agg", "repart", "w_spill", "r_spill")
    flips = [names[i] for i in range(4) if cb_a[i] != cb_b[i]]
    if not flips:
        return "no_core_bit_flip"
    if len(flips) == 1:
        return f"only_{flips[0]}"
    has_spill = ("w_spill" in flips) or ("r_spill" in flips)
    return "multi_with_spill_flip" if has_spill else "multi_non_spill_flip"


def spill_stratum(ra: dict[str, Any], rb: dict[str, Any]) -> str:
    """Classify pair into spill-free (S0), constant nonzero spill background (S+), or spill-flip."""
    sa = (ra["worker_spill_present"], ra["regional_spill_present"])
    sb = (rb["worker_spill_present"], rb["regional_spill_present"])
    if sa == (0, 0) and sb == (0, 0):
        return "S0_spill_free"
    if sa == sb and sa != (0, 0):
        return f"S+_const_{sa[0]}{sa[1]}"
    return "spill_pattern_changed"


def build_l2_all_pairs(l2_recs: list[dict[str, Any]]) -> dict[str, list[tuple[str, dict[str, Any], dict[str, Any]]]]:
    """Build exact L2 P2 pairs (scale_4x, wan_40ms) + P3 pairs (original 69 + L2c skew_vs_unif)."""
    by_sr = {(r["state_id"], r["region"]): r for r in l2_recs}
    p2_scale: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    p2_wan: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    p3_orig: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    p3_skew: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

    for reg in ("eu", "us", "apac"):
        for base_s, s4 in (
            ("L2a_LQ1_partial_64M_64M", "L2d_LQ1_partial_4x"),
            ("L2a_LQ1_detail_64M_64M", "L2d_LQ1_detail_4x"),
            ("L2b_LQ5_rep_partial_64M_64M", "L2d_LQ5_rep_partial_4x"),
        ):
            ra, rb = by_sr.get((base_s, reg)), by_sr.get((s4, reg))
            if ra and rb and ra["core_bits"] == rb["core_bits"]:
                p2_scale.append(("scale_4x", ra, rb))
        for base_s, sw in (
            ("L2a_LQ1_partial_64M_64M", "L2d_LQ1_partial_wan40"),
            ("L2a_LQ1_detail_64M_64M", "L2d_LQ1_detail_wan40"),
            ("L2b_LQ5_rep_partial_64M_64M", "L2d_LQ5_rep_partial_wan40"),
        ):
            ra, rb = by_sr.get((base_s, reg)), by_sr.get((sw, reg))
            if ra and rb and ra["core_bits"] == rb["core_bits"]:
                p2_wan.append(("wan_40ms", ra, rb))
        for q in ("LQ1", "LQ2"):
            for bt in ("64M_64M", "64M_64K", "64K_64M"):
                ra, rb = by_sr.get((f"L2a_{q}_partial_{bt}", reg)), by_sr.get((f"L2a_{q}_detail_{bt}", reg))
                if ra and rb and ra["core_bits"] != rb["core_bits"]:
                    p3_orig.append(("agg_locus", ra, rb))
        for q in ("LQ5", "LQ6"):
            for arm in ("partial", "detail"):
                for bt in ("64M_64M", "64M_64K"):
                    ra, rb = by_sr.get((f"L2b_{q}_col_{arm}_{bt}", reg)), by_sr.get((f"L2b_{q}_rep_{arm}_{bt}", reg))
                    if ra and rb and ra["core_bits"] != rb["core_bits"]:
                        p3_orig.append(("coloc_vs_rep", ra, rb))
        for q in ("LQ1_partial", "LQ1_detail", "LQ2_partial", "LQ2_detail", "LQ3_raw_sort"):
            r0 = by_sr.get((f"L2a_{q}_64M_64M", reg))
            rw = by_sr.get((f"L2a_{q}_64M_64K", reg))
            rc = by_sr.get((f"L2a_{q}_64K_64M", reg))
            if r0 and rw and r0["core_bits"] != rw["core_bits"]:
                p3_orig.append(("worker_spill", r0, rw))
            if r0 and rc and r0["core_bits"] != rc["core_bits"]:
                p3_orig.append(("regional_spill", r0, rc))
        # L2c controlled skew vs uniform (both 64M_64M spill-free and 64M_64K with worker spill!)
        for q in ("LQ1", "LQ2"):
            for bt in ("64M_64M", "64M_64K"):
                r_unif = by_sr.get((f"L2c_{q}_unif_{bt}", reg))
                r_skew = by_sr.get((f"L2c_{q}_skew_{bt}", reg))
                if r_unif and r_skew:
                    p3_skew.append(("skew_vs_unif", r_unif, r_skew))
    return {"P2_scale": p2_scale, "P2_wan": p2_wan, "P3_orig": p3_orig, "P3_skew": p3_skew}


def eval_ablation_and_weights(
    d1_recs: list[dict[str, Any]],
    d1_pairs: list[dict[str, Any]],
    l2_pairs: dict[str, list[tuple[str, dict[str, Any], dict[str, Any]]]],
    scaler_mode: str,
) -> dict[str, Any]:
    """Analysis 1: 5-group leave-one-group-out ablation + equal-group-weight control (Req #1)."""
    # Strict common-1180 filter matching frozen H1a audit
    strict_ids = {
        r["state_path_id"] for r in d1_recs
        if all(get_vec(r, rn) is not None for rn in ("B0_time_fdw", "B1_match_8D", "B2_match_8D", "P_core_8D", "P_cand_11D"))
    }
    d1_strict = [r for r in d1_recs if r["state_path_id"] in strict_ids]
    z_oof_8, sc_full_8 = fit_d1_oof_vectors(d1_strict, "P_core_8D", scaler_mode)

    # Variants: name -> (keep_indices, weights_over_kept)
    variants: list[tuple[str, list[int], np.ndarray]] = [
        ("full_8D_eq_coord", list(range(8)), W_8D_COORD),
        ("full_8D_eq_group", list(range(8)), W_8D_GROUP),
    ]
    for gname, drop_idxs in GROUPS_8D.items():
        keep = [i for i in range(8) if i not in drop_idxs]
        variants.append((f"minus_{gname}", keep, np.ones(len(keep), dtype=float)))

    # Controlled P2_scale pairs & controlled intervention pairs from pair_manifest on D1_dev
    d1_p2_all = [p for p in d1_pairs if p["cat"] == "P2" and p["a"]["state_path_id"] in z_oof_8 and p["b"]["state_path_id"] in z_oof_8]
    d1_p3_all = [p for p in d1_pairs if p["cat"] == "P3" and p["a"]["state_path_id"] in z_oof_8 and p["b"]["state_path_id"] in z_oof_8]
    d1_p2_scale = [p for p in d1_p2_all if p["factor"] == "data_scale"]
    d1_ctrl_skew_all = [
        p for p in d1_pairs
        if p["factor"] in ("worker_skew", "disperse_hot_shards")
        and p["a"]["state_path_id"] in z_oof_8 and p["b"]["state_path_id"] in z_oof_8
    ]
    d1_ctrl_skew = [
        p for p in d1_ctrl_skew_all
        if abs((p["a"].get("ISF_W") or 0.0) - (p["b"].get("ISF_W") or 0.0)) >= 0.10
    ]
    # Also group D1 P3 by bit-flip mechanism
    d1_p3_by_mech: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for p in d1_p3_all:
        m = classify_bit_change(p["a"]["core_bits"], p["b"]["core_bits"])
        d1_p3_by_mech[m].append(p)

    # Transform L2 vectors with frozen full D1_dev scaler
    def z_l2(r: dict[str, Any]) -> np.ndarray:
        v = get_vec(r, "P_core_8D")
        assert v is not None
        return sc_full_8.transform(np.asarray([v], dtype=float))[0]

    l2_p2_scale = l2_pairs["P2_scale"]
    l2_p2_all = l2_pairs["P2_scale"] + l2_pairs["P2_wan"]
    l2_p3_orig = l2_pairs["P3_orig"]
    l2_p3_by_mech: dict[str, list[tuple[str, dict[str, Any], dict[str, Any]]]] = defaultdict(list)
    for fac, ra, rb in l2_p3_orig + l2_pairs["P3_skew"]:
        l2_p3_by_mech[fac].append((fac, ra, rb))

    out: dict[str, Any] = {
        "scaler": scaler_mode,
        "d1_strict_n_state_paths": len(d1_strict),
        "d1_pair_counts": {
            "P2_all": len(d1_p2_all), "P2_scale": len(d1_p2_scale), "P3_all": len(d1_p3_all),
            "ctrl_skew": len(d1_ctrl_skew),
            "P3_by_mech": {k: len(v) for k, v in sorted(d1_p3_by_mech.items())},
        },
        "l2_pair_counts": {
            "P2_scale": len(l2_p2_scale), "P2_all": len(l2_p2_all), "P3_orig": len(l2_p3_orig),
            "P3_by_mech": {k: len(v) for k, v in sorted(l2_p3_by_mech.items())},
        },
        "variants": {},
    }

    for vname, idxs, w in variants:
        # --- D1_dev overall (nf=8 family-weighted + pooled) ---
        fam_p2: dict[str, list[float]] = defaultdict(list)
        fam_p3: dict[str, list[float]] = defaultdict(list)
        all_p2: list[float] = []
        all_p3: list[float] = []
        for p in d1_p2_all:
            d = weighted_dist(z_oof_8[p["a"]["state_path_id"]][idxs], z_oof_8[p["b"]["state_path_id"]][idxs], w)
            fam_p2[p["family"]].append(d)
            all_p2.append(d)
        for p in d1_p3_all:
            d = weighted_dist(z_oof_8[p["a"]["state_path_id"]][idxs], z_oof_8[p["b"]["state_path_id"]][idxs], w)
            fam_p3[p["family"]].append(d)
            all_p3.append(d)
        fam_aurocs = {}
        for fam in sorted(set(fam_p2) & set(fam_p3)):
            a = exact_auroc(fam_p2[fam], fam_p3[fam])
            if a is not None:
                fam_aurocs[fam] = a

        # D1 stratified by physical mechanism (each vs P2_all AND vs P2_scale)
        d_p2_sc = [weighted_dist(z_oof_8[p["a"]["state_path_id"]][idxs], z_oof_8[p["b"]["state_path_id"]][idxs], w) for p in d1_p2_scale]
        d1_by_mech = {}
        for m, plist in sorted(d1_p3_by_mech.items()):
            dm = [weighted_dist(z_oof_8[p["a"]["state_path_id"]][idxs], z_oof_8[p["b"]["state_path_id"]][idxs], w) for p in plist]
            d1_by_mech[m] = {
                "n": len(dm),
                "med_d": float(np.median(dm)),
                "auroc_vs_P2_all": exact_auroc(all_p2, dm),
                "auroc_vs_P2_scale": exact_auroc(d_p2_sc, dm),
                "sep_vs_P2_scale": (float(np.median(dm)) / float(np.median(d_p2_sc))) if (d_p2_sc and np.median(d_p2_sc) > 1e-12) else None,
            }
        # Controlled worker_skew / disperse_hot_shards vs P2_scale
        d_skew = [weighted_dist(z_oof_8[p["a"]["state_path_id"]][idxs], z_oof_8[p["b"]["state_path_id"]][idxs], w) for p in d1_ctrl_skew]
        d1_by_mech["ctrl_worker_skew_vs_P2_scale"] = {
            "n": len(d_skew),
            "med_d": float(np.median(d_skew)) if d_skew else None,
            "auroc_vs_P2_all": exact_auroc(all_p2, d_skew),
            "auroc_vs_P2_scale": exact_auroc(d_p2_sc, d_skew),
            "sep_vs_P2_scale": (float(np.median(d_skew)) / float(np.median(d_p2_sc))) if (d_skew and d_p2_sc and np.median(d_p2_sc) > 1e-12) else None,
        }

        # --- L2 prospective ---
        l2_d_p2_sc = [weighted_dist(z_l2(ra)[idxs], z_l2(rb)[idxs], w) for _, ra, rb in l2_p2_scale]
        l2_d_p2_all = [weighted_dist(z_l2(ra)[idxs], z_l2(rb)[idxs], w) for _, ra, rb in l2_p2_all]
        l2_d_p3_orig = [weighted_dist(z_l2(ra)[idxs], z_l2(rb)[idxs], w) for _, ra, rb in l2_p3_orig]
        l2_by_mech = {}
        for m, plist in sorted(l2_p3_by_mech.items()):
            dm = [weighted_dist(z_l2(ra)[idxs], z_l2(rb)[idxs], w) for _, ra, rb in plist]
            l2_by_mech[m] = {
                "n": len(dm),
                "med_d": float(np.median(dm)),
                "auroc_vs_P2_scale": exact_auroc(l2_d_p2_sc, dm),
                "sep_vs_P2_scale": (float(np.median(dm)) / float(np.median(l2_d_p2_sc))) if (l2_d_p2_sc and np.median(l2_d_p2_sc) > 1e-12) else None,
            }

        med_p2_d1 = float(np.median(all_p2))
        med_p3_d1 = float(np.median(all_p3))
        med_p2_sc_l2 = float(np.median(l2_d_p2_sc))
        med_p3_orig_l2 = float(np.median(l2_d_p3_orig))

        out["variants"][vname] = {
            "d1_dev": {
                "family_auroc": block_bootstrap_ci(fam_aurocs),
                "pooled_auroc": exact_auroc(all_p2, all_p3),
                "med_P2": med_p2_d1,
                "med_P2_scale": float(np.median(d_p2_sc)),
                "med_P3": med_p3_d1,
                "Sep_P3_over_P2": (med_p3_d1 / med_p2_d1) if med_p2_d1 > 1e-12 else None,
                "by_mechanism": d1_by_mech,
            },
            "l2_prospective": {
                "pooled_all_P2_vs_P3": exact_auroc(l2_d_p2_all, l2_d_p3_orig),
                "scale_only_P2_vs_P3": exact_auroc(l2_d_p2_sc, l2_d_p3_orig),
                "med_P2_scale": med_p2_sc_l2,
                "med_P3_orig": med_p3_orig_l2,
                "Sep_scale_only": (med_p3_orig_l2 / med_p2_sc_l2) if med_p2_sc_l2 > 1e-12 else None,
                "by_mechanism_vs_P2_scale": l2_by_mech,
            },
        }
    return out


def _proto_reconstruct_8d(
    z_vec: np.ndarray,
    freeze_doc: dict[str, Any],
    K: int,
    alg: str,
    mode: str,
) -> np.ndarray:
    """Reconstruct standardized 8D vector from frozen hard/soft prototype centroids (zero refit)."""
    k_doc = freeze_doc["models_by_rep"]["P_core_8D"]["by_K"][str(K)][alg.lower()]
    centers = np.asarray(k_doc["centers"], dtype=float)
    Z = np.asarray([z_vec], dtype=float)
    if mode == "hard":
        lbl = hard_assign(Z, centers)[0]
        return centers[lbl]
    m_val = float(freeze_doc["m_primary"])
    U = fcm_membership(Z, centers, m=m_val)
    return (U @ centers)[0]


def eval_spill_strata_and_11d(
    all_off_recs: list[dict[str, Any]],
    d1_recs: list[dict[str, Any]],
    d1_pairs: list[dict[str, Any]],
    l2_recs: list[dict[str, Any]],
    l2_pairs: dict[str, list[tuple[str, dict[str, Any], dict[str, Any]]]],
    pair_rows_raw: list[dict[str, str]],
) -> dict[str, Any]:
    """Analyses 2 & 3: Spill-free (S0) + Constant-spill-background (S+) strata, 8D vs 11D,
    frozen 8D prototype preservation, and empirical topological/scale invariance of new coordinates."""
    freeze_v11 = json.loads((CJEV_DIR / "model_freeze_v1_1_zscore.json").read_text(encoding="utf-8"))
    sc_v11_8 = FrozenScaler.from_dict(freeze_v11["models_by_rep"]["P_core_8D"]["scaler"])

    # Strict common intersection on D1_dev across B0, B1, B2, 8D, 11D
    strict_ids = {
        r["state_path_id"] for r in d1_recs
        if all(get_vec(r, rn) is not None for rn in ("B0_time_fdw", "B1_match_8D", "B2_match_8D", "P_core_8D", "P_cand_11D"))
    }
    d1_strict = [r for r in d1_recs if r["state_path_id"] in strict_ids]

    # Fit OOF + full-D1 zscore scalers for every compared representation (NO 11D clustering!)
    rep_specs: list[tuple[str, str, np.ndarray | None]] = [
        ("B0_time_fdw", "B0_time_fdw", None),
        ("B1_match_8D", "B1_match_8D", None),
        ("B2_match_8D", "B2_match_8D", None),
        ("8D_eq_coord", "P_core_8D", W_8D_COORD),
        ("8D_eq_group", "P_core_8D", W_8D_GROUP),
        ("8D_no_spill", "P_core_8D", np.array([1, 0, 0, 0, 1, 1, 1, 1], dtype=float)),
        ("11D_eq_coord", "P_cand_11D", W_11D_COORD),
        ("11D_eq_group", "P_cand_11D", W_11D_GROUP),
        ("11D_BRg_coord", "P_cand_11D_BRg", W_11D_COORD),
        ("11D_BRg_group", "P_cand_11D_BRg", W_11D_GROUP),
    ]

    d1_oof_cache: dict[str, dict[str, np.ndarray]] = {}
    d1_full_sc: dict[str, FrozenScaler] = {}
    for base_rep in ("B0_time_fdw", "B1_match_8D", "B2_match_8D", "P_core_8D", "P_cand_11D", "P_cand_11D_Jmax", "P_cand_11D_BRg"):
        zo, sc = fit_d1_oof_vectors(d1_strict, base_rep, "zscore")
        d1_oof_cache[base_rep] = zo
        d1_full_sc[base_rep] = sc

    # Also fit median_iqr for 8D vs 11D comparison completeness
    d1_oof_iqr: dict[str, dict[str, np.ndarray]] = {}
    d1_full_iqr: dict[str, FrozenScaler] = {}
    for base_rep in ("P_core_8D", "P_cand_11D"):
        zo, sc = fit_d1_oof_vectors(d1_strict, base_rep, "median_iqr")
        d1_oof_iqr[base_rep] = zo
        d1_full_iqr[base_rep] = sc

    # ------------------------------------------------------------------
    # A. Overall 8D vs 11D representation comparison (D1_dev + L2, zscore & median_iqr)
    # ------------------------------------------------------------------
    d1_p2 = [p for p in d1_pairs if p["cat"] == "P2" and p["a"]["state_path_id"] in strict_ids and p["b"]["state_path_id"] in strict_ids]
    d1_p3 = [p for p in d1_pairs if p["cat"] == "P3" and p["a"]["state_path_id"] in strict_ids and p["b"]["state_path_id"] in strict_ids]
    d1_p2_scale = [p for p in d1_p2 if p["factor"] == "data_scale"]

    def _eval_d1_rep(zmap: dict[str, np.ndarray], w: np.ndarray | None) -> dict[str, Any]:
        fp2: dict[str, list[float]] = defaultdict(list)
        fp3: dict[str, list[float]] = defaultdict(list)
        ap2, ap3, ap2s = [], [], []
        for p in d1_p2:
            d = weighted_dist(zmap[p["a"]["state_path_id"]], zmap[p["b"]["state_path_id"]], w)
            fp2[p["family"]].append(d)
            ap2.append(d)
            if p["factor"] == "data_scale":
                ap2s.append(d)
        for p in d1_p3:
            d = weighted_dist(zmap[p["a"]["state_path_id"]], zmap[p["b"]["state_path_id"]], w)
            fp3[p["family"]].append(d)
            ap3.append(d)
        fa = {f: exact_auroc(fp2[f], fp3[f]) for f in sorted(set(fp2) & set(fp3))}
        fa = {k: v for k, v in fa.items() if v is not None}
        mp2, mp3, mp2s = float(np.median(ap2)), float(np.median(ap3)), float(np.median(ap2s))
        return {
            "family_auroc": block_bootstrap_ci(fa),
            "pooled_auroc": exact_auroc(ap2, ap3),
            "med_P2": mp2, "med_P2_scale": mp2s, "med_P3": mp3,
            "Sep_P3_over_P2": (mp3 / mp2) if mp2 > 1e-12 else None,
        }

    def _eval_l2_rep(sc: FrozenScaler, base_rep: str, w: np.ndarray | None) -> dict[str, Any]:
        def _d(ra: dict[str, Any], rb: dict[str, Any]) -> float:
            va, vb = get_vec(ra, base_rep), get_vec(rb, base_rep)
            assert va is not None and vb is not None
            return weighted_dist(sc.transform([va])[0], sc.transform([vb])[0], w)

        d_p2_sc = [_d(ra, rb) for _, ra, rb in l2_pairs["P2_scale"]]
        d_p2_all = d_p2_sc + [_d(ra, rb) for _, ra, rb in l2_pairs["P2_wan"]]
        d_p3_orig = [_d(ra, rb) for _, ra, rb in l2_pairs["P3_orig"]]
        d_p3_skew = [_d(ra, rb) for _, ra, rb in l2_pairs["P3_skew"]]
        mp2s, mp3 = float(np.median(d_p2_sc)), float(np.median(d_p3_orig))
        return {
            "pooled_P2_all_vs_P3": exact_auroc(d_p2_all, d_p3_orig),
            "scale_only_P2_vs_P3": exact_auroc(d_p2_sc, d_p3_orig),
            "scale_only_P2_vs_P3_plus_skew": exact_auroc(d_p2_sc, d_p3_orig + d_p3_skew),
            "med_P2_scale": mp2s, "med_P3_orig": mp3,
            "Sep_scale_only": (mp3 / mp2s) if mp2s > 1e-12 else None,
            "skew_vs_P2_scale_auroc": exact_auroc(d_p2_sc, d_p3_skew),
            "med_skew": float(np.median(d_p3_skew)),
        }

    rep_comparison_overall = {
        "zscore": {
            name: {
                "d1_dev": _eval_d1_rep(d1_oof_cache[base], w),
                "l2_prospective": _eval_l2_rep(d1_full_sc[base], base, w),
            }
            for name, base, w in rep_specs
        },
        "median_iqr": {
            "8D_eq_coord": {
                "d1_dev": _eval_d1_rep(d1_oof_iqr["P_core_8D"], W_8D_COORD),
                "l2_prospective": _eval_l2_rep(d1_full_iqr["P_core_8D"], "P_core_8D", W_8D_COORD),
            },
            "8D_eq_group": {
                "d1_dev": _eval_d1_rep(d1_oof_iqr["P_core_8D"], W_8D_GROUP),
                "l2_prospective": _eval_l2_rep(d1_full_iqr["P_core_8D"], "P_core_8D", W_8D_GROUP),
            },
            "11D_eq_coord": {
                "d1_dev": _eval_d1_rep(d1_oof_iqr["P_cand_11D"], W_11D_COORD),
                "l2_prospective": _eval_l2_rep(d1_full_iqr["P_cand_11D"], "P_cand_11D", W_11D_COORD),
            },
            "11D_eq_group": {
                "d1_dev": _eval_d1_rep(d1_oof_iqr["P_cand_11D"], W_11D_GROUP),
                "l2_prospective": _eval_l2_rep(d1_full_iqr["P_cand_11D"], "P_cand_11D", W_11D_GROUP),
            },
        },
    }

    # ------------------------------------------------------------------
    # B. Spill-Free (S0) & Constant-Spill-Background (S+) Strata (Req #2!)
    # ------------------------------------------------------------------
    # On D1_dev: partition P2, P3, and controlled skew pairs into S0 and S+
    def _eval_stratum(
        p2_list: list[tuple[dict[str, Any], dict[str, Any]]],
        p3_list: list[tuple[dict[str, Any], dict[str, Any]]],
        use_oof: bool,
        include_frozen_protos: bool = True,
    ) -> dict[str, Any]:
        res: dict[str, Any] = {"n_P2": len(p2_list), "n_P3": len(p3_list), "methods": {}}
        if not p2_list or not p3_list:
            return res

        for name, base, w in rep_specs:
            d2, d3 = [], []
            for ra, rb in p2_list:
                if use_oof:
                    za, zb = d1_oof_cache[base][ra["state_path_id"]], d1_oof_cache[base][rb["state_path_id"]]
                else:
                    va, vb = get_vec(ra, base), get_vec(rb, base)
                    if va is None or vb is None:
                        continue
                    za, zb = d1_full_sc[base].transform([va])[0], d1_full_sc[base].transform([vb])[0]
                d2.append(weighted_dist(za, zb, w))
            for ra, rb in p3_list:
                if use_oof:
                    za, zb = d1_oof_cache[base][ra["state_path_id"]], d1_oof_cache[base][rb["state_path_id"]]
                else:
                    va, vb = get_vec(ra, base), get_vec(rb, base)
                    if va is None or vb is None:
                        continue
                    za, zb = d1_full_sc[base].transform([va])[0], d1_full_sc[base].transform([vb])[0]
                d3.append(weighted_dist(za, zb, w))
            if not d2 or not d3:
                continue
            m2, m3 = float(np.median(d2)), float(np.median(d3))
            res["methods"][name] = {
                "auroc": exact_auroc(d2, d3),
                "med_P2": m2, "med_P3": m3,
                "Sep": (m3 / m2) if m2 > 1e-12 else None,
            }

        if include_frozen_protos:
            for K in (6, 12):
                for alg, mode, label in (
                    ("KM", "hard", f"frozen_v11_KM_hard_K{K}"),
                    ("KM", "soft", f"frozen_v11_KM_soft_K{K}"),
                    ("FCM", "soft", f"frozen_v11_FCM_soft_K{K}"),
                ):
                    d2, d3 = [], []
                    for ra, rb in p2_list:
                        va, vb = get_vec(ra, "P_core_8D"), get_vec(rb, "P_core_8D")
                        if va is None or vb is None:
                            continue
                        za = _proto_reconstruct_8d(sc_v11_8.transform([va])[0], freeze_v11, K, alg, mode)
                        zb = _proto_reconstruct_8d(sc_v11_8.transform([vb])[0], freeze_v11, K, alg, mode)
                        d2.append(weighted_dist(za, zb))
                    for ra, rb in p3_list:
                        va, vb = get_vec(ra, "P_core_8D"), get_vec(rb, "P_core_8D")
                        if va is None or vb is None:
                            continue
                        za = _proto_reconstruct_8d(sc_v11_8.transform([va])[0], freeze_v11, K, alg, mode)
                        zb = _proto_reconstruct_8d(sc_v11_8.transform([vb])[0], freeze_v11, K, alg, mode)
                        d3.append(weighted_dist(za, zb))
                    if not d2 or not d3:
                        continue
                    m2, m3 = float(np.median(d2)), float(np.median(d3))
                    res["methods"][label] = {
                        "auroc": exact_auroc(d2, d3),
                        "med_P2": m2, "med_P3": m3,
                        "Sep": (m3 / m2) if m2 > 1e-12 else None,
                    }
        return res

    # Build D1_dev S0 and S+ pairs (active skew pairs where |ΔISF_W| >= 0.10, excluding unaffected sibling regions!)
    d1_ctrl_skew_all = [
        p for p in d1_pairs
        if p["factor"] in ("worker_skew", "disperse_hot_shards")
        and p["a"]["state_path_id"] in strict_ids and p["b"]["state_path_id"] in strict_ids
    ]
    d1_ctrl_skew = [
        p for p in d1_ctrl_skew_all
        if abs((p["a"].get("ISF_W") or 0.0) - (p["b"].get("ISF_W") or 0.0)) >= 0.10
    ]
    d1_p2_s0 = [(p["a"], p["b"]) for p in d1_p2 if spill_stratum(p["a"], p["b"]) == "S0_spill_free"]
    d1_p3_s0 = [(p["a"], p["b"]) for p in d1_p3 if spill_stratum(p["a"], p["b"]) == "S0_spill_free"]
    d1_skew_s0 = [(p["a"], p["b"]) for p in d1_ctrl_skew if spill_stratum(p["a"], p["b"]) == "S0_spill_free"]

    d1_p2_splus = [(p["a"], p["b"]) for p in d1_p2 if spill_stratum(p["a"], p["b"]).startswith("S+_const")]
    d1_p3_splus = [(p["a"], p["b"]) for p in d1_p3 if spill_stratum(p["a"], p["b"]).startswith("S+_const")]
    d1_skew_splus = [(p["a"], p["b"]) for p in d1_ctrl_skew if spill_stratum(p["a"], p["b"]).startswith("S+_const")]
    d1_p2_splus_scale = [(p["a"], p["b"]) for p in d1_p2_scale if spill_stratum(p["a"], p["b"]).startswith("S+_const")]

    # Breakdown of exact constant spill patterns in D1 S+
    d1_splus_breakdown_p2 = Counter(spill_stratum(a, b) for a, b in d1_p2_splus)
    d1_splus_breakdown_p3 = Counter(
        (spill_stratum(a, b), classify_bit_change(a["core_bits"], b["core_bits"]))
        for a, b in d1_p3_splus
    )

    # Build L2 S0 and S+ pairs!
    # Note: In L2, P2_scale (all 9 pairs) are S0_spill_free! What about constant-spill pairs in L2?
    # L2a has (0,1) agg_locus (64K_64M partial vs detail) and (1,0) agg_locus (64M_64K partial vs detail),
    # L2b has (1,0) coloc_vs_rep (64M_64K), L2c has (1,0) skew_vs_unif (64M_64K)!
    l2_p2_sc_s0 = [(ra, rb) for _, ra, rb in l2_pairs["P2_scale"] if spill_stratum(ra, rb) == "S0_spill_free"]
    l2_p3_s0_orig = [(ra, rb) for _, ra, rb in l2_pairs["P3_orig"] if spill_stratum(ra, rb) == "S0_spill_free"]
    l2_p3_s0_skew = [(ra, rb) for _, ra, rb in l2_pairs["P3_skew"] if spill_stratum(ra, rb) == "S0_spill_free"]
    l2_p3_splus_orig = [(ra, rb) for _, ra, rb in l2_pairs["P3_orig"] if spill_stratum(ra, rb).startswith("S+_const")]
    l2_p3_splus_skew = [(ra, rb) for _, ra, rb in l2_pairs["P3_skew"] if spill_stratum(ra, rb).startswith("S+_const")]

    # Check exact counts of spill patterns in L2 S+
    l2_splus_desc = Counter(
        (fac, spill_stratum(ra, rb))
        for fac, ra, rb in (l2_pairs["P3_orig"] + l2_pairs["P3_skew"])
        if spill_stratum(ra, rb).startswith("S+_const")
    )

    # Note: on L2, all 9 P2_scale pairs are spill-free (64M_64M vs 4x), so for L2 S+ we also compare
    # L2 S+ P3 distances against L2 P2_scale (explicitly labeled cross-stratum reference!) AND inspect raw medians!
    spill_strata_results = {
        "D1_dev_S0_spill_free": {
            "P2_vs_P3_core_bits": _eval_stratum(d1_p2_s0, d1_p3_s0, use_oof=True, include_frozen_protos=False),
            "P2_vs_ctrl_skew_S0": _eval_stratum(d1_p2_s0, d1_skew_s0, use_oof=True, include_frozen_protos=False),
            "P2_vs_P3_plus_skew_S0": _eval_stratum(d1_p2_s0, d1_p3_s0 + d1_skew_s0, use_oof=True, include_frozen_protos=False),
            "note": "Frozen v1.1 prototypes omitted on D1_dev because v1.1 was fit on D1_dev (avoiding in-sample bias); evaluated strictly out-of-sample on L2 below.",
        },
        "D1_dev_S+_constant_spill_background": {
            "P2_pattern_counts": dict(d1_splus_breakdown_p2),
            "P3_pattern_and_mech_counts": {f"{k[0]}|{k[1]}": v for k, v in d1_splus_breakdown_p3.items()},
            "P2_all_vs_P3_nonspill": _eval_stratum(d1_p2_splus, d1_p3_splus, use_oof=True, include_frozen_protos=False),
            "P2_scale_only_vs_P3_nonspill": _eval_stratum(d1_p2_splus_scale, d1_p3_splus, use_oof=True, include_frozen_protos=False),
            "P2_scale_only_vs_ctrl_skew_S+": _eval_stratum(d1_p2_splus_scale, d1_skew_splus, use_oof=True, include_frozen_protos=False),
        },
        "L2_prospective_S0_spill_free": {
            "P2_scale_vs_P3_nonspill_S0": _eval_stratum(l2_p2_sc_s0, l2_p3_s0_orig, use_oof=False, include_frozen_protos=True),
            "P2_scale_vs_L2c_skew_S0": _eval_stratum(l2_p2_sc_s0, l2_p3_s0_skew, use_oof=False, include_frozen_protos=True),
            "P2_scale_vs_P3_plus_skew_S0": _eval_stratum(l2_p2_sc_s0, l2_p3_s0_orig + l2_p3_s0_skew, use_oof=False, include_frozen_protos=True),
        },
        "L2_prospective_S+_constant_spill_background": {
            "P3_pattern_counts": {f"{k[0]}|{k[1]}": v for k, v in l2_splus_desc.items()},
            "note": "All 9 L2d 4x-scale pairs are spill-free (64M), so L2 S+ non-spill P3 distances are evaluated against L2 P2_scale as an invariant scale reference.",
            "P2_scale_ref_vs_P3_nonspill_S+": _eval_stratum(l2_p2_sc_s0, l2_p3_splus_orig, use_oof=False, include_frozen_protos=True),
            "P2_scale_ref_vs_L2c_skew_S+": _eval_stratum(l2_p2_sc_s0, l2_p3_splus_skew, use_oof=False, include_frozen_protos=True),
        },
    }

    # ------------------------------------------------------------------
    # C. Empirical Invariance Audit of B/W, A_w/W, J_agg/W, J_max_single/W (Req #4!)
    # ------------------------------------------------------------------
    # Build D2_retro_topo controlled pairs (2->6 workers and 3->4 regions, same core_bits)
    topo_recs = [r for r in all_off_recs if r["campaign_id"] == "topology"]
    topo_by_sr = {(r["state_id"], r["region"], r["branch_ordinal"]): r for r in topo_recs}
    topo_w26: list[tuple[dict[str, Any], dict[str, Any]]] = []
    topo_r34: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for pr in pair_rows_raw:
        if pr["campaign_id"] != "topology":
            continue
        fac = pr["changed_factor"]
        if fac not in ("topology_workers_2_to_6", "topology_regions_3_to_4"):
            continue
        for reg in ("eu", "us", "apac"):
            for bo in (0, 1):
                ra = topo_by_sr.get((pr["before_state_id"], reg, bo))
                rb = topo_by_sr.get((pr["after_state_id"], reg, bo))
                if ra and rb and ra["core_bits"] == rb["core_bits"]:
                    if fac == "topology_workers_2_to_6":
                        topo_w26.append((ra, rb))
                    else:
                        topo_r34.append((ra, rb))

    def _audit_coord_invariance(
        pairs_ab: list[tuple[dict[str, Any], dict[str, Any]]],
        label: str,
    ) -> dict[str, Any]:
        cols = [
            ("B_over_W", "B/W"),
            ("_B_over_Rg", "B/R_g (diag)"),
            ("A_w_over_W", "A_w/W"),
            ("J_agg_over_W", "J_agg/W"),
            ("J_max_single_over_W", "J_max_single/W"),
            ("DRF", "DRF (ref)"),
            ("ISF_W", "ISF_W (ref)"),
        ]
        res = {"label": label, "n_pairs": len(pairs_ab), "coords": {}}
        for col, cname in cols:
            abs_log_diffs = []
            rel_ratios = []
            nonzero_pairs = 0
            for ra, rb in pairs_ab:
                if col == "_B_over_Rg":
                    va = (ra["B"] / ra["R_g"]) if (ra.get("B") is not None and ra.get("R_g") and ra["R_g"] > 0) else None
                    vb = (rb["B"] / rb["R_g"]) if (rb.get("B") is not None and rb.get("R_g") and rb["R_g"] > 0) else None
                else:
                    va, vb = ra.get(col), rb.get(col)
                if va is None or vb is None:
                    continue
                if col == "ISF_W":
                    abs_log_diffs.append(abs(vb - va))
                else:
                    abs_log_diffs.append(abs(math.log1p(vb) - math.log1p(va)))
                if va > 0 and vb > 0:
                    nonzero_pairs += 1
                    rel_ratios.append(vb / va)
            res["coords"][cname] = {
                "n_valid": len(abs_log_diffs),
                "n_both_gt_zero": nonzero_pairs,
                "med_abs_log1p_diff": float(np.median(abs_log_diffs)) if abs_log_diffs else None,
                "p90_abs_log1p_diff": float(np.percentile(abs_log_diffs, 90)) if abs_log_diffs else None,
                "max_abs_log1p_diff": float(np.max(abs_log_diffs)) if abs_log_diffs else None,
                "ratio_b_over_a_med": float(np.median(rel_ratios)) if rel_ratios else None,
                "ratio_b_over_a_min": float(np.min(rel_ratios)) if rel_ratios else None,
                "ratio_b_over_a_max": float(np.max(rel_ratios)) if rel_ratios else None,
            }
        return res

    invariance_audit = {
        "D1_dev_data_scale_same_regime": _audit_coord_invariance([(p["a"], p["b"]) for p in d1_p2_scale], "D1_dev data_scale"),
        "D2_retro_topo_workers_2_to_6": _audit_coord_invariance(topo_w26, "D2_retro_topo 2->6 workers"),
        "D2_retro_topo_regions_3_to_4": _audit_coord_invariance(topo_r34, "D2_retro_topo 3->4 regions"),
        "L2d_scale_4x": _audit_coord_invariance([(ra, rb) for _, ra, rb in l2_pairs["P2_scale"]], "L2d 4x scale"),
        "L2d_wan_40ms": _audit_coord_invariance([(ra, rb) for _, ra, rb in l2_pairs["P2_wan"]], "L2d WAN 40ms"),
    }

    return {
        "rep_comparison_overall": rep_comparison_overall,
        "spill_strata_results": spill_strata_results,
        "invariance_audit": invariance_audit,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT_DIR / "phase1_results.json")
    output = parser.parse_args().out
    exec_rows, path_rows, pair_rows = load_inventory()
    all_off_recs = aggregate_state_paths(exec_rows, path_rows)
    attach_11d_to_state_paths(all_off_recs, OUT_DIR / "extension_11d_raw_offline.csv")

    d1_recs = [r for r in all_off_recs if r["campaign_id"] in D1_DEV_CAMPAIGNS]
    d1_pairs = build_state_path_pairs(d1_recs, pair_rows, set(D1_DEV_CAMPAIGNS))

    live_recs, _ = load_live_state_paths()
    l2_recs = [r for r in live_recs if r["panel"] == "L2"]
    l2_pairs = build_l2_all_pairs(l2_recs)

    print("Running Analysis 1: 5-group ablation + equal-group-weight control (zscore & median_iqr)...", flush=True)
    ablation_z = eval_ablation_and_weights(d1_recs, d1_pairs, l2_pairs, "zscore")
    ablation_iqr = eval_ablation_and_weights(d1_recs, d1_pairs, l2_pairs, "median_iqr")

    print("Running Analyses 2 & 3: Spill-free (S0), Constant-spill (S+), 8D vs 11D, and Invariance audit...", flush=True)
    strata_and_11d = eval_spill_strata_and_11d(all_off_recs, d1_recs, d1_pairs, l2_recs, l2_pairs, pair_rows)

    results = {
        "metadata": {
            "status": "POST-HOC EXPLORATORY PHASE 1 ANALYSIS OVER ARCHIVED DATA (NO FROZEN MODELS MODIFIED, NO 11D PROTOTYPES TRAINED)",
            "d1_dev_campaigns": list(D1_DEV_CAMPAIGNS),
            "l2_state_paths": len(l2_recs),
        },
        "analysis_1_group_ablation_and_weights": {
            "zscore": ablation_z,
            "median_iqr": ablation_iqr,
        },
        **strata_and_11d,
    }
    output.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"Saved {output}", flush=True)

    # Print concise highlights to stdout for immediate review
    print("\n=== ANALYSIS 1 HIGHLIGHTS (zscore) ===")
    for vname, vd in ablation_z["variants"].items():
        d1 = vd["d1_dev"]
        l2 = vd["l2_prospective"]
        print(
            f"  {vname:26s} | D1 fam={d1['family_auroc']['mean']:.4f} Sep={d1['Sep_P3_over_P2']:.2f}x "
            f"| L2 sc={l2['scale_only_P2_vs_P3']:.4f} Sep={l2['Sep_scale_only']:.2f}x "
            f"| L2_agg={l2['by_mechanism_vs_P2_scale']['agg_locus']['auroc_vs_P2_scale']:.3f} "
            f"rep={l2['by_mechanism_vs_P2_scale']['coloc_vs_rep']['auroc_vs_P2_scale']:.3f} "
            f"wsp={l2['by_mechanism_vs_P2_scale']['worker_spill']['auroc_vs_P2_scale']:.3f} "
            f"rsp={l2['by_mechanism_vs_P2_scale']['regional_spill']['auroc_vs_P2_scale']:.3f} "
            f"skew={l2['by_mechanism_vs_P2_scale']['skew_vs_unif']['auroc_vs_P2_scale']:.3f}"
        )

    print("\n=== ANALYSIS 2 HIGHLIGHTS (S0 Spill-free & S+ Constant Spill, zscore) ===")
    ss = strata_and_11d["spill_strata_results"]
    for blk, sub in [
        ("D1 S0 (P2 vs P3)", ss["D1_dev_S0_spill_free"]["P2_vs_P3_core_bits"]),
        ("D1 S0 (P2 vs skew)", ss["D1_dev_S0_spill_free"]["P2_vs_ctrl_skew_S0"]),
        ("D1 S+ (P2_sc vs P3 nonspill)", ss["D1_dev_S+_constant_spill_background"]["P2_scale_only_vs_P3_nonspill"]),
        ("D1 S+ (P2_sc vs skew)", ss["D1_dev_S+_constant_spill_background"]["P2_scale_only_vs_ctrl_skew_S+"]),
        ("L2 S0 (P2_sc vs P3 nonspill)", ss["L2_prospective_S0_spill_free"]["P2_scale_vs_P3_nonspill_S0"]),
        ("L2 S0 (P2_sc vs L2c skew)", ss["L2_prospective_S0_spill_free"]["P2_scale_vs_L2c_skew_S0"]),
        ("L2 S+ (ref P2_sc vs P3 nonspill)", ss["L2_prospective_S+_constant_spill_background"]["P2_scale_ref_vs_P3_nonspill_S+"]),
        ("L2 S+ (ref P2_sc vs L2c skew)", ss["L2_prospective_S+_constant_spill_background"]["P2_scale_ref_vs_L2c_skew_S+"]),
    ]:
        print(f"  {blk:34s} (P2={sub['n_P2']:3d}, P3={sub['n_P3']:3d}):", end="")
        for mn in ("B2_match_8D", "8D_eq_coord", "8D_eq_group", "11D_eq_coord", "frozen_v11_KM_hard_K6", "frozen_v11_KM_soft_K6"):
            if mn in sub["methods"]:
                m = sub["methods"][mn]
                print(f" {mn.replace('frozen_v11_','').replace('_match_8D','')}=({m['auroc']:.3f},{(m['Sep'] or 0):.1f}x)", end="")
        print()

    print("\n=== ANALYSIS 3: INVARIANCE AUDIT (med |d log1p| & ratio b/a) ===")
    for k, blk in strata_and_11d["invariance_audit"].items():
        print(f"  [{k}] (n={blk['n_pairs']}):")
        for cn in ("B/W", "A_w/W", "J_agg/W", "J_max_single/W"):
            c = blk["coords"][cn]
            rmed = f"{c['ratio_b_over_a_med']:.3f}" if c["ratio_b_over_a_med"] is not None else "n/a"
            rmin = f"{c['ratio_b_over_a_min']:.3f}" if c["ratio_b_over_a_min"] is not None else "n/a"
            rmax = f"{c['ratio_b_over_a_max']:.3f}" if c["ratio_b_over_a_max"] is not None else "n/a"
            dl = f"{c['med_abs_log1p_diff']:.4f}" if c["med_abs_log1p_diff"] is not None else "n/a"
            print(f"    {cn:16s}: valid={c['n_valid']:3d}, >0={c['n_both_gt_zero']:3d}, med|Δln|={dl}, b/a med={rmed} [{rmin}, {rmax}]")


if __name__ == "__main__":
    main()
