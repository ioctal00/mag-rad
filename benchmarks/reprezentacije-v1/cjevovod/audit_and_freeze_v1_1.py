#!/usr/bin/env python3
"""Reviewer-requested consistency audits + separate v1.1-zscore model freeze.

Strictly preserves v1.0-frozen (PROTOCOL_SHA256SUMS, model_freeze.json, MODEL_FREEZE.sha256)
untouched, and executes:
  1. H1 strict common-sample (1,180) & common-pair intersection audit + nf=8 breakdown
  2. H2 P_core_7D vs P_core_8D per-target Brier audit (why 7D achieved Delta_H2 = -0.0332)
  3. Freeze separate versioned v1.1-zscore model strictly from D1_dev
     (model_freeze_v1_1_zscore.json + MODEL_FREEZE_V1_1.sha256 + PROTOCOL_V1_1_SHA256SUMS)
  4. Machine-generated H3 verdict audit for BOTH v1.0-frozen and v1.1-zscore at fixed
     K=6 and K=12 on ALL D2_retro_* sets (with exact family-weighted fam_trPrev,
     Rule A, Rule B, ALL vs KNOWN_COMBOS, and BOTH E_min^hard & E_min^conv),
     plus dual-bound H3b LOCO tables at fixed K=6 and K=12 for both scalers!
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

from core_utils import (
    CORE_TARGETS,
    D1_DEV_CAMPAIGNS,
    FrozenScaler,
    ROOT,
    aggregate_state_paths,
    block_bootstrap_ci,
    convex_hull_brier_lower_bound,
    extract_feature_vector,
    fcm_membership,
    fit_fcm,
    fit_kmeans,
    fit_prototype_profiles,
    hard_assign,
    load_inventory,
)
from freeze_and_run_h3_retro import evaluate_topology_invariance
from run_h1_offline import (
    build_p1_repetition_pairs,
    build_state_path_pairs,
    evaluate_representation_e1,
    paired_family_delta,
)

OUT_DIR = ROOT / "cjevovod" / "rezultati_offline"
PROTO_DIR = ROOT / "protokol"
V1_0_FREEZE = ROOT / "cjevovod" / "model_freeze.json"
V1_0_SHA = ROOT / "cjevovod" / "MODEL_FREEZE.sha256"
V1_1_FREEZE = ROOT / "cjevovod" / "model_freeze_v1_1_zscore.json"
V1_1_SHA = ROOT / "cjevovod" / "MODEL_FREEZE_V1_1.sha256"
K_GRID = (2, 4, 6, 8, 12, 16)
FIXED_KS = (6, 12)
METHODS = ("KM-hard", "KM-soft", "FCM-hard", "FCM-soft")


def hard_catalog_brier_lower_bound(y: np.ndarray, Q: np.ndarray) -> tuple[float, int]:
    """Exact hard-catalog lower bound E_min^hard(y; Q) = min_k (1/d) ||q_k - y||_2^2."""
    errs = np.mean((Q - y[None, :]) ** 2, axis=1)
    idx = int(np.argmin(errs))
    return float(errs[idx]), idx


def verify_v1_0_untouched() -> str:
    """Assert v1.0-frozen protocol and model_freeze.json checksums match exactly."""
    for line in (PROTO_DIR / "PROTOCOL_SHA256SUMS").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        exp, fname = line.split()
        got = hashlib.sha256((PROTO_DIR / fname).read_bytes()).hexdigest()
        assert got == exp, f"v1.0 protocol checksum mismatch on {fname}!"
    exp_m = V1_0_SHA.read_text(encoding="utf-8").split()[0]
    got_m = hashlib.sha256(V1_0_FREEZE.read_bytes()).hexdigest()
    assert got_m == exp_m, "v1.0 model_freeze.json checksum mismatch!"
    return got_m


def audit_h1_common_intersection(
    exec_rows: list[dict[str, str]],
    path_rows: list[dict[str, str]],
    pair_rows: list[dict[str, str]],
    all_records: list[dict[str, Any]],
) -> dict[str, Any]:
    """Verify exact pair-set equality and re-run H1a-1 strictly on the 1,180 common state-paths."""
    d1_all = [r for r in all_records if r["campaign_id"] in D1_DEV_CAMPAIGNS]
    d1_pairs_all = build_state_path_pairs(d1_all, pair_rows, set(D1_DEV_CAMPAIGNS))
    d1_p1_all = build_p1_repetition_pairs(exec_rows, path_rows, set(D1_DEV_CAMPAIGNS))

    # Identify exact 4 dropped state-paths where P_core_8D is unavailable
    common_ids = {r["state_path_id"] for r in d1_all if extract_feature_vector(r, "P_core_8D") is not None}
    dropped = [
        {
            "state_path_id": r["state_path_id"],
            "semantic_sql_family": r["semantic_sql_family"],
            "p_core_8d_status": r["p_core_8d_status"],
            "W": r["W"],
            "R_g": r["R_g"],
            "C": r["C"],
        }
        for r in d1_all
        if r["state_path_id"] not in common_ids
    ]
    d1_common = [r for r in d1_all if r["state_path_id"] in common_ids]
    d1_pairs_common = [
        p for p in d1_pairs_all
        if p["a"]["state_path_id"] in common_ids and p["b"]["state_path_id"] in common_ids
    ]
    # Check pair counts difference between full 1,184 and strict common 1,180
    cat_all = Counter(p["cat"] for p in d1_pairs_all)
    cat_com = Counter(p["cat"] for p in d1_pairs_common)

    # Filter P1 pairs to exact common raw pairs where P_core_8D is valid on both reps
    d1_p1_common = [
        p for p in d1_p1_all
        if extract_feature_vector(p["a"], "P_core_8D") is not None
        and extract_feature_vector(p["b"], "P_core_8D") is not None
    ]

    # Re-evaluate B0, B1, B2, B3, B4 strictly on the 1,180 common records under BOTH scalers!
    reps = ("B0_time_fdw", "B1_match_8D", "B2_match_8D", "B3_match_8D", "B4_match_8D", "P_core_7D", "B3_match_9D")
    by_scaler = {}
    for sc_mode in ("median_iqr", "zscore"):
        res_com = {
            rep: evaluate_representation_e1(d1_common, d1_pairs_common, d1_p1_common, rep, scaler_mode=sc_mode)
            for rep in reps
        }
        paired = [
            paired_family_delta(res_com["B3_match_8D"], res_com["B1_match_8D"]),
            paired_family_delta(res_com["B3_match_8D"], res_com["B2_match_8D"]),
            paired_family_delta(res_com["B3_match_8D"], res_com["B4_match_8D"]),
            paired_family_delta(res_com["B3_match_8D"], res_com["B0_time_fdw"]),
            paired_family_delta(res_com["B3_match_9D"], res_com["B3_match_8D"]),
        ]
        by_scaler[sc_mode] = {
            "summary": {
                rep: {
                    "cov": r["n_state_paths_covered"],
                    "P2_vs_P3": r["primary_P2_vs_P3_family_auroc"],
                    "Sep_P3_over_P2": r["medians"]["Sep_P3_over_P2"],
                    "P2_scale_med": r["factor_medians"].get("P2:data_scale", {}).get("med"),
                }
                for rep, r in res_com.items()
            },
            "paired_common_1180": paired,
        }

    # Exact 8 families with both P2 and P3
    p23_fams = sorted(
        f for f in {r["semantic_sql_family"] for r in d1_common}
        if any(p["family"] == f and p["cat"] == "P2" for p in d1_pairs_common)
        and any(p["family"] == f and p["cat"] == "P3" for p in d1_pairs_common)
    )
    fam_pair_breakdown = {
        f: {
            "P2": sum(1 for p in d1_pairs_common if p["family"] == f and p["cat"] == "P2"),
            "P3": sum(1 for p in d1_pairs_common if p["family"] == f and p["cat"] == "P3"),
            "P4": sum(1 for p in d1_pairs_common if p["family"] == f and p["cat"] == "P4"),
        }
        for f in p23_fams
    }

    return {
        "n_d1_all": len(d1_all),
        "n_d1_common": len(d1_common),
        "dropped_state_paths": dropped,
        "pair_counts_all_1184": dict(cat_all),
        "pair_counts_common_1180": dict(cat_com),
        "p2_p3_p4_identical_between_1184_and_1180": (
            cat_all["P2"] == cat_com["P2"]
            and cat_all["P3"] == cat_com["P3"]
            and cat_all["P4"] == cat_com["P4"]
        ),
        "n_d1_families_total": len({r["semantic_sql_family"] for r in d1_all}),
        "n_families_with_both_P2_and_P3": len(p23_fams),
        "p2_p3_families_breakdown": fam_pair_breakdown,
        "strict_common_1180_results": by_scaler,
    }


def audit_h2_7d_per_target() -> dict[str, Any]:
    """Check exact per-target Brier breakdown driving P_core_7D Delta_H2 = -0.0332 across K in {2,4,6}."""
    h2 = json.loads((OUT_DIR / "h2_offline_results.json").read_text(encoding="utf-8"))
    out: dict[str, Any] = {}
    for key in ("H2_primary_P_core_8D_m2", "H2_ablation_P_core_7D_m2", "H2_sensitivity_zscore"):
        d = h2[key]
        per_t_avg: dict[str, dict[str, float]] = {}
        for meth in METHODS:
            t_keys = list(d["by_K"]["2"]["methods"][meth]["per_target_brier_fam"].keys())
            per_t_avg[meth] = {
                t: float(np.mean([d["by_K"][str(k)]["methods"][meth]["per_target_brier_fam"][t] for k in (2, 4, 6)]))
                for t in t_keys
            }
        # Compute FCM-soft minus KM-hard per target averaged over K in {2,4,6}
        delta_t = {
            t: per_t_avg["FCM-soft"][t] - per_t_avg["KM-hard"][t]
            for t in per_t_avg["KM-hard"]
        }
        delta_soft_t = {
            t: per_t_avg["KM-soft"][t] - per_t_avg["KM-hard"][t]
            for t in per_t_avg["KM-hard"]
        }
        delta_cent_t = {
            t: per_t_avg["FCM-soft"][t] - per_t_avg["KM-soft"][t]
            for t in per_t_avg["KM-hard"]
        }
        out[key] = {
            "K246_mean_per_target_all_fam": per_t_avg,
            "K246_delta_FCMsoft_minus_KMhard": delta_t,
            "K246_delta_KMsoft_minus_KMhard": delta_soft_t,
            "K246_delta_FCMsoft_minus_KMsoft": delta_cent_t,
            "K6_per_target_all_fam": {
                meth: d["by_K"]["6"]["methods"][meth]["per_target_brier_fam"] for meth in METHODS
            },
        }
    return out


def freeze_v1_1_zscore(d1_records: list[dict[str, Any]]) -> tuple[dict[str, Any], str]:
    """Fit and freeze separate v1.1-zscore model strictly on D1_dev (zero D2 leakage!)."""
    h2_res = json.loads((OUT_DIR / "h2_offline_results.json").read_text(encoding="utf-8"))
    h2_z = h2_res["H2_sensitivity_zscore"]

    # Lock v1.1 reference D1_dev OOF Brier values at ALL K (especially K=6 & K=12!)
    oof_all_by_k = {
        str(k): {meth: h2_z["by_K"][str(k)]["methods"][meth]["brier_all_fam"]["mean"] for meth in METHODS}
        for k in K_GRID
    }
    oof_mix_by_k = {
        str(k): {meth: h2_z["by_K"][str(k)]["methods"][meth]["brier_mixed_fam"]["mean"] for meth in METHODS}
        for k in K_GRID
    }
    h3_locked_margins = {
        "derived_exclusively_from": "D1_dev_nested_CV_zscore",
        "primary_fixed_K": 6,
        "secondary_fixed_K": 12,
        "D1_dev_prevalence_brier_all": h2_z["prevalence_baseline"]["brier_all_fam"]["mean"],
        "D1_dev_prevalence_brier_mixed": h2_z["prevalence_baseline"]["brier_mixed_fam"]["mean"],
        "D1_dev_OOF_brier_all_by_K": oof_all_by_k,
        "D1_dev_OOF_brier_mixed_by_K": oof_mix_by_k,
        "rule_a_max_brier_fraction_of_fam_trPrev": 0.60,
        "rule_b_max_transfer_degradation_brier_H3a": 0.080,
        "rule_H3b_unseen_combination": "Report BOTH E_min^hard(y; Q) and E_min^conv(y; Q) for the frozen catalog Q at fixed K=6 and K=12",
    }

    m_primary = 2.0
    models_by_rep: dict[str, Any] = {}
    for rep in ("P_core_8D", "P_core_7D", "P_core_9D"):
        valid = []
        X_list = []
        for r in d1_records:
            v = extract_feature_vector(r, rep)
            if v is not None:
                valid.append(r)
                X_list.append(v)
        X = np.asarray(X_list, dtype=float)
        Y_core = np.asarray([[r[t] for t in CORE_TARGETS] for r in valid], dtype=float)
        Y_aux = np.asarray([[r["worker_join_present"], r["gac_agg_present"]] for r in valid], dtype=float)
        sc = FrozenScaler("zscore").fit(X)
        Z = sc.transform(X)
        Y_bundle = np.hstack([Y_core, Y_aux, Z])

        by_k = {}
        for k in K_GRID:
            c_km, meta_km = fit_kmeans(Z, k)
            Q_km, emp_km = fit_prototype_profiles(Z, Y_bundle, c_km, method_family="km", m=m_primary)
            c_fcm, meta_fcm = fit_fcm(Z, k, m=m_primary)
            Q_fcm, emp_fcm = fit_prototype_profiles(Z, Y_bundle, c_fcm, method_family="fcm", m=m_primary)
            by_k[str(k)] = {
                "km": {"centers": c_km.tolist(), "Q_bundle": Q_km.tolist(), "empty_dominant": emp_km, **meta_km},
                "fcm": {"centers": c_fcm.tolist(), "Q_bundle": Q_fcm.tolist(), "empty_dominant": emp_fcm, **meta_fcm},
            }
        models_by_rep[rep] = {
            "n_train_state_paths": len(valid),
            "n_train_families": len({r["semantic_sql_family"] for r in valid}),
            "train_core_prevalence": np.mean(Y_core, axis=0).tolist(),
            "seen_core_combinations": [list(c) for c in sorted({r["core_bits"] for r in valid})],
            "scaler": sc.to_dict(),
            "by_K": by_k,
        }

    # Write PROTOCOL_V1_1_SHA256SUMS for addendum
    add_bytes = (PROTO_DIR / "protocol_v1_1_addendum.md").read_bytes()
    add_sha = hashlib.sha256(add_bytes).hexdigest()
    (PROTO_DIR / "PROTOCOL_V1_1_SHA256SUMS").write_text(
        f"{add_sha}  protocol_v1_1_addendum.md\n", encoding="utf-8"
    )

    freeze_doc = {
        "freeze_version": "v1.1-zscore-model-freeze",
        "motivation_disclosure": "Post-offline versioned comparator motivated by median_iqr 59x/44x coordinate weighting discovered on D1_dev; frozen strictly on D1_dev prior to prospective live L1-L3 data collection.",
        "v1_0_protocol_sha256sums": (PROTO_DIR / "PROTOCOL_SHA256SUMS").read_text(encoding="utf-8").strip(),
        "v1_1_addendum_sha256": add_sha,
        "winning_representation": "P_core_8D",
        "scaler_mode": "zscore",
        "m_primary": m_primary,
        "core_targets": list(CORE_TARGETS),
        "aux_targets": ["worker_join_present", "gac_agg_present"],
        "h3_locked_margins": h3_locked_margins,
        "models_by_rep": models_by_rep,
    }
    raw_bytes = (json.dumps(freeze_doc, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    V1_1_FREEZE.write_bytes(raw_bytes)
    sha = hashlib.sha256(raw_bytes).hexdigest()
    V1_1_SHA.write_text(f"{sha}  model_freeze_v1_1_zscore.json\n", encoding="utf-8")
    return freeze_doc, sha


def machine_audit_h3_set(
    records: list[dict[str, Any]],
    freeze_doc: dict[str, Any],
    dev_oof_by_k: dict[str, dict[str, float]],
    rep_name: str = "P_core_8D",
) -> dict[str, Any]:
    """Compute exact machine-verifiable H3 verdict table (ALL vs KNOWN_COMBOS, Rule A & Rule B, E_min^hard & E_min^conv)."""
    m_doc = freeze_doc["models_by_rep"][rep_name]
    sc = FrozenScaler.from_dict(m_doc["scaler"])
    m_val = float(freeze_doc["m_primary"])
    seen_combos = {tuple(c) for c in m_doc["seen_core_combinations"]}
    train_prev = np.asarray(m_doc["train_core_prevalence"], dtype=float)

    valid = []
    X_list = []
    for r in records:
        v = extract_feature_vector(r, rep_name)
        if v is not None:
            valid.append(r)
            X_list.append(v)
    X = np.asarray(X_list, dtype=float)
    Z = sc.transform(X)
    Y_core = np.asarray([[r[t] for t in CORE_TARGETS] for r in valid], dtype=float)
    fams = [r["semantic_sql_family"] for r in valid]
    unseen_mask = np.array([r["core_bits"] not in seen_combos for r in valid], dtype=bool)
    known_mask = ~unseen_mask

    def fam_weighted_mean(vals: np.ndarray, mask: np.ndarray) -> tuple[float | None, int]:
        by_f = defaultdict(list)
        for i in range(len(valid)):
            if mask[i]:
                by_f[fams[i]].append(float(vals[i]))
        if not by_f:
            return None, 0
        return float(np.mean([np.mean(vs) for vs in by_f.values()])), len(by_f)

    # Family-weighted prevalence baselines (EXACT same family weighting as famBS!)
    tr_prev_err = np.mean((Y_core - train_prev[None, :]) ** 2, axis=1)
    loc_prev_all = np.mean(Y_core, axis=0)
    loc_prev_err_all = np.mean((Y_core - loc_prev_all[None, :]) ** 2, axis=1)
    all_mask = np.ones(len(valid), dtype=bool)

    fam_tr_prev_all, n_fam_all = fam_weighted_mean(tr_prev_err, all_mask)
    fam_loc_prev_all, _ = fam_weighted_mean(loc_prev_err_all, all_mask)
    fam_tr_prev_known, n_fam_known = fam_weighted_mean(tr_prev_err, known_mask)
    if np.any(known_mask):
        loc_prev_kn = np.mean(Y_core[known_mask], axis=0)
        loc_prev_err_kn = np.mean((Y_core - loc_prev_kn[None, :]) ** 2, axis=1)
        fam_loc_prev_known, _ = fam_weighted_mean(loc_prev_err_kn, known_mask)
    else:
        fam_loc_prev_known = None

    by_k: dict[str, Any] = {}
    for k in FIXED_KS:
        km_d = m_doc["by_K"][str(k)]["km"]
        fcm_d = m_doc["by_K"][str(k)]["fcm"]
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

        verdicts: dict[str, Any] = {}
        for meth, Y_hat in hats.items():
            bs = np.mean((Y_core - Y_hat) ** 2, axis=1)
            ex = np.all((Y_hat >= 0.5).astype(int) == Y_core.astype(int), axis=1).astype(float)
            dev_ref = float(dev_oof_by_k[str(k)][meth])

            def eval_subset(mask: np.ndarray, prev_ref: float | None) -> dict[str, Any]:
                fbs, nf = fam_weighted_mean(bs, mask)
                fex, _ = fam_weighted_mean(ex, mask)
                if fbs is None or prev_ref is None:
                    return {"n_paths": int(np.sum(mask)), "n_fam": nf, "famBS": None, "verdict": "NA"}
                thr_a = 0.60 * prev_ref
                thr_b = dev_ref + 0.080
                pass_a = fbs <= thr_a
                pass_b = fbs <= thr_b
                verdict = "PASS" if (pass_a and pass_b) else ("PARTIAL" if (pass_a or pass_b) else "FAIL")
                return {
                    "n_paths": int(np.sum(mask)),
                    "n_fam": nf,
                    "famBS": fbs,
                    "famExact": fex,
                    "fam_trPrev": prev_ref,
                    "ruleA_thr_060prev": thr_a,
                    "ruleA_pass": bool(pass_a),
                    "dev_OOF_ref": dev_ref,
                    "ruleB_thr_devPlus008": thr_b,
                    "ruleB_delta": fbs - dev_ref,
                    "ruleB_pass": bool(pass_b),
                    "verdict": verdict,
                }

            per_t_all = {CORE_TARGETS[j]: float(np.mean((Y_core[:, j] - Y_hat[:, j]) ** 2)) for j in range(4)}
            verdicts[meth] = {
                "ALL": eval_subset(all_mask, fam_tr_prev_all),
                "KNOWN_COMBOS": eval_subset(known_mask, fam_tr_prev_known),
                "per_target_brier_unweighted": per_t_all,
            }

        # Unseen combinations with BOTH E_min^hard and E_min^conv!
        unseen_bounds = {}
        if np.any(unseen_mask):
            for bits in sorted({valid[i]["core_bits"] for i in range(len(valid)) if unseen_mask[i]}):
                yv = np.asarray(bits, dtype=float)
                eh_km, _ = hard_catalog_brier_lower_bound(yv, Q_km)
                ec_km, _, _ = convex_hull_brier_lower_bound(yv, Q_km)
                eh_fcm, _ = hard_catalog_brier_lower_bound(yv, Q_fcm)
                ec_fcm, _, _ = convex_hull_brier_lower_bound(yv, Q_fcm)
                sub_i = np.array([i for i in range(len(valid)) if valid[i]["core_bits"] == bits], dtype=int)
                unseen_bounds[str(bits)] = {
                    "n_state_paths": int(len(sub_i)),
                    "E_min_hard_KM": eh_km,
                    "E_min_conv_KM": ec_km,
                    "E_min_hard_FCM": eh_fcm,
                    "E_min_conv_FCM": ec_fcm,
                    "actual_brier": {
                        meth: float(np.mean((Y_core[sub_i] - hats[meth][sub_i]) ** 2)) for meth in METHODS
                    },
                }

        by_k[str(k)] = {"methods": verdicts, "unseen_combo_bounds": unseen_bounds}

    return {
        "n_state_paths": len(valid),
        "n_fam_all": n_fam_all,
        "n_known": int(np.sum(known_mask)),
        "n_unseen": int(np.sum(unseen_mask)),
        "fam_trPrev_all": fam_tr_prev_all,
        "fam_locPrev_all": fam_loc_prev_all,
        "fam_trPrev_known": fam_tr_prev_known,
        "fam_locPrev_known": fam_loc_prev_known,
        "by_K": by_k,
    }


def run_h3b_loco_fixed_k_dual_bounds(
    d1_records: list[dict[str, Any]],
    scaler_mode: str,
) -> dict[str, Any]:
    """Run unseen-family H3b LOCO at fixed K=6 and K=12 with BOTH E_min^hard and E_min^conv."""
    valid = []
    X_list = []
    for r in d1_records:
        v = extract_feature_vector(r, "P_core_8D")
        if v is not None:
            valid.append(r)
            X_list.append(v)
    X_all = np.asarray(X_list, dtype=float)
    Y_core = np.asarray([[r[t] for t in CORE_TARGETS] for r in valid], dtype=float)
    target_core_bits = [(1, 0, 1, 1), (0, 0, 1, 1), (1, 0, 0, 1), (1, 0, 1, 0)]

    out: dict[str, Any] = {}
    for bits in target_core_bits:
        label = f"({bits[0]},{bits[1]},{bits[2]},{bits[3]})"
        te_all = [i for i, r in enumerate(valid) if r["core_bits"] == bits]
        te_fams = sorted({valid[i]["semantic_sql_family"] for i in te_all})
        yv = np.asarray(bits, dtype=float)
        cell_res = {}
        for k in FIXED_KS:
            preds = {m: [] for m in METHODS}
            eh_km_l, ec_km_l, eh_fcm_l, ec_fcm_l = [], [], [], []
            for tf in te_fams:
                te_idx = np.array([i for i in te_all if valid[i]["semantic_sql_family"] == tf], dtype=int)
                tr_idx = np.array(
                    [i for i in range(len(valid)) if valid[i]["core_bits"] != bits and valid[i]["semantic_sql_family"] != tf],
                    dtype=int,
                )
                sc = FrozenScaler(scaler_mode).fit(X_all[tr_idx])
                Z_tr, Z_te = sc.transform(X_all[tr_idx]), sc.transform(X_all[te_idx])
                Y_tr = Y_core[tr_idx]

                c_km, _ = fit_kmeans(Z_tr, k)
                Q_km, _ = fit_prototype_profiles(Z_tr, Y_tr, c_km, method_family="km", m=2.0)
                eh_k, _ = hard_catalog_brier_lower_bound(yv, Q_km)
                ec_k, _, _ = convex_hull_brier_lower_bound(yv, Q_km)
                eh_km_l.extend([eh_k] * len(te_idx))
                ec_km_l.extend([ec_k] * len(te_idx))
                preds["KM-hard"].extend(np.mean((Q_km[hard_assign(Z_te, c_km)] - yv) ** 2, axis=1).tolist())
                preds["KM-soft"].extend(np.mean((fcm_membership(Z_te, c_km, m=2.0) @ Q_km - yv) ** 2, axis=1).tolist())

                c_fcm, _ = fit_fcm(Z_tr, k, m=2.0)
                Q_fcm, _ = fit_prototype_profiles(Z_tr, Y_tr, c_fcm, method_family="fcm", m=2.0)
                eh_f, _ = hard_catalog_brier_lower_bound(yv, Q_fcm)
                ec_f, _, _ = convex_hull_brier_lower_bound(yv, Q_fcm)
                eh_fcm_l.extend([eh_f] * len(te_idx))
                ec_fcm_l.extend([ec_f] * len(te_idx))
                Uf = fcm_membership(Z_te, c_fcm, m=2.0)
                preds["FCM-hard"].extend(np.mean((Q_fcm[np.argmax(Uf, axis=1)] - yv) ** 2, axis=1).tolist())
                preds["FCM-soft"].extend(np.mean((Uf @ Q_fcm - yv) ** 2, axis=1).tolist())

            cell_res[str(k)] = {
                "E_min_hard_KM": float(np.mean(eh_km_l)),
                "E_min_conv_KM": float(np.mean(ec_km_l)),
                "E_min_hard_FCM": float(np.mean(eh_fcm_l)),
                "E_min_conv_FCM": float(np.mean(ec_fcm_l)),
                "brier": {m: float(np.mean(v)) for m, v in preds.items()},
            }
        out[label] = {"n_paths": len(te_all), "n_fam": len(te_fams), "by_K": cell_res}
    return out


def render_markdown_audit_tables(audit: dict[str, Any]) -> str:
    """Render 100% machine-generated Markdown verdict tables for both v1.0-frozen and v1.1-zscore."""
    lines = [
        "# Mašinski verifikovana H3 tabela prolaznosti (`v1.0-frozen` vs `v1.1-zscore`) i revizija konzistentnosti",
        "",
        "> Svi brojevi i `PASS / PARTIAL / FAIL` statusi ispod generisani su direktno skriptom `audit_and_freeze_v1_1.py` bez ručnog uređivanja.",
        "> **Pravilo A:** `famBS <= 0,60 × fam_trPrev` (ravnopravno ponderisano po testnim familijama).",
        "> **Pravilo B:** `famBS <= D1_dev_OOF + 0,080` (za istu verziju modela, isti `K` i istu metodu).",
        "> **Status:** `PASS` = A ∧ B; `PARTIAL` = A ⊕ B; `FAIL` = ¬A ∧ ¬B.",
        "",
    ]

    for ver_label, ver_key in (
        ("v1.0-frozen (`median_iqr`, neizmijenjen)", "v1_0_frozen"),
        ("v1.1-zscore (`zscore`, zamrznut isključivo nad `D1_dev`)", "v1_1_zscore"),
    ):
        vdata = audit["h3_retro_verdicts"][ver_key]
        lines.append(f"## {ver_label}")
        lines.append("")
        for k_str in ("6", "12"):
            lines.append(f"### Fiksni `K = {k_str}` (`ALL` putanje vs `KNOWN_COMBOS` podskup)")
            lines.append("")
            lines.append("| Skup (`sp`/`fam`/`uns`) | Podskup | `fam_trPrev` (`0,60×`) | `dev_OOF` (`+0,08`) | `KM-hard` [A/B] | `KM-soft` [A/B] | `FCM-hard` [A/B] | `FCM-soft` [A/B] |")
            lines.append("|---|---|---:|---:|---|---|---|---|")
            for sname, sres in vdata["sets"].items():
                for sub in ("ALL", "KNOWN_COMBOS"):
                    if sub == "KNOWN_COMBOS" and sres["n_unseen"] == 0:
                        continue
                    mk = sres["by_K"][k_str]["methods"]
                    r0 = mk["KM-hard"][sub]
                    if r0["famBS"] is None:
                        continue
                    prev_col = f"{r0['fam_trPrev']:.4f} (`{r0['ruleA_thr_060prev']:.4f}`)"
                    dev_col = f"{r0['dev_OOF_ref']:.4f} (`{r0['ruleB_thr_devPlus008']:.4f}`)"
                    cells = []
                    for meth in METHODS:
                        rm = mk[meth][sub]
                        ab = ("✓" if rm["ruleA_pass"] else "✗") + "/" + ("✓" if rm["ruleB_pass"] else "✗")
                        cells.append(f"`{rm['famBS']:.4f}` **{rm['verdict']}** ({ab})")
                    tag = f"`{sname}` ({sres['n_state_paths']}/{sres['n_fam_all']}/{sres['n_unseen']})" if sub == "ALL" else "↳ *samo poznati*"
                    lines.append(f"| {tag} | `{sub}` | {prev_col} | {dev_col} | " + " | ".join(cells) + " |")
            lines.append("")

        # Unseen combinations with dual bounds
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

    # Dual-bound H3b LOCO at fixed K=6 and K=12
    lines.append("## H3b retrospektivni LOCO (*unseen-family*) pri fiksnim `K = 6` i `K = 12` s dvojnom granicom ($E_{\\min}^{\\mathrm{hard}}$ / $E_{\\min}^{\\mathrm{conv}}$)")
    lines.append("")
    for sc_label, sc_key in (("v1.0 (`median_iqr`)", "median_iqr"), ("v1.1 (`zscore`)", "zscore")):
        lines.append(f"### {sc_label}")
        lines.append("")
        lines.append("| Ćelija (`sp`/`fam`) | $K$ | $E_{\\min}^{\\mathrm{hard}}$ (`KM`/`FCM`) | $E_{\\min}^{\\mathrm{conv}}$ (`KM`/`FCM`) | `KM-hard` | `KM-soft` | `FCM-hard` | `FCM-soft` |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        for cname, cdata in audit["h3b_loco_fixed_k_dual_bounds"][sc_key].items():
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


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    v1_0_sha = verify_v1_0_untouched()
    print(f"Verified v1.0-frozen untouched (model_freeze.json sha256={v1_0_sha[:16]}...)")

    exec_rows, path_rows, pair_rows = load_inventory()
    all_records = aggregate_state_paths(exec_rows, path_rows)
    d1_records = [r for r in all_records if r["campaign_id"] in D1_DEV_CAMPAIGNS]

    print("1/4 Auditing H1 strict common-sample (1,180) & common-pair intersection...")
    h1_audit = audit_h1_common_intersection(exec_rows, path_rows, pair_rows, all_records)
    print(
        f"    P2/P3/P4 identical between 1184 and 1180: {h1_audit['p2_p3_p4_identical_between_1184_and_1180']} "
        f"(nf={h1_audit['n_families_with_both_P2_and_P3']}/{h1_audit['n_d1_families_total']})"
    )

    print("2/4 Auditing H2 P_core_7D per-target Brier breakdown...")
    h2_7d_audit = audit_h2_7d_per_target()

    print("3/4 Freezing separate v1.1-zscore model strictly on D1_dev...")
    v1_1_doc, v1_1_sha = freeze_v1_1_zscore(d1_records)
    print(f"    FROZEN model_freeze_v1_1_zscore.json (sha256={v1_1_sha[:16]}...)")

    # Verify v1.1 SHA-256 right after writing
    assert hashlib.sha256(V1_1_FREEZE.read_bytes()).hexdigest() == v1_1_sha

    print("4/4 Running machine-generated H3 verdict audit (v1.0 & v1.1 at fixed K=6, 12) + dual-bound LOCO...")
    v1_0_doc = json.loads(V1_0_FREEZE.read_text(encoding="utf-8"))
    h2_all = json.loads((OUT_DIR / "h2_offline_results.json").read_text(encoding="utf-8"))

    v1_0_oof_by_k = {
        str(k): {m: h2_all["H2_primary_P_core_8D_m2"]["by_K"][str(k)]["methods"][m]["brier_all_fam"]["mean"] for m in METHODS}
        for k in FIXED_KS
    }
    v1_1_oof_by_k = {
        str(k): {m: h2_all["H2_sensitivity_zscore"]["by_K"][str(k)]["methods"][m]["brier_all_fam"]["mean"] for m in METHODS}
        for k in FIXED_KS
    }

    sets = {
        "D2_retro_topo_r3w2": [r for r in all_records if r["campaign_id"] == "topology" and r["topology_id"] == "r3w2s32"],
        "D2_retro_topo_r3w6": [r for r in all_records if r["campaign_id"] == "topology" and r["topology_id"] == "r3w6s32"],
        "D2_retro_topo_r4w2": [r for r in all_records if r["campaign_id"] == "topology" and r["topology_id"] == "r4w2s32"],
        "D2_retro_topo_all": [r for r in all_records if r["campaign_id"] == "topology"],
        "D2_retro_panel_h3_panel": [r for r in all_records if r["campaign_id"] == "h3_panel"],
        "D2_retro_param_regime_sig_blind": [r for r in all_records if r["campaign_id"] == "regime_sig_blind"],
        "D2_retro_panel_mixture": [r for r in all_records if r["campaign_id"] == "mixture"],
        "D2_retro_panel_diff_loc": [r for r in all_records if r["campaign_id"] == "diff_loc"],
        "D2_retro_log_logistika": [r for r in all_records if r["campaign_id"] == "logistika"],
    }

    h3_verdicts = {}
    for vkey, fdoc, oof_map in (
        ("v1_0_frozen", v1_0_doc, v1_0_oof_by_k),
        ("v1_1_zscore", v1_1_doc, v1_1_oof_by_k),
    ):
        h3_verdicts[vkey] = {
            "freeze_version": fdoc["freeze_version"],
            "sets": {sn: machine_audit_h3_set(sr, fdoc, oof_map, "P_core_8D") for sn, sr in sets.items()},
            "topology_invariance": evaluate_topology_invariance(sets["D2_retro_topo_all"], fdoc, "P_core_8D"),
        }

    loco_dual = {
        "median_iqr": run_h3b_loco_fixed_k_dual_bounds(d1_records, "median_iqr"),
        "zscore": run_h3b_loco_fixed_k_dual_bounds(d1_records, "zscore"),
    }

    audit = {
        "v1_0_model_freeze_sha256": v1_0_sha,
        "v1_1_model_freeze_sha256": v1_1_sha,
        "h1_common_intersection_audit": h1_audit,
        "h2_7d_per_target_audit": h2_7d_audit,
        "h3_retro_verdicts": h3_verdicts,
        "h3b_loco_fixed_k_dual_bounds": loco_dual,
    }
    (OUT_DIR / "h3_verdict_audit_v1_0_and_v1_1.json").write_text(
        json.dumps(audit, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    md = render_markdown_audit_tables(audit)
    (OUT_DIR / "h3_verdict_audit_tables.md").write_text(md, encoding="utf-8")

    # Re-verify v1.0 still untouched at the very end!
    assert verify_v1_0_untouched() == v1_0_sha
    print("\n=== STRICT COMMON-1180 H1 PAIRED DELTAS (P2 vs P3) ===")
    for sc_mode in ("median_iqr", "zscore"):
        print(f"  [{sc_mode}]:")
        for pt in h1_audit["strict_common_1180_results"][sc_mode]["paired_common_1180"]:
            d = pt["delta_P2_vs_P3"]
            print(f"    {pt['comparison']:28s} | {d['mean']:+.4f} [{d['ci_lo']:+.4f}, {d['ci_hi']:+.4f}] | W/T/L={pt['wins_a']}/{pt['ties']}/{pt['wins_b']}")

    print("\n=== 7D vs 8D PER-TARGET BRIER DELTA (K=2,4,6 mean, FCM-soft minus KM-hard) ===")
    for kname in ("H2_primary_P_core_8D_m2", "H2_ablation_P_core_7D_m2", "H2_sensitivity_zscore"):
        dt = h2_7d_audit[kname]["K246_delta_FCMsoft_minus_KMhard"]
        print(f"  {kname:26s}:", {t: round(v, 4) for t, v in dt.items()})

    print("\n=== TOPOLOGY INVARIANCE: v1.0-frozen vs v1.1-zscore ===")
    for vk in ("v1_0_frozen", "v1_1_zscore"):
        ti = h3_verdicts[vk]["topology_invariance"]
        for tn, td in ti.items():
            print(
                f"  {vk} | {tn:22s} | med_z(same/diff)={td['median_z_dist_same_struct']:.3f}/{(td['median_z_dist_diff_struct'] or 0):.3f} | "
                f"K6 agree(KM/FCM)={td['K6_KM_cluster_agreement_same_struct']:.3f}/{td['K6_FCM_cluster_agreement_same_struct']:.3f} | TVD={td['K6_FCM_median_TVD_same_struct']:.4f}"
            )
    print("\nWrote h3_verdict_audit_v1_0_and_v1_1.json & h3_verdict_audit_tables.md cleanly!")


if __name__ == "__main__":
    main()
