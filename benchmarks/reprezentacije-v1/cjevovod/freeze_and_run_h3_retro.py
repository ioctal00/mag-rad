#!/usr/bin/env python3
"""Stage 3 (Model Freeze) + Stage 4 (Retrospective H3 on D2_retro_*).

Strict protocol order:
  1. Fit final scaler, KM/FCM centers (K in {2,4,6,8,12,16}), and dominant-member semantic
     profiles q_k EXCLUSIVELY on D1_dev (20 semantic SQL families).
  2. Derive and lock H3 transfer thresholds/margins EXCLUSIVELY from D1_dev nested CV
     results (h2_offline_results.json) — NEVER looking at D2_retro_*!
  3. Write model_freeze.json + MODEL_FREEZE.sha256.
  4. Verify MODEL_FREEZE.sha256, then evaluate ZERO-REFIT on all 4 retrospective holdout sets:
       - D2_retro_param (regime_sig_blind — new parameter/filter levels of corpus families)
       - D2_retro_panel (h3_panel [incl. unseen H3b combination repartition_join!], mixture, diff_loc)
       - D2_retro_topo  (topology: r3w2s32 -> r3w6s32 [workers 2->6] & r4w2s32 [regions 3->4])
       - D2_retro_log   (logistika: 54 traces, 12 external business SQL families)
"""

from __future__ import annotations

import hashlib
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
    aggregate_state_paths,
    block_bootstrap_ci,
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
FREEZE_PATH = ROOT / "cjevovod" / "model_freeze.json"
FREEZE_SHA_PATH = ROOT / "cjevovod" / "MODEL_FREEZE.sha256"
K_GRID = (2, 4, 6, 8, 12, 16)
METHODS = ("KM-hard", "KM-soft", "FCM-hard", "FCM-soft")


def stage3_freeze_models(d1_records: list[dict[str, Any]]) -> dict[str, Any]:
    """Fit and freeze final D1_dev models + lock H3 numerical margins strictly from D1_dev CV."""
    h1_res = json.loads((OUT_DIR / "h1_offline_results.json").read_text(encoding="utf-8"))
    h2_res = json.loads((OUT_DIR / "h2_offline_results.json").read_text(encoding="utf-8"))

    # Select winning representation strictly per implementation_manifest §2.2
    inner_counts = Counter(h1_res["nested_inner_selection_counts"])
    winning_rep = inner_counts.most_common(1)[0][0]
    m_primary = 2.0

    # Lock H3 transfer margins strictly from D1_dev OOF CV (before opening D2_retro_*!)
    h2_key_map = {
        "P_core_8D": "H2_primary_P_core_8D_m2",
        "P_core_7D": "H2_ablation_P_core_7D_m2",
        "P_core_9D": "H2_ablation_P_core_9D_m2",
    }
    h2_key = h2_key_map.get(winning_rep, "H2_primary_P_core_8D_m2")
    h2_dev = h2_res[h2_key]
    prev_all = h2_dev["prevalence_baseline"]["brier_all_fam"]["mean"]
    prev_mix = h2_dev["prevalence_baseline"]["brier_mixed_fam"]["mean"]
    # Compact reference K=6 OOF Brier on D1_dev
    dev_k6 = {meth: h2_dev["by_K"]["6"]["methods"][meth]["brier_all_fam"]["mean"] for meth in METHODS}
    dev_k6_mix = {meth: h2_dev["by_K"]["6"]["methods"][meth]["brier_mixed_fam"]["mean"] for meth in METHODS}

    # Explicit dual H3 condition locked ONLY from D1_dev:
    #   (a) Absolute floor: Brier <= 0.60 * prevalence_baseline_brier (at least 40% reduction vs trivial prevalence)
    #   (b) Bounded degradation: Brier_transfer - Brier_D1_dev <= +0.080 (on known-regime H3a sets)
    h3_locked_margins = {
        "derived_exclusively_from": "D1_dev_nested_CV",
        "D1_dev_prevalence_brier_all": prev_all,
        "D1_dev_prevalence_brier_mixed": prev_mix,
        "D1_dev_K6_brier_all": dev_k6,
        "D1_dev_K6_brier_mixed": dev_k6_mix,
        "rule_a_max_brier_fraction_of_prevalence": 0.60,
        "rule_b_max_transfer_degradation_brier_H3a": 0.080,
        "rule_H3b_unseen_combination": "Compare against exact analytical convex-hull lower bound E_min(y; Q_train) and hard-vs-soft gap",
    }

    # Fit final models on ALL valid D1_dev state-paths (zero D2 data!)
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
        sc = FrozenScaler("median_iqr").fit(X)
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

    # Read protocol SHA-256 sums for full provenance chain
    proto_sha = (ROOT / "protokol" / "PROTOCOL_SHA256SUMS").read_text(encoding="utf-8").strip()
    freeze_doc = {
        "freeze_version": "v1.0-model-freeze",
        "protocol_sha256sums": proto_sha,
        "winning_representation": winning_rep,
        "m_primary": m_primary,
        "core_targets": list(CORE_TARGETS),
        "aux_targets": ["worker_join_present", "gac_agg_present"],
        "h3_locked_margins": h3_locked_margins,
        "models_by_rep": models_by_rep,
    }
    raw_bytes = (json.dumps(freeze_doc, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    FREEZE_PATH.write_bytes(raw_bytes)
    sha = hashlib.sha256(raw_bytes).hexdigest()
    FREEZE_SHA_PATH.write_text(f"{sha}  model_freeze.json\n", encoding="utf-8")
    print(f"FROZEN model_freeze.json (winning_rep={winning_rep}, sha256={sha[:16]}...)")
    return freeze_doc


def project_frozen(
    records: list[dict[str, Any]],
    freeze_doc: dict[str, Any],
    rep_name: str,
) -> dict[str, Any]:
    """Evaluate strictly frozen models (zero refit!) on a target record set."""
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
    if not valid:
        return {"n_state_paths": 0}

    X = np.asarray(X_list, dtype=float)
    Z = sc.transform(X)
    Y_core = np.asarray([[r[t] for t in CORE_TARGETS] for r in valid], dtype=float)
    d_c, d_a = 4, 2
    fams = [r["semantic_sql_family"] for r in valid]
    mixed_mask = np.sum(Y_core, axis=1) >= 2
    unseen_combo_mask = np.array([r["core_bits"] not in seen_combos for r in valid], dtype=bool)
    known_combo_mask = ~unseen_combo_mask

    prev_brier_all = float(np.mean((Y_core - train_prev[None, :]) ** 2))
    # Also test-set constant prevalence baseline (stronger reference!)
    local_prev = np.mean(Y_core, axis=0)
    local_prev_brier = float(np.mean((Y_core - local_prev[None, :]) ** 2))

    by_k: dict[str, Any] = {}
    for k in K_GRID:
        km_d = m_doc["by_K"][str(k)]["km"]
        fcm_d = m_doc["by_K"][str(k)]["fcm"]
        c_km = np.asarray(km_d["centers"], dtype=float)
        Q_km = np.asarray(km_d["Q_bundle"], dtype=float)
        c_fcm = np.asarray(fcm_d["centers"], dtype=float)
        Q_fcm = np.asarray(fcm_d["Q_bundle"], dtype=float)

        dom_km = hard_assign(Z, c_km)
        U_km = fcm_membership(Z, c_km, m=m_val)
        U_fcm = fcm_membership(Z, c_fcm, m=m_val)
        dom_fcm = np.argmax(U_fcm, axis=1)

        hats = {
            "KM-hard": Q_km[dom_km],
            "KM-soft": U_km @ Q_km,
            "FCM-hard": Q_fcm[dom_fcm],
            "FCM-soft": U_fcm @ Q_fcm,
        }

        meth_out = {}
        for meth, H in hats.items():
            yc_hat = H[:, :d_c]
            z_hat = H[:, d_c + d_a :]
            bs = np.mean((Y_core - yc_hat) ** 2, axis=1)
            ex = np.all((yc_hat >= 0.5).astype(int) == Y_core.astype(int), axis=1).astype(float)
            mae = np.mean(np.abs(Z - z_hat), axis=1)

            # Family-weighted summaries
            by_f = defaultdict(list)
            for i, f in enumerate(fams):
                by_f[f].append(i)
            fbs_all = {f: float(np.mean(bs[idxs])) for f, idxs in by_f.items()}
            fbs_mix = {f: float(np.mean(bs[np.array(idxs)[mixed_mask[idxs]]])) for f, idxs in by_f.items() if np.any(mixed_mask[idxs])}
            fmae = {f: float(np.mean(mae[idxs])) for f, idxs in by_f.items()}
            fex = {f: float(np.mean(ex[idxs])) for f, idxs in by_f.items()}

            meth_out[meth] = {
                "brier_all_fam": block_bootstrap_ci(fbs_all),
                "brier_mixed_fam": block_bootstrap_ci(fbs_mix),
                "exact_match_all_fam": block_bootstrap_ci(fex),
                "mae_profile_fam": block_bootstrap_ci(fmae),
                "unweighted_brier_all": float(np.mean(bs)),
                "unweighted_brier_known_combos": float(np.mean(bs[known_combo_mask])) if np.any(known_combo_mask) else None,
                "unweighted_brier_unseen_combos": float(np.mean(bs[unseen_combo_mask])) if np.any(unseen_combo_mask) else None,
                "per_target_brier": {CORE_TARGETS[j]: float(np.mean((Y_core[:, j] - yc_hat[:, j]) ** 2)) for j in range(4)},
            }

        # Analytical lower bound on unseen combinations present in this set!
        unseen_bounds = {}
        if np.any(unseen_combo_mask):
            for bits in sorted({valid[i]["core_bits"] for i in range(len(valid)) if unseen_combo_mask[i]}):
                yv = np.asarray(bits, dtype=float)
                em_km, _, _ = convex_hull_brier_lower_bound(yv, Q_km[:, :d_c])
                em_fcm, _, _ = convex_hull_brier_lower_bound(yv, Q_fcm[:, :d_c])
                sub_i = np.array([i for i in range(len(valid)) if valid[i]["core_bits"] == bits], dtype=int)
                unseen_bounds[str(bits)] = {
                    "n_state_paths": int(len(sub_i)),
                    "E_min_KM": em_km,
                    "E_min_FCM": em_fcm,
                    "actual_brier": {
                        meth: float(np.mean((Y_core[sub_i] - hats[meth][sub_i, :d_c]) ** 2))
                        for meth in METHODS
                    },
                }

        by_k[str(k)] = {"methods": meth_out, "unseen_combo_bounds": unseen_bounds}

    return {
        "n_state_paths": len(valid),
        "n_semantic_families": len(set(fams)),
        "n_mixed": int(np.sum(mixed_mask)),
        "n_known_combo_paths": int(np.sum(known_combo_mask)),
        "n_unseen_combo_paths": int(np.sum(unseen_combo_mask)),
        "unseen_combos": [list(c) for c in sorted({valid[i]["core_bits"] for i in range(len(valid)) if unseen_combo_mask[i]})],
        "train_prevalence_brier_all": prev_brier_all,
        "local_prevalence_brier_all": local_prev_brier,
        "by_K": by_k,
    }


def evaluate_topology_invariance(
    topo_records: list[dict[str, Any]],
    freeze_doc: dict[str, Any],
    rep_name: str,
) -> dict[str, Any]:
    """Empirical test of topological invariance: r3w2s32 -> r3w6s32 (workers 2->6) and r3w2s32 -> r4w2s32 (regions 3->4)."""
    m_doc = freeze_doc["models_by_rep"][rep_name]
    sc = FrozenScaler.from_dict(m_doc["scaler"])
    m_val = float(freeze_doc["m_primary"])
    c_km6 = np.asarray(m_doc["by_K"]["6"]["km"]["centers"], dtype=float)
    c_fcm6 = np.asarray(m_doc["by_K"]["6"]["fcm"]["centers"], dtype=float)

    # Index topology state-paths by (cell_id, execution_scenario, region, branch_ordinal)
    by_cell: dict[tuple[str, str, str, int], dict[str, Any]] = {}
    for r in topo_records:
        # state_id is "r3w2s32/01-fdw-fetch-small"
        parts = r["state_id"].split("/", 1)
        if len(parts) != 2:
            continue
        cell, scen = parts
        by_cell[(cell, scen, r["region"], r["branch_ordinal"])] = r

    transitions = {}
    for label, c_from, c_to in (
        ("workers_2_to_6", "r3w2s32", "r3w6s32"),
        ("regions_3_to_4_shared", "r3w2s32", "r4w2s32"),
    ):
        # Match on common (scen, region, branch_ordinal)
        from_keys = {(scn, reg, bo) for (cl, scn, reg, bo) in by_cell if cl == c_from}
        to_keys = {(scn, reg, bo) for (cl, scn, reg, bo) in by_cell if cl == c_to}
        common = sorted(from_keys & to_keys)
        same_s_dists, diff_s_dists = [], []
        coord_abs_diffs: dict[str, list[float]] = defaultdict(list)
        km_agree, fcm_agree, fcm_tvds = [], [], []
        coord_names = ["DRF", "Tw_over_W", "Tw_max_over_W", "Tc_over_W", "ISF_W", "fdw_visit_cap", "fdw_local_rej", "D_rep_over_W", "B_over_W"]

        for scn, reg, bo in common:
            ra = by_cell[c_from, scn, reg, bo]
            rb = by_cell[c_to, scn, reg, bo]
            va = extract_feature_vector(ra, rep_name)
            vb = extract_feature_vector(rb, rep_name)
            if va is None or vb is None:
                continue
            za = sc.transform(np.asarray([va], dtype=float))[0]
            zb = sc.transform(np.asarray([vb], dtype=float))[0]
            d = float(np.linalg.norm(za - zb))
            if ra["core_bits"] == rb["core_bits"]:
                same_s_dists.append(d)
                for j, cn in enumerate(coord_names[: len(va)]):
                    coord_abs_diffs[cn].append(abs(za[j] - zb[j]))
                ka, kb = int(hard_assign(za[None, :], c_km6)[0]), int(hard_assign(zb[None, :], c_km6)[0])
                ua, ub = fcm_membership(za[None, :], c_fcm6, m=m_val)[0], fcm_membership(zb[None, :], c_fcm6, m=m_val)[0]
                km_agree.append(int(ka == kb))
                fcm_agree.append(int(int(np.argmax(ua)) == int(np.argmax(ub))))
                fcm_tvds.append(0.5 * float(np.sum(np.abs(ua - ub))))
            else:
                diff_s_dists.append(d)

        transitions[label] = {
            "n_matched_shared_paths": len(same_s_dists) + len(diff_s_dists),
            "n_same_struct": len(same_s_dists),
            "n_diff_struct": len(diff_s_dists),
            "median_z_dist_same_struct": float(np.median(same_s_dists)) if same_s_dists else None,
            "p90_z_dist_same_struct": float(np.percentile(same_s_dists, 90)) if same_s_dists else None,
            "median_z_dist_diff_struct": float(np.median(diff_s_dists)) if diff_s_dists else None,
            "K6_KM_cluster_agreement_same_struct": float(np.mean(km_agree)) if km_agree else None,
            "K6_FCM_cluster_agreement_same_struct": float(np.mean(fcm_agree)) if fcm_agree else None,
            "K6_FCM_median_TVD_same_struct": float(np.median(fcm_tvds)) if fcm_tvds else None,
            "per_coord_median_abs_z_shift_same_struct": {
                cn: float(np.median(vs)) for cn, vs in coord_abs_diffs.items()
            },
        }
    return transitions


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    exec_rows, path_rows, _ = load_inventory()
    all_records = aggregate_state_paths(exec_rows, path_rows)
    d1_records = [r for r in all_records if r["campaign_id"] in D1_DEV_CAMPAIGNS]

    # STAGE 3: Model Freeze strictly on D1_dev
    freeze_doc = stage3_freeze_models(d1_records)

    # Verify frozen SHA-256 before loading for Stage 4!
    expected_sha = FREEZE_SHA_PATH.read_text(encoding="utf-8").split()[0]
    actual_sha = hashlib.sha256(FREEZE_PATH.read_bytes()).hexdigest()
    assert expected_sha == actual_sha, "MODEL_FREEZE SHA-256 MISMATCH!"
    loaded_freeze = json.loads(FREEZE_PATH.read_text(encoding="utf-8"))
    win_rep = loaded_freeze["winning_representation"]

    # STAGE 4: Retrospective H3 zero-refit evaluation on all D2_retro_* sets
    sets = {
        "D2_retro_param_regime_sig_blind": [r for r in all_records if r["campaign_id"] == "regime_sig_blind"],
        "D2_retro_panel_h3_panel": [r for r in all_records if r["campaign_id"] == "h3_panel"],
        "D2_retro_panel_mixture": [r for r in all_records if r["campaign_id"] == "mixture"],
        "D2_retro_panel_diff_loc": [r for r in all_records if r["campaign_id"] == "diff_loc"],
        "D2_retro_topo_all": [r for r in all_records if r["campaign_id"] == "topology"],
        "D2_retro_topo_r3w2": [r for r in all_records if r["campaign_id"] == "topology" and r["topology_id"] == "r3w2s32"],
        "D2_retro_topo_r3w6": [r for r in all_records if r["campaign_id"] == "topology" and r["topology_id"] == "r3w6s32"],
        "D2_retro_topo_r4w2": [r for r in all_records if r["campaign_id"] == "topology" and r["topology_id"] == "r4w2s32"],
        "D2_retro_log_logistika": [r for r in all_records if r["campaign_id"] == "logistika"],
    }

    h3_out: dict[str, Any] = {
        "model_freeze_sha256": actual_sha,
        "winning_rep": win_rep,
        "h3_locked_margins": loaded_freeze["h3_locked_margins"],
        "sets": {},
        "topology_invariance": evaluate_topology_invariance(sets["D2_retro_topo_all"], loaded_freeze, win_rep),
    }
    for sname, srec in sets.items():
        h3_out["sets"][sname] = project_frozen(srec, loaded_freeze, win_rep)

    (OUT_DIR / "h3_retro_results.json").write_text(json.dumps(h3_out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(f"\n=== STAGE 4: RETROSPECTIVE H3 ZERO-REFIT (K=6, rep={win_rep}) ===")
    for sname, sres in h3_out["sets"].items():
        if sres["n_state_paths"] == 0:
            continue
        k6 = sres["by_K"]["6"]["methods"]
        print(
            f"  {sname:32s} | sp={sres['n_state_paths']:3d} fam={sres['n_semantic_families']:2d} mix={sres['n_mixed']:2d} uns={sres['n_unseen_combo_paths']:2d} | "
            f"prev={sres['train_prevalence_brier_all']:.4f} | "
            f"BS(KMh/KMs/FCMh/FCMs)={k6['KM-hard']['brier_all_fam']['mean']:.4f}/{k6['KM-soft']['brier_all_fam']['mean']:.4f}/"
            f"{k6['FCM-hard']['brier_all_fam']['mean']:.4f}/{k6['FCM-soft']['brier_all_fam']['mean']:.4f}"
        )
        if sres["by_K"]["6"]["unseen_combo_bounds"]:
            for cb, ub in sres["by_K"]["6"]["unseen_combo_bounds"].items():
                print(
                    f"      UNSEEN COMBO {cb} (n={ub['n_state_paths']}): E_min(KM/FCM)={ub['E_min_KM']:.4f}/{ub['E_min_FCM']:.4f} | "
                    f"actual KMh={ub['actual_brier']['KM-hard']:.4f} KMs={ub['actual_brier']['KM-soft']:.4f} "
                    f"FCMh={ub['actual_brier']['FCM-hard']:.4f} FCMs={ub['actual_brier']['FCM-soft']:.4f}"
                )

    print("\n=== TOPOLOGICAL INVARIANCE (EMPIRICAL: r3w2 -> r3w6 & r3w2 -> r4w2) ===")
    for tname, td in h3_out["topology_invariance"].items():
        print(
            f"  {tname:24s} | same_S={td['n_same_struct']:2d} diff_S={td['n_diff_struct']:2d} | "
            f"med_z(same/diff)={td['median_z_dist_same_struct']:.3f}/{(td['median_z_dist_diff_struct'] or 0):.3f} | "
            f"K6 agree(KM/FCM)={td['K6_KM_cluster_agreement_same_struct']:.3f}/{td['K6_FCM_cluster_agreement_same_struct']:.3f} | "
            f"med_TVD={td['K6_FCM_median_TVD_same_struct']:.4f}"
        )


if __name__ == "__main__":
    main()
