#!/usr/bin/env python3
"""Stage 2 (Offline H2 + H3b Retrospective LOCO):
  - Clean 2x2 ablation (KM-hard, KM-soft, FCM-hard, FCM-soft) across K in {2,4,6,8,12,16}
  - Identical training-set dominant-member semantic decoder q_k (no ridge leakage!)
  - Primary H2 metric: Delta_H2 = mean_{K in {2,4,6}} (BS_FCM-soft - BS_KM-hard) on mixed regimes
  - Secondary metrics: all-paths Brier, exact match, numeric MAE, per-target compression vs
    indirect decoding (8D vs 7D), center shrinkage, empty dominant clusters, shared decoded-space E1
  - Sensitivity: m in {1.5, 2.5}, zscore scaler, corpus-only (14 fam)
  - H3b Retrospective LOCO over the 4 well-supported multi-mechanism cells in D1_dev,
    strictly split into LOCO-within-family vs LOCO-unseen-family, with exact analytical
    convex-hull lower bound E_min(y; Q_train)!
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

from core_utils import (
    CORE_TARGETS,
    D1_DEV_CAMPAIGNS,
    FrozenScaler,
    ROOT,
    SEEDS,
    aggregate_state_paths,
    block_bootstrap_ci,
    center_geometry_diagnostics,
    convex_hull_brier_lower_bound,
    exact_auroc,
    extract_feature_vector,
    fcm_membership,
    fit_fcm,
    fit_kmeans,
    fit_prototype_profiles,
    hard_assign,
    load_inventory,
)

OUT_DIR = ROOT / "cjevovod" / "rezultati_offline"
K_GRID = (2, 4, 6, 8, 12, 16)
COMPACT_K = (2, 4, 6)
METHODS = ("KM-hard", "KM-soft", "FCM-hard", "FCM-soft")


def eval_predictions(
    Y_core_true: np.ndarray,
    Y_aux_true: np.ndarray,
    Z_true: np.ndarray,
    Y_core_hat: np.ndarray,
    Y_aux_hat: np.ndarray,
    Z_hat: np.ndarray,
    fams: list[str],
    mixed_mask: np.ndarray,
) -> dict[str, Any]:
    """Compute family-weighted primary (mixed Brier) and secondary H2 metrics."""
    # Per-sample errors
    bs_core_per_sample = np.mean((Y_core_true - Y_core_hat) ** 2, axis=1)
    bs_core_per_target = (Y_core_true - Y_core_hat) ** 2  # (n, 4)
    bs_aux_per_target = (Y_aux_true - Y_aux_hat) ** 2     # (n, 2): worker_join, gac_agg
    exact_match = np.all((Y_core_hat >= 0.5).astype(int) == Y_core_true.astype(int), axis=1).astype(float)
    mae_z = np.mean(np.abs(Z_true - Z_hat), axis=1)

    by_fam_idx: dict[str, list[int]] = defaultdict(list)
    for i, f in enumerate(fams):
        by_fam_idx[f].append(i)

    fam_bs_mixed: dict[str, float] = {}
    fam_bs_all: dict[str, float] = {}
    fam_exact_all: dict[str, float] = {}
    fam_exact_mixed: dict[str, float] = {}
    fam_mae_all: dict[str, float] = {}
    fam_target_bs: dict[str, dict[str, float]] = defaultdict(dict)

    for f, idxs in by_fam_idx.items():
        ia = np.asarray(idxs, dtype=int)
        fam_bs_all[f] = float(np.mean(bs_core_per_sample[ia]))
        fam_exact_all[f] = float(np.mean(exact_match[ia]))
        fam_mae_all[f] = float(np.mean(mae_z[ia]))
        for j, tname in enumerate(CORE_TARGETS):
            fam_target_bs[tname][f] = float(np.mean(bs_core_per_target[ia, j]))
        fam_target_bs["worker_join_present"][f] = float(np.mean(bs_aux_per_target[ia, 0]))
        fam_target_bs["gac_agg_present"][f] = float(np.mean(bs_aux_per_target[ia, 1]))
        im = ia[mixed_mask[ia]]
        if len(im) > 0:
            fam_bs_mixed[f] = float(np.mean(bs_core_per_sample[im]))
            fam_exact_mixed[f] = float(np.mean(exact_match[im]))

    return {
        "brier_mixed_fam": block_bootstrap_ci(fam_bs_mixed),
        "per_fam_brier_mixed": fam_bs_mixed,
        "brier_all_fam": block_bootstrap_ci(fam_bs_all),
        "per_fam_brier_all": fam_bs_all,
        "exact_match_all_fam": block_bootstrap_ci(fam_exact_all),
        "exact_match_mixed_fam": block_bootstrap_ci(fam_exact_mixed),
        "mae_profile_all_fam": block_bootstrap_ci(fam_mae_all),
        "per_fam_mae_all": fam_mae_all,
        "unweighted": {
            "brier_mixed": float(np.mean(bs_core_per_sample[mixed_mask])) if np.any(mixed_mask) else None,
            "brier_all": float(np.mean(bs_core_per_sample)),
            "exact_match_all": float(np.mean(exact_match)),
            "mae_profile_all": float(np.mean(mae_z)),
        },
        "per_target_brier_fam": {t: block_bootstrap_ci(d)["mean"] for t, d in fam_target_bs.items()},
    }


def run_h2_cv(
    records: list[dict[str, Any]],
    rep_name: str,
    *,
    scaler_mode: str = "median_iqr",
    m: float = 2.0,
    k_grid: tuple[int, ...] = K_GRID,
) -> dict[str, Any]:
    """Run Leave-One-Semantic-SQL-Family-Out CV for all 4 H2 methods across k_grid."""
    valid = []
    X_list = []
    for r in records:
        v = extract_feature_vector(r, rep_name)
        if v is not None:
            valid.append(r)
            X_list.append(v)
    X_all = np.asarray(X_list, dtype=float)
    Y_core = np.asarray([[r[t] for t in CORE_TARGETS] for r in valid], dtype=float)
    Y_aux = np.asarray([[r["worker_join_present"], r["gac_agg_present"]] for r in valid], dtype=float)
    mixed_mask = np.sum(Y_core, axis=1) >= 2
    fams_all = [r["semantic_sql_family"] for r in valid]
    uniq_fams = sorted(set(fams_all))
    n = len(valid)

    # Also build trivial prevalence baseline (training fold mean per target)
    Y_prev_hat = np.zeros_like(Y_core)
    Z_oof = np.zeros_like(X_all)

    # Storage for OOF predictions per (K, method)
    oof_core = {k: {meth: np.zeros_like(Y_core) for meth in METHODS} for k in k_grid}
    oof_aux = {k: {meth: np.zeros_like(Y_aux) for meth in METHODS} for k in k_grid}
    oof_z = {k: {meth: np.zeros_like(X_all) for meth in METHODS} for k in k_grid}
    geom_logs: dict[int, dict[str, list[dict[str, Any]]]] = {k: {"km": [], "fcm": []} for k in k_grid}

    for hold_fam in uniq_fams:
        te_idx = np.array([i for i, f in enumerate(fams_all) if f == hold_fam], dtype=int)
        tr_idx = np.array([i for i, f in enumerate(fams_all) if f != hold_fam], dtype=int)
        sc = FrozenScaler(scaler_mode).fit(X_all[tr_idx])
        Z_tr = sc.transform(X_all[tr_idx])
        Z_te = sc.transform(X_all[te_idx])
        Z_oof[te_idx] = Z_te

        Y_prev_hat[te_idx] = np.mean(Y_core[tr_idx], axis=0)
        # Concatenate targets [Y_core (4), Y_aux (2), Z_tr (d)] so ONE fixed q_k profile decodes all!
        Y_bundle_tr = np.hstack([Y_core[tr_idx], Y_aux[tr_idx], Z_tr])
        d_c, d_a = Y_core.shape[1], Y_aux.shape[1]

        for k in k_grid:
            # K-means centers
            c_km, meta_km = fit_kmeans(Z_tr, k)
            Q_km, emp_km = fit_prototype_profiles(Z_tr, Y_bundle_tr, c_km, method_family="km", m=m)
            dom_km = hard_assign(Z_te, c_km)
            U_km = fcm_membership(Z_te, c_km, m=m)
            hat_km_hard = Q_km[dom_km]
            hat_km_soft = U_km @ Q_km
            g_km = center_geometry_diagnostics(c_km, fcm_membership(Z_tr, c_km, m=m))
            g_km["empty_dominant"] = emp_km
            geom_logs[k]["km"].append(g_km)

            # FCM centers
            c_fcm, meta_fcm = fit_fcm(Z_tr, k, m=m)
            Q_fcm, emp_fcm = fit_prototype_profiles(Z_tr, Y_bundle_tr, c_fcm, method_family="fcm", m=m)
            U_fcm = fcm_membership(Z_te, c_fcm, m=m)
            dom_fcm = np.argmax(U_fcm, axis=1)
            hat_fcm_hard = Q_fcm[dom_fcm]
            hat_fcm_soft = U_fcm @ Q_fcm
            g_fcm = center_geometry_diagnostics(c_fcm, fcm_membership(Z_tr, c_fcm, m=m))
            g_fcm["empty_dominant"] = emp_fcm
            geom_logs[k]["fcm"].append(g_fcm)

            for meth, H in (
                ("KM-hard", hat_km_hard),
                ("KM-soft", hat_km_soft),
                ("FCM-hard", hat_fcm_hard),
                ("FCM-soft", hat_fcm_soft),
            ):
                oof_core[k][meth][te_idx] = H[:, :d_c]
                oof_aux[k][meth][te_idx] = H[:, d_c : d_c + d_a]
                oof_z[k][meth][te_idx] = H[:, d_c + d_a :]

    # Evaluate prevalence baseline
    prev_eval = eval_predictions(Y_core, Y_aux, Z_oof, Y_prev_hat, np.zeros_like(Y_aux), np.zeros_like(Z_oof), fams_all, mixed_mask)

    # Evaluate each (K, method)
    by_k: dict[str, Any] = {}
    for k in k_grid:
        by_k[str(k)] = {
            "methods": {
                meth: eval_predictions(
                    Y_core, Y_aux, Z_oof,
                    oof_core[k][meth], oof_aux[k][meth], oof_z[k][meth],
                    fams_all, mixed_mask,
                )
                for meth in METHODS
            },
            "geometry": {
                algo: {
                    "mean_center_dist": float(np.mean([g["mean_center_dist"] for g in geom_logs[k][algo]])),
                    "min_center_dist": float(np.mean([g["min_center_dist"] for g in geom_logs[k][algo]])),
                    "norm_entropy": float(np.mean([g["norm_entropy"] for g in geom_logs[k][algo]])),
                    "total_empty_dominant_across_folds": int(sum(g["empty_dominant"] for g in geom_logs[k][algo])),
                }
                for algo in ("km", "fcm")
            },
        }

    # PRIMARY H2 CRITERION: Delta_H2 over compact K in {2, 4, 6} on mixed regimes (family-weighted)
    mixed_fams = sorted(by_k["2"]["methods"]["FCM-soft"]["per_fam_brier_mixed"].keys())

    def compact_delta(m_a: str, m_b: str, metric_key: str = "per_fam_brier_mixed") -> dict[str, Any]:
        f_list = sorted(by_k["2"]["methods"][m_a][metric_key].keys())
        deltas = {}
        for f in f_list:
            vals_a = [by_k[str(k)]["methods"][m_a][metric_key][f] for k in COMPACT_K]
            vals_b = [by_k[str(k)]["methods"][m_b][metric_key][f] for k in COMPACT_K]
            deltas[f] = float(np.mean(vals_a) - np.mean(vals_b))
        return block_bootstrap_ci(deltas)

    primary_h2 = {
        "Delta_H2_FCMsoft_minus_KMhard_mixed_K246": compact_delta("FCM-soft", "KM-hard", "per_fam_brier_mixed"),
        "Decomp_soft_decoding_KMsoft_minus_KMhard_mixed_K246": compact_delta("KM-soft", "KM-hard", "per_fam_brier_mixed"),
        "Decomp_centers_FCMsoft_minus_KMsoft_mixed_K246": compact_delta("FCM-soft", "KM-soft", "per_fam_brier_mixed"),
        "All_paths_FCMsoft_minus_KMhard_K246": compact_delta("FCM-soft", "KM-hard", "per_fam_brier_all"),
        "MAE_FCMsoft_minus_KMhard_K246": compact_delta("FCM-soft", "KM-hard", "per_fam_mae_all"),
        "MAE_KMsoft_minus_KMhard_K246": compact_delta("KM-soft", "KM-hard", "per_fam_mae_all"),
        "MAE_FCMsoft_minus_KMsoft_K246": compact_delta("FCM-soft", "KM-soft", "per_fam_mae_all"),
        "n_mixed_state_paths": int(np.sum(mixed_mask)),
        "n_mixed_families": len(mixed_fams),
    }

    # Shared decoded semantic space E1 preservation (AUROC on P2 vs P3 using d(y_hat_a, y_hat_b))
    # Computed directly over records within each family (same_struct vs diff_struct pairs)
    e1_preserved: dict[str, dict[str, float | None]] = {}
    id_to_idx = {r["state_path_id"]: i for i, r in enumerate(valid)}
    # Build within-family same-struct vs diff-struct pairs
    by_f = defaultdict(list)
    for i, r in enumerate(valid):
        by_f[r["semantic_sql_family"]].append(i)
    for k in (4, 6, 8, 12):
        e1_preserved[str(k)] = {}
        for meth in METHODS:
            Y_hat = oof_core[k][meth]
            fam_aucs = {}
            for f, idxs in by_f.items():
                d_same, d_diff = [], []
                sub = idxs[:40]
                for a_i in range(len(sub)):
                    for b_i in range(a_i + 1, len(sub)):
                        ia, ib = sub[a_i], sub[b_i]
                        dist = float(np.linalg.norm(Y_hat[ia] - Y_hat[ib]))
                        if valid[ia]["core_bits"] == valid[ib]["core_bits"]:
                            d_same.append(dist)
                        else:
                            d_diff.append(dist)
                auc = exact_auroc(d_same, d_diff)
                if auc is not None:
                    fam_aucs[f] = auc
            e1_preserved[str(k)][meth] = block_bootstrap_ci(fam_aucs)["mean"]

    return {
        "rep": rep_name,
        "scaler": scaler_mode,
        "m": m,
        "n_state_paths": n,
        "n_semantic_families": len(uniq_fams),
        "prevalence_baseline": {
            "brier_mixed_fam": prev_eval["brier_mixed_fam"],
            "brier_all_fam": prev_eval["brier_all_fam"],
        },
        "primary_H2": primary_h2,
        "by_K": by_k,
        "shared_decoded_space_E1_auroc": e1_preserved,
    }


def run_h3b_retrospective_loco(
    records: list[dict[str, Any]],
    rep_name: str = "P_core_8D",
    m: float = 2.0,
) -> dict[str, Any]:
    """H3b Retrospective Leave-One-Combination-Out over the 4 well-supported multi-mechanism cells.

    Strictly separates:
      1. LOCO-within-family: hold out target combination c* only; other combinations of same SQL families stay in train.
      2. LOCO-unseen-family: hold out BOTH target combination c* AND all rows of each test semantic SQL family!
    Computes exact analytical convex-hull lower bound E_min(y; Q_train) and decomposes:
      total Brier = E_min (catalog/decoder limit) + excess error (center/membership error).
    """
    valid = []
    X_list = []
    for r in records:
        v = extract_feature_vector(r, rep_name)
        if v is not None:
            valid.append(r)
            X_list.append(v)
    X_all = np.asarray(X_list, dtype=float)
    Y_core = np.asarray([[r[t] for t in CORE_TARGETS] for r in valid], dtype=float)

    # 4 well-supported cells in D1_dev (each has >=3 semantic families and leaves ample constituent support!)
    # CORE_TARGETS bit order: (regional_agg, repartition, worker_spill, regional_spill)
    target_core_bits = [
        (1, 0, 1, 1),  # reg_agg=1, rep=0, wsp=1, rsp=1
        (0, 0, 1, 1),  # reg_agg=0, rep=0, wsp=1, rsp=1
        (1, 0, 0, 1),  # reg_agg=1, rep=0, wsp=0, rsp=1
        (1, 0, 1, 0),  # reg_agg=1, rep=0, wsp=1, rsp=0
    ]

    loco_results: dict[str, Any] = {}
    for bits in target_core_bits:
        label = f"ragg={bits[0]}_rep={bits[1]}_wsp={bits[2]}_rsp={bits[3]}"
        te_all = [i for i, r in enumerate(valid) if r["core_bits"] == bits]
        te_fams = sorted({valid[i]["semantic_sql_family"] for i in te_all})
        y_vec = np.asarray(bits, dtype=float)

        cell_out: dict[str, Any] = {
            "core_bits": list(bits),
            "n_test_state_paths": len(te_all),
            "n_test_families": len(te_fams),
            "test_families": te_fams,
            "within_family": {},
            "unseen_family": {},
        }

        for mode in ("within_family", "unseen_family"):
            for k in (4, 6, 8, 12):
                preds = {meth: [] for meth in METHODS}
                e_mins_km: list[float] = []
                e_mins_fcm: list[float] = []
                tr_constituent_min: int | None = None

                if mode == "within_family":
                    folds = [(te_all, [i for i in range(len(valid)) if valid[i]["core_bits"] != bits])]
                else:
                    # Leave out target family completely AND target combination from all remaining families
                    folds = [
                        (
                            [i for i in te_all if valid[i]["semantic_sql_family"] == tf],
                            [i for i in range(len(valid)) if valid[i]["core_bits"] != bits and valid[i]["semantic_sql_family"] != tf],
                        )
                        for tf in te_fams
                    ]

                for te_idx_list, tr_idx_list in folds:
                    if not te_idx_list or len(tr_idx_list) < k + 5:
                        continue
                    tr_idx = np.asarray(tr_idx_list, dtype=int)
                    te_idx = np.asarray(te_idx_list, dtype=int)
                    # Verify every active constituent mechanism is present in training!
                    const_counts = [int(np.sum(Y_core[tr_idx, j])) for j in range(4) if bits[j] == 1]
                    cmin = min(const_counts) if const_counts else 0
                    tr_constituent_min = cmin if tr_constituent_min is None else min(tr_constituent_min, cmin)

                    sc = FrozenScaler("median_iqr").fit(X_all[tr_idx])
                    Z_tr = sc.transform(X_all[tr_idx])
                    Z_te = sc.transform(X_all[te_idx])
                    Y_tr = Y_core[tr_idx]

                    c_km, _ = fit_kmeans(Z_tr, k)
                    Q_km, _ = fit_prototype_profiles(Z_tr, Y_tr, c_km, method_family="km", m=m)
                    em_km, _, _ = convex_hull_brier_lower_bound(y_vec, Q_km)
                    e_mins_km.extend([em_km] * len(te_idx))
                    dom_km = hard_assign(Z_te, c_km)
                    U_km = fcm_membership(Z_te, c_km, m=m)
                    preds["KM-hard"].extend(np.mean((Q_km[dom_km] - y_vec) ** 2, axis=1).tolist())
                    preds["KM-soft"].extend(np.mean((U_km @ Q_km - y_vec) ** 2, axis=1).tolist())

                    c_fcm, _ = fit_fcm(Z_tr, k, m=m)
                    Q_fcm, _ = fit_prototype_profiles(Z_tr, Y_tr, c_fcm, method_family="fcm", m=m)
                    em_fcm, _, _ = convex_hull_brier_lower_bound(y_vec, Q_fcm)
                    e_mins_fcm.extend([em_fcm] * len(te_idx))
                    U_fcm = fcm_membership(Z_te, c_fcm, m=m)
                    dom_fcm = np.argmax(U_fcm, axis=1)
                    preds["FCM-hard"].extend(np.mean((Q_fcm[dom_fcm] - y_vec) ** 2, axis=1).tolist())
                    preds["FCM-soft"].extend(np.mean((U_fcm @ Q_fcm - y_vec) ** 2, axis=1).tolist())

                mean_em_km = float(np.mean(e_mins_km)) if e_mins_km else None
                mean_em_fcm = float(np.mean(e_mins_fcm)) if e_mins_fcm else None
                cell_out[mode][str(k)] = {
                    "min_train_constituent_support": tr_constituent_min,
                    "E_min_KM_catalog": mean_em_km,
                    "E_min_FCM_catalog": mean_em_fcm,
                    "brier": {meth: float(np.mean(v)) if v else None for meth, v in preds.items()},
                    "excess_over_E_min": {
                        "KM-hard": (float(np.mean(preds["KM-hard"])) - mean_em_km) if (preds["KM-hard"] and mean_em_km is not None) else None,
                        "KM-soft": (float(np.mean(preds["KM-soft"])) - mean_em_km) if (preds["KM-soft"] and mean_em_km is not None) else None,
                        "FCM-hard": (float(np.mean(preds["FCM-hard"])) - mean_em_fcm) if (preds["FCM-hard"] and mean_em_fcm is not None) else None,
                        "FCM-soft": (float(np.mean(preds["FCM-soft"])) - mean_em_fcm) if (preds["FCM-soft"] and mean_em_fcm is not None) else None,
                    },
                }
        loco_results[label] = cell_out
    return loco_results


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    exec_rows, path_rows, _ = load_inventory()
    all_records = aggregate_state_paths(exec_rows, path_rows)
    d1_records = [r for r in all_records if r["campaign_id"] in D1_DEV_CAMPAIGNS]
    corpus_records = [r for r in d1_records if r["campaign_id"] == "corpus"]

    print("Running H2 primary 2x2 ablation on D1_dev (P_core_8D, median_iqr, m=2.0)...")
    h2_8d = run_h2_cv(d1_records, "P_core_8D", scaler_mode="median_iqr", m=2.0)
    print("Running H2 7D ablation (without D_rep/W — indirect repartition decoding)...")
    h2_7d = run_h2_cv(d1_records, "P_core_7D", scaler_mode="median_iqr", m=2.0)
    print("Running H2 9D ablation (+ B/W)...")
    h2_9d = run_h2_cv(d1_records, "P_core_9D", scaler_mode="median_iqr", m=2.0)
    print("Running H2 sensitivity: zscore, m=1.5, m=2.5, corpus-only (14 fam)...")
    h2_z = run_h2_cv(d1_records, "P_core_8D", scaler_mode="zscore", m=2.0)
    h2_m15 = run_h2_cv(d1_records, "P_core_8D", scaler_mode="median_iqr", m=1.5)
    h2_m25 = run_h2_cv(d1_records, "P_core_8D", scaler_mode="median_iqr", m=2.5)
    h2_corpus = run_h2_cv(corpus_records, "P_core_8D", scaler_mode="median_iqr", m=2.0)
    print("Running H3b Retrospective LOCO (within-family vs unseen-family + analytical E_min)...")
    h3b_loco = run_h3b_retrospective_loco(d1_records, "P_core_8D", m=2.0)

    out = {
        "H2_primary_P_core_8D_m2": h2_8d,
        "H2_ablation_P_core_7D_m2": h2_7d,
        "H2_ablation_P_core_9D_m2": h2_9d,
        "H2_sensitivity_zscore": h2_z,
        "H2_sensitivity_m15": h2_m15,
        "H2_sensitivity_m25": h2_m25,
        "H2_sensitivity_corpus_14fam": h2_corpus,
        "H3b_retrospective_LOCO": h3b_loco,
    }
    (OUT_DIR / "h2_offline_results.json").write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Print crisp console summary
    p = h2_8d["primary_H2"]
    print("\n=== H2 PRIMARY CRITERION (P_core_8D, m=2.0, mixed regimes, K in {2,4,6}) ===")
    for k, v in p.items():
        if isinstance(v, dict):
            print(f"  {k:52s}: {v['mean']:+.4f} [{v['ci_lo']:+.4f}, {v['ci_hi']:+.4f}] (nf={v['n_families']})")
    print("\n=== H2 FULL K CURVE (P_core_8D, family-weighted Brier MIXED / ALL / MAE) ===")
    for k in K_GRID:
        bk = h2_8d["by_K"][str(k)]["methods"]
        g = h2_8d["by_K"][str(k)]["geometry"]
        print(
            f"  K={k:2d} | MIXED BS: KMh={bk['KM-hard']['brier_mixed_fam']['mean']:.4f} KMs={bk['KM-soft']['brier_mixed_fam']['mean']:.4f} "
            f"FCMh={bk['FCM-hard']['brier_mixed_fam']['mean']:.4f} FCMs={bk['FCM-soft']['brier_mixed_fam']['mean']:.4f} | "
            f"MAE: KMh={bk['KM-hard']['mae_profile_all_fam']['mean']:.4f} KMs={bk['KM-soft']['mae_profile_all_fam']['mean']:.4f} "
            f"FCMs={bk['FCM-soft']['mae_profile_all_fam']['mean']:.4f} | "
            f"cd(KM/FCM)={g['km']['mean_center_dist']:.2f}/{g['fcm']['mean_center_dist']:.2f} empFCM={g['fcm']['total_empty_dominant_across_folds']}"
        )
    print("\n=== H3b RETROSPECTIVE LOCO (K=6, P_core_8D) ===")
    for cname, cdata in h3b_loco.items():
        for mode in ("within_family", "unseen_family"):
            d6 = cdata[mode]["6"]
            b = d6["brier"]
            print(
                f"  {cname} [{mode:13s}] | E_min(KM/FCM)={d6['E_min_KM_catalog']:.4f}/{d6['E_min_FCM_catalog']:.4f} | "
                f"KMh={b['KM-hard']:.4f} KMs={b['KM-soft']:.4f} FCMh={b['FCM-hard']:.4f} FCMs={b['FCM-soft']:.4f}"
            )


if __name__ == "__main__":
    main()
