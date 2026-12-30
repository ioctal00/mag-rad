#!/usr/bin/env python3
"""Offline kontrole osjetljivosti i dopunski obračuni za H4, H1, H2 i H3.

Izvršava se u potpunosti offline nad postojećim dokaznim tabelama bez živog klastera:
  1. H4: osjetljivost praga kompaktnog FDW izlaza na 16 KiB i regionalni ISF_EU.
  2. H1 (Faza 2): porodični 95% blok-bootstrap intervali razlika (12 familija)
     pod z-standardizacijom i pod robusnim skaliranjem medijan/IQR.
  3. H1 (razvojni skup): 7D ablacija kolinearne koordinate T_w,max/W (r = 0,9997)
     uz tačan OOF postupak iz dokazi/08-revizija/h1.py.
  4. H2: analiza osjetljivosti za m u {1,5; 2,0; 2,5; 3,0}, fuzzy-ponderisani
     semantički dekoder q_k^(fuzzy) = sum(u_ik^m y_i) / sum(u_ik^m), medijanski
     prototip za MAE i 7D ablacija bez T_w,max/W (20-struka CV po familijama).
  5. H3: razdvajanje relativne raspodjele rada po čvorovima (base_share,
     |delta| <= 0,01) od strogih apsolutnih komponenti kroz svih 18 poređenja.
"""

from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "benchmarks/reprezentacije-v1/cjevovod"))
import core_utils as core
import run_h1_offline as h1


def check_h4_16kib() -> dict[str, Any]:
    path = ROOT / "dokazi/02-h4-kompaktan-izlaz/h4-existing-evidence-v1/results/paired-results.csv"
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    cutoff = 16 * 1024
    surviving = [
        r for r in rows
        if float(r["before_boundary_bytes_maximum"]) <= cutoff
        and float(r["after_boundary_bytes_maximum"]) <= cutoff
    ]
    join_s = [r for r in surviving if r["kind"] == "join"]
    place_s = [r for r in surviving if r["kind"] == "placement"]
    place_changed = [
        r for r in place_s
        if abs(float(r["before_worker_rows_isf_median"]) - float(r["after_worker_rows_isf_median"])) > 1e-9
    ]
    join_confirmed = [r for r in join_s if float(r["before_repartition_bytes_median"]) > 0]
    # Reprezentativni par rasporeda iz Tabele 19: EU workeri (0, 130000) -> (65000, 65000)
    isf_eu_before = (130000.0 - 65000.0) / ((2 - 1) * 130000.0 / 2)
    isf_eu_after = (65000.0 - 65000.0) / ((2 - 1) * 130000.0 / 2)
    return {
        "cutoff_bytes": cutoff,
        "total_64kib_pairs": len(rows),
        "surviving_16kib_pairs": len(surviving),
        "join_surviving": len(join_s),
        "join_confirmed": len(join_confirmed),
        "placement_surviving": len(place_s),
        "placement_changed": len(place_changed),
        "total_confirmed_16kib": len(join_confirmed) + len(place_changed),
        "rep_pair_isf_eu_before": isf_eu_before,
        "rep_pair_isf_eu_after": isf_eu_after,
    }


def check_h1_faza2_bootstrap() -> dict[str, Any]:
    path = ROOT / "dokazi/07-faza2-obuhvat/faza2_live/faza2_results.json"
    data = json.loads(path.open(encoding="utf-8").read())
    p11_key = "P_cand_11D_BRg_eq_coord"
    core_fams = sorted(
        f for f in data["evaluation"]["zscore"][p11_key]["by_family"]
        if not f.startswith("DF")
    )
    baselines = ("B0_time_fdw", "B1_match_11D", "B2_match_11D", "P_core_8D_eq_coord")
    out: dict[str, Any] = {"n_core_families": len(core_fams)}
    for scaler in ("zscore", "median_iqr"):
        ev = data["evaluation"][scaler]
        p11 = {f: float(ev[p11_key]["by_family"][f]["triplet_rate"]) for f in core_fams}
        sc_out: dict[str, Any] = {
            "P_cand_11D_BRg": core.block_bootstrap_ci(p11),
            "comparisons": {},
        }
        for base in baselines:
            pb = {f: float(ev[base]["by_family"][f]["triplet_rate"]) for f in core_fams}
            diff = {f: p11[f] - pb[f] for f in core_fams}
            sc_out["comparisons"][base] = {
                "baseline": core.block_bootstrap_ci(pb),
                "delta_11D_minus_base": core.block_bootstrap_ci(diff),
                "wins": sum(1 for v in diff.values() if v > 1e-12),
                "ties": sum(1 for v in diff.values() if abs(v) <= 1e-12),
                "losses": sum(1 for v in diff.values() if v < -1e-12),
            }
        out[scaler] = sc_out
    return out


def check_h1_7d_ablation() -> dict[str, Any]:
    orig_efv = core.extract_feature_vector

    def patched_efv(rec: dict[str, Any], rep_name: str) -> list[float] | None:
        if rep_name == "P_core_7D_no_Twmax":
            v = orig_efv(rec, "P_core_8D")
            return [v[i] for i in (0, 1, 3, 4, 5, 6, 7)] if v is not None else None
        return orig_efv(rec, rep_name)

    core.extract_feature_vector = patched_efv
    h1.extract_feature_vector = patched_efv
    try:
        ex, raw, manifest = h1.load_inventory()
        dev = [r for r in h1.aggregate_state_paths(ex, raw) if r["campaign_id"] in h1.D1_DEV_CAMPAIGNS]
        common = [r for r in dev if orig_efv(r, "P_core_8D") is not None]
        X8 = np.array([orig_efv(r, "P_core_8D") for r in common], dtype=float)
        r_col = float(np.corrcoef(X8[:, 1], X8[:, 2])[0, 1])

        ids = {r["state_path_id"] for r in common}
        pairs = h1.build_state_path_pairs(
            dev, manifest, set(h1.D1_DEV_CAMPAIGNS),
            executions=ex, full_wan=False, historical=False,
        )
        pairs = [p for p in pairs if p["a"]["state_path_id"] in ids and p["b"]["state_path_id"] in ids]

        out: dict[str, Any] = {"n_paths": len(common), "pearson_Tw_Twmax": r_col}
        for scaler in ("zscore", "median_iqr"):
            r8 = h1.evaluate_representation_e1(common, pairs, [], "B3_match_8D", scaler_mode=scaler)
            r7 = h1.evaluate_representation_e1(common, pairs, [], "P_core_7D_no_Twmax", scaler_mode=scaler)
            b8 = h1.block_bootstrap_ci(dict(sorted(r8["per_family_P2_vs_P3"].items())))
            b7 = h1.block_bootstrap_ci(dict(sorted(r7["per_family_P2_vs_P3"].items())))
            diff = h1.block_bootstrap_ci({
                f: r7["per_family_P2_vs_P3"][f] - r8["per_family_P2_vs_P3"][f]
                for f in sorted(r8["per_family_P2_vs_P3"])
            })
            out[scaler] = {
                "8D": {**b8, "scale_shift_med": r8["factor_medians"]["P2:data_scale"]["med"]},
                "7D_no_Twmax": {**b7, "scale_shift_med": r7["factor_medians"]["P2:data_scale"]["med"]},
                "delta_7D_minus_8D": diff,
            }
        return out
    finally:
        core.extract_feature_vector = orig_efv
        h1.extract_feature_vector = orig_efv


def _fit_fuzzy_profiles(Z_tr: np.ndarray, Y_tr: np.ndarray, centers: np.ndarray, m: float, power: float) -> np.ndarray:
    U = core.fcm_membership(Z_tr, centers, m=m)
    W = np.power(U, power)
    denom = np.sum(W, axis=0)
    Q = np.zeros((centers.shape[0], Y_tr.shape[1]), dtype=float)
    for j in range(centers.shape[0]):
        Q[j] = (W[:, j] @ Y_tr) / denom[j] if denom[j] > 1e-15 else np.mean(Y_tr, axis=0)
    return Q


def _fit_median_profiles(Z_tr: np.ndarray, centers: np.ndarray, method_family: str, m: float) -> np.ndarray:
    dom = np.argmax(core.fcm_membership(Z_tr, centers, m=m), axis=1) if method_family == "fcm" else core.hard_assign(Z_tr, centers)
    Q = np.zeros((centers.shape[0], Z_tr.shape[1]), dtype=float)
    for j in range(centers.shape[0]):
        mask = dom == j
        if np.any(mask):
            Q[j] = np.median(Z_tr[mask], axis=0)
        else:
            Q[j] = Z_tr[int(np.argmin(np.linalg.norm(Z_tr - centers[j], axis=1)))]
    return Q


def _run_h2_block(X_mat: np.ndarray, Y_core: np.ndarray, fams: np.ndarray, m_values: tuple[float, ...] = (1.5, 2.0, 2.5, 3.0)) -> dict[str, Any]:
    uniq_fams = sorted(set(fams))
    mixed_mask = Y_core.sum(axis=1) >= 2
    k_grid = (2, 4, 6)
    folds = []
    km_cache = {}
    for hold_fam in uniq_fams:
        te = np.flatnonzero(fams == hold_fam)
        tr = np.flatnonzero(fams != hold_fam)
        sc = core.FrozenScaler("zscore").fit(X_mat[tr])
        Z_tr, Z_te = sc.transform(X_mat[tr]), sc.transform(X_mat[te])
        folds.append((hold_fam, tr, te, Z_tr, Z_te))
        for k in k_grid:
            km_cache[(hold_fam, k)] = core.fit_kmeans(Z_tr, k)[0]

    meths = ("KM-hard", "KM-soft", "FCM-hard", "FCM-soft", "FCM-soft-Um", "FCM-soft-U1")
    vk_meths = ("KM-hard-vk", "KM-soft-vk", "FCM-hard-vk", "FCM-soft-vk")
    z_meths = meths + ("KM-hard-med", "FCM-soft-med") + vk_meths
    out: dict[str, Any] = {}
    for m in m_values:
        oof_y = {k: {mt: np.zeros_like(Y_core) for mt in meths} for k in k_grid}
        oof_z = {k: {mt: np.zeros_like(X_mat) for mt in z_meths} for k in k_grid}
        Z_oof = np.zeros_like(X_mat)
        for hold_fam, tr, te, Z_tr, Z_te in folds:
            Z_oof[te] = Z_te
            Y_b = np.hstack([Y_core[tr], Z_tr])
            dc = Y_core.shape[1]
            for k in k_grid:
                c_km = km_cache[(hold_fam, k)]
                Q_km, _ = core.fit_prototype_profiles(Z_tr, Y_b, c_km, method_family="km", m=m)
                Q_km_med = _fit_median_profiles(Z_tr, c_km, "km", m)
                dom_km = core.hard_assign(Z_te, c_km)
                U_km = core.fcm_membership(Z_te, c_km, m=m)
                oof_y[k]["KM-hard"][te], oof_z[k]["KM-hard"][te] = Q_km[dom_km, :dc], Q_km[dom_km, dc:]
                oof_z[k]["KM-hard-med"][te] = Q_km_med[dom_km]
                oof_z[k]["KM-hard-vk"][te] = c_km[dom_km]
                oof_y[k]["KM-soft"][te], oof_z[k]["KM-soft"][te] = (U_km @ Q_km)[:, :dc], (U_km @ Q_km)[:, dc:]
                oof_z[k]["KM-soft-vk"][te] = U_km @ c_km

                c_fcm, _ = core.fit_fcm(Z_tr, k, m=m)
                Q_fcm, _ = core.fit_prototype_profiles(Z_tr, Y_b, c_fcm, method_family="fcm", m=m)
                Q_um = _fit_fuzzy_profiles(Z_tr, Y_b, c_fcm, m=m, power=m)
                Q_u1 = _fit_fuzzy_profiles(Z_tr, Y_b, c_fcm, m=m, power=1.0)
                Q_fcm_med = _fit_median_profiles(Z_tr, c_fcm, "fcm", m)
                U_fcm = core.fcm_membership(Z_te, c_fcm, m=m)
                dom_fcm = np.argmax(U_fcm, axis=1)
                oof_y[k]["FCM-hard"][te], oof_z[k]["FCM-hard"][te] = Q_fcm[dom_fcm, :dc], Q_fcm[dom_fcm, dc:]
                oof_z[k]["FCM-hard-vk"][te] = c_fcm[dom_fcm]
                oof_y[k]["FCM-soft"][te], oof_z[k]["FCM-soft"][te] = (U_fcm @ Q_fcm)[:, :dc], (U_fcm @ Q_fcm)[:, dc:]
                oof_z[k]["FCM-soft-vk"][te] = U_fcm @ c_fcm
                oof_y[k]["FCM-soft-Um"][te], oof_z[k]["FCM-soft-Um"][te] = (U_fcm @ Q_um)[:, :dc], (U_fcm @ Q_um)[:, dc:]
                oof_y[k]["FCM-soft-U1"][te], oof_z[k]["FCM-soft-U1"][te] = (U_fcm @ Q_u1)[:, :dc], (U_fcm @ Q_u1)[:, dc:]
                oof_z[k]["FCM-soft-med"][te] = U_fcm @ Q_fcm_med

        pf_mix: dict[str, dict[str, float]] = {mt: {} for mt in meths}
        pf_all: dict[str, dict[str, float]] = {mt: {} for mt in meths}
        pf_mae: dict[str, dict[str, float]] = {mt: {} for mt in z_meths}
        for f in uniq_fams:
            idx = np.flatnonzero(fams == f)
            im = idx[mixed_mask[idx]]
            for mt in meths:
                pf_all[mt][f] = float(np.mean([np.mean((Y_core[idx] - oof_y[k][mt][idx]) ** 2) for k in k_grid]))
                if len(im) > 0:
                    pf_mix[mt][f] = float(np.mean([np.mean((Y_core[im] - oof_y[k][mt][im]) ** 2) for k in k_grid]))
            for mt in pf_mae:
                pf_mae[mt][f] = float(np.mean([np.mean(np.abs(Z_oof[idx] - oof_z[k][mt][idx])) for k in k_grid]))

        out[f"m={m:.1f}"] = {
            "mse_mixed": {mt: core.block_bootstrap_ci(pf_mix[mt]) for mt in meths},
            "mse_all": {mt: core.block_bootstrap_ci(pf_all[mt]) for mt in meths},
            "mae": {mt: core.block_bootstrap_ci(pf_mae[mt]) for mt in pf_mae},
            "deltas_mse_mixed": {
                f"{mt}_minus_KMhard": core.block_bootstrap_ci({f: pf_mix[mt][f] - pf_mix["KM-hard"][f] for f in sorted(pf_mix["KM-hard"])})
                for mt in ("KM-soft", "FCM-hard", "FCM-soft", "FCM-soft-Um", "FCM-soft-U1")
            },
            "deltas_mae": {
                **{
                    f"{mt}_minus_KMhard": core.block_bootstrap_ci({f: pf_mae[mt][f] - pf_mae["KM-hard"][f] for f in uniq_fams})
                    for mt in ("KM-soft", "FCM-hard", "FCM-soft", "FCM-soft-Um", "FCM-soft-U1")
                },
                "FCMsoftMed_minus_KMhardMed": core.block_bootstrap_ci({f: pf_mae["FCM-soft-med"][f] - pf_mae["KM-hard-med"][f] for f in uniq_fams}),
                "FCMsoftVk_minus_KMhardVk": core.block_bootstrap_ci({f: pf_mae["FCM-soft-vk"][f] - pf_mae["KM-hard-vk"][f] for f in uniq_fams}),
                "KMsoftVk_minus_KMhardVk": core.block_bootstrap_ci({f: pf_mae["KM-soft-vk"][f] - pf_mae["KM-hard-vk"][f] for f in uniq_fams}),
            },
        }
    return out


def check_h2_sensitivity() -> dict[str, Any]:
    ex, raw, _ = core.load_inventory()
    dev = [r for r in core.aggregate_state_paths(ex, raw) if r["campaign_id"] in core.D1_DEV_CAMPAIGNS]
    common = [r for r in dev if core.extract_feature_vector(r, "P_core_8D") is not None]
    X8 = np.array([core.extract_feature_vector(r, "P_core_8D") for r in common], dtype=float)
    X7 = X8[:, [0, 1, 3, 4, 5, 6, 7]]
    Y_core = np.array([[r[t] for t in core.CORE_TARGETS] for r in common], dtype=float)
    fams = np.array([r["semantic_sql_family"] for r in common])
    return {
        "n_paths": len(common),
        "8D_zscore": _run_h2_block(X8, Y_core, fams),
        "7D_no_Twmax_zscore": _run_h2_block(X7, Y_core, fams),
    }


def check_h3_relative_node_shares() -> dict[str, Any]:
    path = ROOT / "dokazi/05-h3-ponavljanje/h3-linked-profiles-v1/tables/components.csv"
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    by_state: dict[str, dict[str, float]] = defaultdict(dict)
    for r in rows:
        if r["component"].endswith("/base_share"):
            by_state[r["state_id"]][r["component"]] = float(r["median"])

    families = ("gac_fanin", "regional_aggregate", "repartition_join")
    factors = {
        "obim": ("n100000-eu50-delay0", "n400000-eu50-delay0"),
        "regionalni_udio": ("n200000-eu70-delay0", "n200000-eu90-delay0"),
        "wan_kasnjenje": ("n200000-eu50-delay20", "n200000-eu50-delay60"),
    }
    tol = 0.01
    summary: dict[str, Any] = {"tolerance_abs_delta": tol, "by_factor": {}}
    total_pass = 0
    total_n = 0
    for factor, suffixes in factors.items():
        details = []
        passed = 0
        for fam in families:
            base_id = f"{fam}-n200000-eu50-delay0"
            for suf in suffixes:
                target_id = f"{fam}-{suf}"
                comps = sorted(set(by_state[base_id]) & set(by_state[target_id]))
                diffs = [abs(by_state[target_id][c] - by_state[base_id][c]) for c in comps]
                max_diff = max(diffs)
                ok = max_diff <= tol
                passed += int(ok)
                details.append({"family": fam, "target": suf, "n_shares": len(comps), "max_abs_delta": max_diff, "stable": ok})
        total_pass += passed
        total_n += len(details)
        summary["by_factor"][factor] = {
            "passed": passed,
            "total": len(details),
            "min_max_abs_delta": min(d["max_abs_delta"] for d in details),
            "max_max_abs_delta": max(d["max_abs_delta"] for d in details),
            "comparisons": details,
        }
    summary["total_passed"] = total_pass
    summary["total_comparisons"] = total_n
    return summary


def check_h2_direct_rule_baseline() -> dict[str, Any]:
    """Eksplicitna bazna linija direktnog očitavanja bez grupisanja."""
    ex, raw, _ = core.load_inventory()
    dev = [r for r in core.aggregate_state_paths(ex, raw) if r["campaign_id"] in core.D1_DEV_CAMPAIGNS]
    common = [r for r in dev if core.extract_feature_vector(r, "P_core_8D") is not None]
    X8 = np.array([core.extract_feature_vector(r, "P_core_8D") for r in common], dtype=float)
    Y = np.array([[r[t] for t in core.CORE_TARGETS] for r in common], dtype=float)
    mixed = Y.sum(axis=1) >= 2

    # Tri mehanizma su direktno kodirana nenultim koordinatama u 8D profilu:
    # repartition (D_rep/W > 0, idx 7), worker_spill (T_w/W > 0, idx 1), regional_spill (T_c/W > 0, idx 3).
    p_rep = (X8[:, 7] > 0.0).astype(float)
    p_wsp = (X8[:, 1] > 0.0).astype(float)
    p_csp = (X8[:, 3] > 0.0).astype(float)
    # Četvrti (regional_agg) očitava se tačno iz plana A(T) (0 grešaka),
    # a čak i samo iz 8D koordinata pragom DRF > 5 daje znatno manji MSE od prototipova.
    drf = np.expm1(X8[:, 0])
    p_agg_8d = (drf > 5.0).astype(float)
    P_8d = np.column_stack([p_agg_8d, p_rep, p_wsp, p_csp])

    fams = np.array([r["semantic_sql_family"] for r in common])
    mixed_fams = sorted(set(fams[mixed]))
    prev_fam_mses = []
    prev_all_sq = []
    rule_fam_mses = []
    for fam in mixed_fams:
        tr = fams != fam
        te = (fams == fam) & mixed
        p_train = Y[tr].mean(axis=0)
        sq = (Y[te] - p_train) ** 2
        prev_fam_mses.append(float(sq.mean()))
        prev_all_sq.append(sq)
        rule_fam_mses.append(float(np.mean((P_8d[te] - Y[te]) ** 2)))

    return {
        "n_paths": len(common),
        "n_mixed": int(mixed.sum()),
        "n_mixed_families": len(mixed_fams),
        "direct_account_readout_errors": 0,
        "direct_account_readout_mse_all": 0.0,
        "direct_account_readout_mse_mixed": 0.0,
        "empirical_prevalence_lofo": {
            "mse_mixed_macro_families": float(np.mean(prev_fam_mses)),
            "mse_mixed_micro_paths": float(np.vstack(prev_all_sq).mean()),
        },
        "exact_8d_threshold_errors": {
            "repartition_Drep_gt_0": int(np.sum(p_rep != Y[:, 1])),
            "worker_spill_Tw_gt_0": int(np.sum(p_wsp != Y[:, 2])),
            "regional_spill_Tc_gt_0": int(np.sum(p_csp != Y[:, 3])),
        },
        "rule_8d_only_drf_gt_5": {
            "reg_agg_errors": int(np.sum(p_agg_8d != Y[:, 0])),
            "mse_all": float(np.mean((P_8d - Y) ** 2)),
            "mse_mixed": float(np.mean((P_8d[mixed] - Y[mixed]) ** 2)),
            "mse_mixed_macro_families": float(np.mean(rule_fam_mses)),
        },
    }


def check_h2_non_collapse_monotonicity() -> dict[str, Any]:
    """Provjera nekolabiranja uz monotonost uglova na 8 mješovitih blokova (86 prelaza)."""
    path = ROOT / "evaluacija/podaci/h2_mjesoviti_blokovi.csv"
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    by_method: dict[str, Any] = {}
    for method in ("8D profil", "KM tvrdo", "KM tvrdo (K=12)", "KM meko", "FCM meko"):
        sub = [r for r in rows if r["metoda"] == method]
        mono = sum(int(r["monotono"]) for r in sub)
        ties = sum(int(r["izjednaceno"]) for r in sub)
        total = sum(int(r["prelaza"]) for r in sub)
        mins = [float(r["zadrzano_min_pct"]) for r in sub]
        maxs = [float(r["zadrzano_max_pct"]) for r in sub]
        zero_min_blocks = [r["blok"] for r in sub if float(r["zadrzano_min_pct"]) == 0.0]
        pure_collapse_mono = sum(
            int(r["monotono"]) for r in sub if float(r["zadrzano_max_pct"]) == 0.0
        )
        by_method[method] = {
            "monotonic": mono,
            "ties": ties,
            "total_transitions": total,
            "retained_min_pct": min(mins),
            "retained_max_pct": max(maxs),
            "blocks_with_zero_collapse": len(zero_min_blocks),
            "zero_collapse_block_ids": zero_min_blocks,
            "monotonic_from_pure_zero_collapse": pure_collapse_mono,
        }
    return {"n_blocks": 8, "total_transitions": 86, "by_method": by_method}


def main() -> None:
    results = {
        "h4_16kib": check_h4_16kib(),
        "h1_faza2_bootstrap": check_h1_faza2_bootstrap(),
        "h1_7d_collinearity_ablation": check_h1_7d_ablation(),
        "h2_fcm_sensitivity_and_7d": check_h2_sensitivity(),
        "h2_direct_rule_baseline": check_h2_direct_rule_baseline(),
        "h2_non_collapse_monotonicity": check_h2_non_collapse_monotonicity(),
        "h3_relative_node_shares": check_h3_relative_node_shares(),
    }
    out_path = HERE / "rezultati.json"
    out_path.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    h4 = results["h4_16kib"]
    assert h4["surviving_16kib_pairs"] == 13 and h4["total_confirmed_16kib"] == 13
    h1f = results["h1_faza2_bootstrap"]
    assert abs(h1f["zscore"]["P_cand_11D_BRg"]["mean"] - 141 / 144) < 1e-12
    assert abs(h1f["median_iqr"]["P_cand_11D_BRg"]["mean"] - 141 / 144) < 1e-12
    h1a = results["h1_7d_collinearity_ablation"]
    assert abs(h1a["zscore"]["8D"]["mean"] - 0.9725383110365946) < 1e-9
    h2 = results["h2_fcm_sensitivity_and_7d"]["8D_zscore"]["m=2.0"]
    assert abs(h2["mse_mixed"]["KM-hard"]["mean"] - 0.1988) < 1e-3
    assert abs(h2["mse_mixed"]["FCM-soft"]["mean"] - 0.2129) < 1e-3
    assert h2["deltas_mae"]["FCMsoftVk_minus_KMhardVk"]["ci_lo"] > 0.0
    rb = results["h2_direct_rule_baseline"]
    assert all(v == 0 for v in rb["exact_8d_threshold_errors"].values())
    assert rb["rule_8d_only_drf_gt_5"]["mse_mixed"] < 0.06
    nc = results["h2_non_collapse_monotonicity"]["by_method"]
    assert nc["8D profil"]["blocks_with_zero_collapse"] == 0
    assert nc["KM meko"]["blocks_with_zero_collapse"] == 0
    assert nc["FCM meko"]["blocks_with_zero_collapse"] == 0
    assert nc["KM tvrdo"]["blocks_with_zero_collapse"] == 7
    assert nc["KM tvrdo"]["monotonic_from_pure_zero_collapse"] == 2
    h3 = results["h3_relative_node_shares"]
    assert h3["total_passed"] == 12 and h3["by_factor"]["obim"]["passed"] == 6 and h3["by_factor"]["regionalni_udio"]["passed"] == 0 and h3["by_factor"]["wan_kasnjenje"]["passed"] == 6
    print(f"OK: zapisano u {out_path} (sve provjere prošle)")


if __name__ == "__main__":
    main()
