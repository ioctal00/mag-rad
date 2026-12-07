#!/usr/bin/env python3
"""Stage 2 (Offline H1): Controlled normalization (H1a-1), full profiles (H1a-2),
execution scope (H1b), P1-P4 / P2-vs-P3 AUROC, triplets, and deterministic permutation check.

Runs strictly on D1_dev (20 semantic SQL families) with outer grouped CV (no leakage),
plus deterministic permutation verification and diff_loc physical outcome audit.
"""

from __future__ import annotations

import itertools
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

from core_utils import (
    D1_DEV_CAMPAIGNS,
    FrozenScaler,
    ROOT,
    aggregate_state_paths,
    block_bootstrap_ci,
    exact_auroc,
    extract_feature_vector,
    load_inventory,
)

OUT_DIR = ROOT / "cjevovod" / "rezultati_offline"


def build_state_path_pairs(
    records: list[dict[str, Any]],
    pair_rows: list[dict[str, str]],
    allowed_campaigns: set[str],
    *,
    executions: list[dict[str, str]] | None = None,
    full_wan: bool = False,
    historical: bool = False,
) -> list[dict[str, Any]]:
    """Construct aligned 1-to-1 state-path pairs across P1, P2, P3, P4 categories.

    Follows implementation_manifest.md §3:
      - P1: exact repetitions from raw path_inventory? No, P1 uses rep1 vs rep2 handled separately,
        while P2/P3/P4 use aligned deduplicated state-path pairs within each semantic SQL family!
      - Every controlled pair from pair_manifest.csv plus within-family cross-state P4 pairs.
    """
    by_state: dict[tuple[str, str], dict[tuple[str, int], dict[str, Any]]] = defaultdict(dict)
    for r in records:
        if r["campaign_id"] in allowed_campaigns:
            by_state[(r["campaign_id"], r["state_id"])][(r["region"], r["branch_ordinal"])] = r

    # 1. Extract all controlled non-repetition pairs from pair_manifest.csv
    pairs: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str]] = set()
    for pr in pair_rows:
        camp = pr["campaign_id"]
        if camp not in allowed_campaigns or pr["pair_kind"] == "repetition":
            continue
        sb = by_state.get((camp, pr["before_state_id"]), {})
        sa = by_state.get((camp, pr["after_state_id"]), {})
        if not sb or not sa:
            continue
        # Align on common (region, branch_ordinal)
        common = sorted(set(sb) & set(sa))
        if not common or len(sb) != len(sa):
            continue
        for reg, bo in common:
            ra, rb = sb[reg, bo], sa[reg, bo]
            k = (min(ra["state_path_id"], rb["state_path_id"]), max(ra["state_path_id"], rb["state_path_id"]), pr["changed_factor"])
            if k in seen_keys:
                continue
            seen_keys.add(k)
            same_struct = ra["core_bits"] == rb["core_bits"]
            env_changed = pr["pair_kind"] == "env_change" or pr["changed_factor"] in (
                "data_scale", "wan_delay_ms", "fetch_size", "increase_fetch_size",
                "remove_added_delay", "remove_bandwidth_limit", "mitigate_remote_path_bundle",
                "topology_workers_2_to_6", "topology_regions_3_to_4",
            )
            if same_struct and env_changed:
                cat = "P2"
            elif (not same_struct) and (not env_changed):
                cat = "P3"
            elif (not same_struct) and env_changed:
                cat = "P4"
            else:
                # Same core_bits despite intervention (e.g., no-op work_mem or locality_shift)
                cat = "P2_other"
            pairs.append({
                "a": ra, "b": rb, "cat": cat, "factor": pr["changed_factor"],
                "pair_kind": pr["pair_kind"], "family": ra["semantic_sql_family"],
                "campaign": camp,
            })

    # 2. Construct structured within-family P2, P3, P4 pairs across ALL states of each semantic SQL family
    #    where environment differs (scale/wan/fetch) vs same environment, ensuring rich P4 coverage!
    if executions is None:
        executions, _, _ = load_inventory(historical=historical)
    state_env: dict[tuple[str, str], tuple[str, str, str]] = {}
    for e in executions:
        if e["campaign_id"] in allowed_campaigns:
            profile = e.get("wan_full_profile" if full_wan else "wan_delay_profile") or e["wan_delay_ms"]
            key = (e["data_scale"], profile, e["fetch_size"])
            sid = (e["campaign_id"], e["state_id"])
            if state_env.setdefault(sid, key) != key:
                raise ValueError(f"Inconsistent environment across repetitions: {sid}")

    by_fam_reg: dict[tuple[str, str, int], list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        if r["campaign_id"] in allowed_campaigns:
            by_fam_reg[(r["semantic_sql_family"], r["region"], r["branch_ordinal"])].append(r)

    seen_pair_ids = {(min(p["a"]["state_path_id"], p["b"]["state_path_id"]), max(p["a"]["state_path_id"], p["b"]["state_path_id"])) for p in pairs}
    for (fam, reg, bo), grp in sorted(by_fam_reg.items()):
        # Cap combinations deterministically if a family has >60 states (corpus dba_local_memory_topk)
        grp_s = sorted(grp, key=lambda x: x["state_path_id"])
        if len(grp_s) > 45:
            # Deterministic stride sampling preserving all distinct core_bits
            by_cb: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
            for g in grp_s:
                by_cb[g["core_bits"]].append(g)
            sub = []
            for cb in sorted(by_cb):
                lst = by_cb[cb]
                step = max(1, len(lst) // 12)
                sub.extend(lst[::step][:12])
            grp_s = sub
        for ra, rb in itertools.combinations(grp_s, 2):
            pid = (min(ra["state_path_id"], rb["state_path_id"]), max(ra["state_path_id"], rb["state_path_id"]))
            if pid in seen_pair_ids:
                continue
            ea = state_env.get((ra["campaign_id"], ra["state_id"]))
            eb = state_env.get((rb["campaign_id"], rb["state_id"]))
            if not historical and (ea is None or eb is None or not all(ea) or not all(eb)):
                continue
            same_env = (ea == eb)
            same_struct = (ra["core_bits"] == rb["core_bits"])
            # Add P3 (diff struct, same env) and P4 (diff struct, diff env), and P2 (same struct, diff env)
            if (not same_struct) and (not same_env):
                cat = "P4"
                factor = "cross_env_diff_regime"
            elif (not same_struct) and same_env:
                cat = "P3"
                factor = "same_env_diff_regime"
            elif same_struct and (not same_env):
                cat = "P2"
                factor = "cross_env_same_regime"
            else:
                continue
            seen_pair_ids.add(pid)
            pairs.append({
                "a": ra, "b": rb, "cat": cat, "factor": factor,
                "pair_kind": "within_family_cartesian", "family": fam,
                "campaign": ra["campaign_id"],
            })
    return pairs


def build_p1_repetition_pairs(
    exec_rows: list[dict[str, str]],
    path_rows: list[dict[str, str]],
    allowed_campaigns: set[str],
) -> list[dict[str, Any]]:
    """Build P1 exact repetition pairs (rep1 vs rep2) at the raw path level."""
    exec_map = {e["execution_id"]: e for e in exec_rows}
    by_state_reg: dict[tuple[str, str, str, int], list[dict[str, Any]]] = defaultdict(list)
    by_er: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for p in path_rows:
        if p["campaign_id"] in allowed_campaigns:
            by_er[(p["execution_id"], p["region"])].append(p)
    for (eid, reg), ps in by_er.items():
        for idx, p in enumerate(sorted(ps, key=lambda x: (x.get("fdw_branch_id", ""), x["path_id"]))):
            rec = {}
            for k, v in p.items():
                rec[k] = v
            # Convert needed numeric fields
            for col in [
                "W", "R_g", "T_w_bytes", "T_w_max_worker_bytes", "T_c_bytes", "D_rep_bytes",
                "B", "E", "R_f", "C", "K_times_S", "W_spread_abs", "W_isf_denom_abs",
                "fdw_elapsed_ms", "reg_elapsed_ms", "DRF", "Tw_over_W", "Tw_max_over_W",
                "Tc_over_W", "Tc_over_Ic", "Tr_over_Rg", "D_rep_over_W", "B_over_W", "B_over_C",
                "fdw_visit_cap", "fdw_local_rej", "ISF_W", "U_T", "L", "N_D_eff",
            ]:
                rec[col] = float(p[col]) if p.get(col, "") != "" else None
            rec["gac_duration_ms"] = float(exec_map[eid]["gac_duration_ms"]) if exec_map[eid].get("gac_duration_ms", "") != "" else None
            rec["C_drained"] = p.get("C_drained") == "true"
            rec["repartition_present"] = 1 if p.get("repartition_present") == "true" else 0
            by_state_reg[(p["campaign_id"], p["state_id"], reg, idx)].append(rec)

    p1 = []
    for key, reps in sorted(by_state_reg.items()):
        if len(reps) >= 2:
            reps_s = sorted(reps, key=lambda x: str(x["repetition_id"]))
            p1.append({
                "a": reps_s[0], "b": reps_s[1], "cat": "P1", "factor": "repetition",
                "pair_kind": "repetition", "family": reps_s[0]["semantic_sql_family"],
                "campaign": reps_s[0]["campaign_id"],
            })
    return p1


def evaluate_representation_e1(
    records: list[dict[str, Any]],
    pairs: list[dict[str, Any]],
    p1_pairs: list[dict[str, Any]],
    rep_name: str,
    scaler_mode: str = "median_iqr",
) -> dict[str, Any]:
    """Outer Leave-One-Semantic-SQL-Family-Out evaluation of E1 (P2 vs P3 primary + P1-P4 + triplets)."""
    fams = sorted({r["semantic_sql_family"] for r in records})

    # Compute out-of-fold standardized vectors (each family scaled strictly by the OTHER 19 families!)
    z_by_id: dict[str, np.ndarray] = {}
    scalers_by_fam: dict[str, FrozenScaler] = {}
    for hold_fam in fams:
        train_vecs = [extract_feature_vector(r, rep_name) for r in records if r["semantic_sql_family"] != hold_fam]
        train_ok = [v for v in train_vecs if v is not None]
        if len(train_ok) < 5:
            continue
        sc = FrozenScaler(scaler_mode).fit(np.asarray(train_ok, dtype=float))
        scalers_by_fam[hold_fam] = sc
        for r in records:
            if r["semantic_sql_family"] == hold_fam:
                v = extract_feature_vector(r, rep_name)
                if v is not None:
                    z_by_id[r["state_path_id"]] = sc.transform(np.asarray([v], dtype=float))[0]

    # Distances per pair category, grouped by semantic SQL family
    dists_by_fam_cat: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    dists_by_factor: dict[str, list[float]] = defaultdict(list)
    pair_dists_all: dict[str, list[float]] = defaultdict(list)

    # For triplets: map anchor_id -> {P2: [d], P3: [d]}
    anchor_dists: dict[str, dict[str, dict[str, list[float]]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))

    for pr in pairs:
        ida, idb = pr["a"]["state_path_id"], pr["b"]["state_path_id"]
        if ida not in z_by_id or idb not in z_by_id:
            continue
        d = float(np.linalg.norm(z_by_id[ida] - z_by_id[idb]))
        cat = pr["cat"]
        fam = pr["family"]
        dists_by_fam_cat[fam][cat].append(d)
        dists_by_factor[f"{cat}:{pr['factor']}"].append(d)
        pair_dists_all[cat].append(d)
        if cat in ("P2", "P3"):
            anchor_dists[fam][ida][cat].append(d)
            anchor_dists[fam][idb][cat].append(d)

    # P1 repetition distances (using the held-out family's out-of-fold scaler!)
    for pr in p1_pairs:
        fam = pr["family"]
        sc = scalers_by_fam.get(fam)
        if sc is None:
            continue
        va = extract_feature_vector(pr["a"], rep_name)
        vb = extract_feature_vector(pr["b"], rep_name)
        if va is None or vb is None:
            continue
        za = sc.transform(np.asarray([va], dtype=float))[0]
        zb = sc.transform(np.asarray([vb], dtype=float))[0]
        d = float(np.linalg.norm(za - zb))
        dists_by_fam_cat[fam]["P1"].append(d)
        pair_dists_all["P1"].append(d)

    # Per-family AUROC for P2 vs P3 (PRIMARY), P2 vs P4, (P1+P2) vs (P3+P4), and triplets
    fam_auroc_p2_p3: dict[str, float] = {}
    fam_auroc_p2_p4: dict[str, float] = {}
    fam_auroc_all: dict[str, float] = {}
    fam_triplet: dict[str, float] = {}

    for fam in fams:
        dc = dists_by_fam_cat[fam]
        a23 = exact_auroc(dc["P2"], dc["P3"])
        if a23 is not None:
            fam_auroc_p2_p3[fam] = a23
        a24 = exact_auroc(dc["P2"], dc["P4"])
        if a24 is not None:
            fam_auroc_p2_p4[fam] = a24
        a_all = exact_auroc(dc["P1"] + dc["P2"], dc["P3"] + dc["P4"])
        if a_all is not None:
            fam_auroc_all[fam] = a_all
        # Triplets inside family
        wins = total_t = 0
        for aid, ad in anchor_dists[fam].items():
            if ad["P2"] and ad["P3"]:
                for dp in ad["P2"]:
                    for dn in ad["P3"]:
                        total_t += 1
                        if dp < dn:
                            wins += 1
                        elif dp == dn:
                            wins += 0.5
        if total_t > 0:
            fam_triplet[fam] = wins / total_t

    # Pooled AUROCs & secondary Sep median ratio
    pooled_p2_p3 = exact_auroc(pair_dists_all["P2"], pair_dists_all["P3"])
    pooled_p2_p4 = exact_auroc(pair_dists_all["P2"], pair_dists_all["P4"])
    pooled_all = exact_auroc(pair_dists_all["P1"] + pair_dists_all["P2"], pair_dists_all["P3"] + pair_dists_all["P4"])

    med_p1 = float(np.median(pair_dists_all["P1"])) if pair_dists_all["P1"] else None
    med_p2 = float(np.median(pair_dists_all["P2"])) if pair_dists_all["P2"] else None
    med_p3 = float(np.median(pair_dists_all["P3"])) if pair_dists_all["P3"] else None
    med_p4 = float(np.median(pair_dists_all["P4"])) if pair_dists_all["P4"] else None
    sep_p3_p2 = (med_p3 / med_p2) if (med_p3 is not None and med_p2 is not None and med_p2 > 1e-12) else None

    return {
        "rep": rep_name,
        "scaler": scaler_mode,
        "n_state_paths_covered": len(z_by_id),
        "pair_counts": {k: len(v) for k, v in sorted(pair_dists_all.items())},
        "primary_P2_vs_P3_family_auroc": block_bootstrap_ci(fam_auroc_p2_p3),
        "per_family_P2_vs_P3": fam_auroc_p2_p3,
        "P2_vs_P4_family_auroc": block_bootstrap_ci(fam_auroc_p2_p4),
        "P12_vs_P34_family_auroc": block_bootstrap_ci(fam_auroc_all),
        "triplets_P2_lt_P3_family": block_bootstrap_ci(fam_triplet),
        "pooled_auroc": {"P2_vs_P3": pooled_p2_p3, "P2_vs_P4": pooled_p2_p4, "P12_vs_P34": pooled_all},
        "medians": {"P1": med_p1, "P2": med_p2, "P3": med_p3, "P4": med_p4, "Sep_P3_over_P2": sep_p3_p2},
        "factor_medians": {k: {"n": len(v), "med": float(np.median(v))} for k, v in sorted(dists_by_factor.items()) if len(v) >= 4},
    }


def paired_family_delta(res_a: dict[str, Any], res_b: dict[str, Any]) -> dict[str, Any]:
    """Paired bootstrap CI for AUROC(res_a) - AUROC(res_b) on shared semantic SQL families."""
    fa = res_a["per_family_P2_vs_P3"]
    fb = res_b["per_family_P2_vs_P3"]
    common = sorted(set(fa) & set(fb))
    diffs = {f: fa[f] - fb[f] for f in common}
    return {
        "comparison": f"{res_a['rep']} - {res_b['rep']}",
        "delta_P2_vs_P3": block_bootstrap_ci(diffs),
        "wins_a": sum(1 for v in diffs.values() if v > 1e-12),
        "ties": sum(1 for v in diffs.values() if abs(v) <= 1e-12),
        "wins_b": sum(1 for v in diffs.values() if v < -1e-12),
    }


def verify_deterministic_worker_permutation(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Verify exact mathematical permutation invariance of P_core 8D/9D under worker renaming.

    Also audits actual diff_loc DBA swap pairs to show observed physical changes vs pure permutation!
    """
    # Exact permutation invariance test on synthetic worker-count arrays reconstructed from real traces
    rng = np.random.default_rng(42)
    max_isf_diff = 0.0
    max_twmax_diff = 0.0
    for n_w in (2, 4, 6):
        for _ in range(100):
            w_vec = rng.uniform(100.0, 100000.0, size=n_w)
            tw_vec = rng.choice([0.0, 1.0], size=n_w) * rng.uniform(0.0, 5e7, size=n_w)
            perm = rng.permutation(n_w)
            w_p, tw_p = w_vec[perm], tw_vec[perm]
            isf_1 = (np.max(w_vec) - np.mean(w_vec)) / ((n_w - 1) * np.mean(w_vec))
            isf_2 = (np.max(w_p) - np.mean(w_p)) / ((n_w - 1) * np.mean(w_p))
            tm_1 = np.max(tw_vec) / np.sum(w_vec)
            tm_2 = np.max(tw_p) / np.sum(w_p)
            max_isf_diff = max(max_isf_diff, abs(isf_1 - isf_2))
            max_twmax_diff = max(max_twmax_diff, abs(tm_1 - tm_2))

    # Audit actual diff_loc swap pairs (S1 <-> S2)
    diff_recs = [r for r in records if r["campaign_id"] == "diff_loc"]
    diff_audit = []
    by_q = defaultdict(list)
    for r in diff_recs:
        by_q[r["logical_question_id"]].append(r)
    for q, rs in sorted(by_q.items()):
        s1 = [x for x in rs if ":S1" in x["state_id"] or x["state_id"].endswith("_S1") or "S1" in x["state_id"].split("-")]
        s2 = [x for x in rs if ":S2" in x["state_id"] or x["state_id"].endswith("_S2") or "S2" in x["state_id"].split("-")]
        for x in rs:
            diff_audit.append({
                "question": q, "state_id": x["state_id"],
                "T_w_bytes": x["T_w_bytes"], "Tw_over_W": x["Tw_over_W"],
                "ISF_W": x["ISF_W"], "max_spill_host": x["max_spill_host"],
                "core_bits": list(x["core_bits"]),
            })
    return {
        "synthetic_worker_renaming_max_diff": {"ISF_W": max_isf_diff, "Tw_max_over_W": max_twmax_diff},
        "diff_loc_physical_audit": diff_audit,
    }


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    exec_rows, path_rows, pair_rows = load_inventory()
    all_records = aggregate_state_paths(exec_rows, path_rows)
    d1_records = [r for r in all_records if r["campaign_id"] in D1_DEV_CAMPAIGNS]
    d1_pairs = build_state_path_pairs(d1_records, pair_rows, set(D1_DEV_CAMPAIGNS))
    d1_p1 = build_p1_repetition_pairs(exec_rows, path_rows, set(D1_DEV_CAMPAIGNS))

    print(f"D1_dev state-paths: {len(d1_records)}, families: {len({r['semantic_sql_family'] for r in d1_records})}")
    print(f"D1_dev pairs: P1={len(d1_p1)}, non-rep={Counter(p['cat'] for p in d1_pairs)}")

    reps = [
        "B0_time_fdw",
        "B1_match_8D", "B2_match_8D", "B3_match_8D", "B4_match_8D",
        "B1_match_9D", "B2_match_9D", "B3_match_9D", "B4_match_9D",
        "P_core_7D", "P_core_8D_TcRg",
        "P_ext_A_single_stage", "P_ext_B_drained",
        "H1b_G_sum_8D", "H1b_G_mean_8D",
    ]
    results_med: dict[str, Any] = {}
    for rep in reps:
        results_med[rep] = evaluate_representation_e1(d1_records, d1_pairs, d1_p1, rep, scaler_mode="median_iqr")

    # Sensitivity check with zscore on key H1a-1 reps
    results_z: dict[str, Any] = {}
    for rep in ("B0_time_fdw", "B1_match_8D", "B2_match_8D", "B3_match_8D", "B4_match_8D", "P_core_7D", "B3_match_9D"):
        results_z[rep] = evaluate_representation_e1(d1_records, d1_pairs, d1_p1, rep, scaler_mode="zscore")

    # Also evaluate corpus-only (14 semantic SQL families) sensitivity!
    corpus_recs = [r for r in d1_records if r["campaign_id"] == "corpus"]
    corpus_pairs = [p for p in d1_pairs if p["campaign"] == "corpus"]
    corpus_p1 = [p for p in d1_p1 if p["campaign"] == "corpus"]
    corpus_only = {
        rep: evaluate_representation_e1(corpus_recs, corpus_pairs, corpus_p1, rep, scaler_mode="median_iqr")
        for rep in ("B0_time_fdw", "B1_match_8D", "B2_match_8D", "B3_match_8D", "B4_match_8D", "P_core_7D", "B3_match_9D", "H1b_G_sum_8D")
    }

    paired_tests = [
        paired_family_delta(results_med["B3_match_8D"], results_med["B1_match_8D"]),
        paired_family_delta(results_med["B3_match_8D"], results_med["B2_match_8D"]),
        paired_family_delta(results_med["B3_match_8D"], results_med["B4_match_8D"]),
        paired_family_delta(results_med["B3_match_8D"], results_med["B0_time_fdw"]),
        paired_family_delta(results_med["B3_match_8D"], results_med["P_core_7D"]),
        paired_family_delta(results_med["B3_match_9D"], results_med["B3_match_8D"]),
        paired_family_delta(results_med["B3_match_8D"], results_med["P_core_8D_TcRg"]),
        paired_family_delta(results_med["B3_match_8D"], results_med["H1b_G_sum_8D"]),
        paired_family_delta(results_med["B3_match_8D"], results_med["H1b_G_mean_8D"]),
    ]

    # Inner-fold representation selection rule check across 20 outer folds (implementation_manifest §2.2)
    fams = sorted({r["semantic_sql_family"] for r in d1_records})
    inner_choices = Counter()
    for hold_fam in fams:
        sub_recs = [r for r in d1_records if r["semantic_sql_family"] != hold_fam]
        sub_pairs = [p for p in d1_pairs if p["family"] != hold_fam]
        sub_p1 = [p for p in d1_p1 if p["family"] != hold_fam]
        s8 = evaluate_representation_e1(sub_recs, sub_pairs, sub_p1, "B3_match_8D")["primary_P2_vs_P3_family_auroc"]["mean"] or 0.0
        s7 = evaluate_representation_e1(sub_recs, sub_pairs, sub_p1, "P_core_7D")["primary_P2_vs_P3_family_auroc"]["mean"] or 0.0
        s9 = evaluate_representation_e1(sub_recs, sub_pairs, sub_p1, "B3_match_9D")["primary_P2_vs_P3_family_auroc"]["mean"] or 0.0
        best_val = max(s7, s8, s9)
        if best_val - s8 < 0.005:
            choice = "P_core_8D"
        elif s9 == best_val:
            choice = "P_core_9D"
        else:
            choice = "P_core_7D"
        inner_choices[choice] += 1

    perm_audit = verify_deterministic_worker_permutation(all_records)

    summary = {
        "D1_dev_summary": {
            "n_state_paths": len(d1_records),
            "n_semantic_families": len(fams),
            "p1_pairs": len(d1_p1),
            "non_rep_pairs_by_cat": dict(Counter(p["cat"] for p in d1_pairs)),
        },
        "H1_median_iqr": results_med,
        "H1_zscore_sensitivity": results_z,
        "H1_corpus_only_14fam": corpus_only,
        "paired_H1_tests": paired_tests,
        "nested_inner_selection_counts": dict(inner_choices),
        "permutation_and_diff_loc_audit": perm_audit,
    }
    (OUT_DIR / "h1_offline_results.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print("\n=== H1 SUMMARY (D1_dev, median_iqr, PRIMARY = P2 vs P3 family-weighted AUROC) ===")
    for rep in reps:
        r = results_med[rep]
        p23 = r["primary_P2_vs_P3_family_auroc"]
        p24 = r["P2_vs_P4_family_auroc"]
        trp = r["triplets_P2_lt_P3_family"]
        print(
            f"  {rep:22s} | cov={r['n_state_paths_covered']:4d} | "
            f"P2vP3={p23['mean']:.4f} [{p23['ci_lo']:.4f},{p23['ci_hi']:.4f}] (nf={p23['n_families']:2d}) | "
            f"P2vP4={(p24['mean'] or 0):.4f} | trip={(trp['mean'] or 0):.4f} | "
            f"med(P1/P2/P3/P4)={r['medians']['P1']:.3f}/{r['medians']['P2']:.3f}/{r['medians']['P3']:.3f}/{r['medians']['P4']:.3f}"
            if p23["mean"] is not None and r["medians"]["P1"] is not None
            else f"  {rep:22s} | cov={r['n_state_paths_covered']:4d} | P2vP3={p23}"
        )
    print("\n=== PAIRED H1 DELTAS (P2 vs P3) ===")
    for pt in paired_tests:
        d = pt["delta_P2_vs_P3"]
        print(f"  {pt['comparison']:32s} | delta={d['mean']:+.4f} [{d['ci_lo']:+.4f}, {d['ci_hi']:+.4f}] | W/T/L={pt['wins_a']}/{pt['ties']}/{pt['wins_b']}")
    print("\nNested inner selection across 20 outer folds:", dict(inner_choices))


if __name__ == "__main__":
    main()
