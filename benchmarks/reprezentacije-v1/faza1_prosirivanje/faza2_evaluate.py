#!/usr/bin/env python3
"""Phase 2 Prospective Zero-Refit Evaluator (PROTOKOL_FAZA2_SPILL_FREE_TPCH.md v2.0-frozen).

Strictly implements ALL 10 reviewer corrections:
  - Verifies FAZA2_PROTOCOL_SHA256SUMS and all 168 archive.sha256 checksums before reading
  - Uses ONLY locked D1_dev scalers (faza2_scalers_freeze.json) & frozen v1.1-zscore 8D prototypes
    (ZERO refit on Phase 2 data, ZERO 11D clustering models!)
  - Evaluates complete 3x2 matrix (B1/B2/P_rel x {8D, 11D-BRg primary, 11D-BW secondary}) + B0 +
    eq_coord/eq_group + frozen 8D prototypes reconstructed in standardized 8D physical space
  - Primary criterion: all 4 anchor-triplet inequalities A-B-C-D:
        d(A,B) < d(A,C), d(B,A) < d(B,D), d(C,D) < d(C,A), d(D,C) < d(D,B)
    with strict tie counting (|diff| <= 1e-12 -> recorded in n_ties, counted strictly as non-success!),
    family-first aggregation (nf = 3 independent SQL families per scenario),
    and explicit inf/undefined Sep guard when med(d_scale) <= 1e-12 (NEVER 0.0!)
  - Reports Primary 48-state panel (Scenarios A, B, C, D) separately from pre-registered
    8-state FDW-G5 auxiliary control sub-panel (D_g5_filter, D_g5_fetch).
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import sys
import tarfile
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[3]
PROTO_DIR = Path(__file__).resolve().parent
CJEV_DIR = REPO_ROOT / "benchmarks" / "reprezentacije-v1" / "cjevovod"
MAIN_DIR = REPO_ROOT / "local" / "live-faza2-tpch" / "main"

sys.path.insert(0, str(CJEV_DIR))
sys.path.insert(0, str(PROTO_DIR))
sys.path.insert(0, str(REPO_ROOT / "benchmarks" / "reprezentacije-v1" / "live"))

from core_utils import FrozenScaler, exact_auroc, fcm_membership, hard_assign  # noqa: E402
from evaluate_live_prospective import aggregate_live_state_paths  # noqa: E402
import extract_11d_extension as ext11  # noqa: E402
import freeze_faza2_scalers as fz  # noqa: E402
import run_phase1_analyses as p1  # noqa: E402

TIE_TOL = 1e-12


def safe_sep(med_diff: float, med_scale: float) -> float | str:
    if med_scale <= TIE_TOL:
        return "inf" if med_diff > TIE_TOL else "undefined"
    return float(med_diff / med_scale)


def _extract_main_run(entry: dict[str, Any]) -> dict[str, Any]:
    res = ext11._worker_extract(entry)
    if res.get("error"):
        return res
    # Also grab Remote SQL / Filter from GAC Foreign Scans on rep 1 for audit completeness
    remote_sqls = []
    if entry["repetition_id"] == "1":
        with tarfile.open(entry["source_path"], "r:gz") as tf:
            doc = json.load(tf.extractfile("./trace/trace-document.json"))
        for n in doc.get("operator_execution_graph", {}).get("nodes", []):
            props = n.get("properties") or {}
            if props.get("Node Type") == "Foreign Scan":
                remote_sqls.append({
                    "relation": props.get("Relation Name"),
                    "remote_sql": props.get("Remote SQL"),
                    "filter": props.get("Filter"),
                    "rows_removed_filter": props.get("Rows Removed by Filter"),
                })
    res["remote_sqls_r1"] = remote_sqls
    return res


def _proto_reconstruct_8d(
    z_vec: np.ndarray,
    freeze_v11: dict[str, Any],
    K: int,
    alg: str,
    mode: str,
) -> np.ndarray:
    k_doc = freeze_v11["models_by_rep"]["P_core_8D"]["by_K"][str(K)][alg.lower()]
    centers = np.asarray(k_doc["centers"], dtype=float)
    Z = np.asarray([z_vec], dtype=float)
    if mode == "hard":
        return centers[hard_assign(Z, centers)[0]]
    U = fcm_membership(Z, centers, m=float(freeze_v11["m_primary"]))
    return (U @ centers)[0]


def evaluate_abcd_for_method(
    families_by_scen: dict[str, list[str]],
    by_fr: dict[tuple[str, str, str], dict[str, Any]],
    dist_fn: Any,
) -> dict[str, Any]:
    """Evaluate all 4 anchor-triplet inequalities + AUROC + Sep, aggregated family-first per scenario."""
    by_family: dict[str, Any] = {}
    by_scenario: dict[str, Any] = {}

    for scen, fams in sorted(families_by_scen.items()):
        scen_fam_rates = []
        scen_fam_aurocs = []
        scen_pass = scen_ties = scen_fail = scen_tot = 0
        scen_d_scale: list[float] = []
        scen_d_diff: list[float] = []

        for fam in sorted(fams):
            f_pass = f_ties = f_fail = f_tot = 0
            f_d_scale: list[float] = []
            f_d_diff: list[float] = []
            per_region: dict[str, Any] = {}

            for reg in ("eu", "us", "apac"):
                rA = by_fr[(fam, "A", reg)]
                rB = by_fr[(fam, "B", reg)]
                rC = by_fr[(fam, "C", reg)]
                rD = by_fr[(fam, "D", reg)]

                dAB = dist_fn(rA, rB)
                dCD = dist_fn(rC, rD)
                dAC = dist_fn(rA, rC)
                dBD = dist_fn(rB, rD)

                f_d_scale.extend([dAB, dCD])
                f_d_diff.extend([dAC, dBD])

                # Exact 4 anchor-triplet inequalities (Reviewer Correction #5):
                #   1. d(A,B) < d(A,C)
                #   2. d(B,A) < d(B,D)
                #   3. d(C,D) < d(C,A)
                #   4. d(D,C) < d(D,B)
                triplets = [
                    ("A: d(A,B)<d(A,C)", dAB, dAC),
                    ("B: d(B,A)<d(B,D)", dAB, dBD),
                    ("C: d(C,D)<d(C,A)", dCD, dAC),
                    ("D: d(D,C)<d(D,B)", dCD, dBD),
                ]
                r_pass = r_ties = r_fail = 0
                for _, d_sc, d_df in triplets:
                    if abs(d_sc - d_df) <= TIE_TOL:
                        r_ties += 1
                    elif d_sc < d_df:
                        r_pass += 1
                    else:
                        r_fail += 1
                f_pass += r_pass
                f_ties += r_ties
                f_fail += r_fail
                f_tot += 4
                per_region[reg] = {
                    "dAB": dAB, "dCD": dCD, "dAC": dAC, "dBD": dBD,
                    "pass": r_pass, "ties": r_ties, "fail": r_fail,
                }

            med_sc = float(np.median(f_d_scale))
            med_df = float(np.median(f_d_diff))
            f_rate = f_pass / f_tot
            f_auroc = exact_auroc(f_d_scale, f_d_diff)
            by_family[fam] = {
                "scenario": scen,
                "n_pass": f_pass, "n_ties": f_ties, "n_fail": f_fail, "n_total": f_tot,
                "triplet_rate": f_rate,
                "auroc": f_auroc,
                "med_d_scale": med_sc, "med_d_diff": med_df,
                "Sep": safe_sep(med_df, med_sc),
                "per_region": per_region,
            }
            scen_fam_rates.append(f_rate)
            if f_auroc is not None:
                scen_fam_aurocs.append(f_auroc)
            scen_pass += f_pass
            scen_ties += f_ties
            scen_fail += f_fail
            scen_tot += f_tot
            scen_d_scale.extend(f_d_scale)
            scen_d_diff.extend(f_d_diff)

        med_s_sc = float(np.median(scen_d_scale))
        med_s_df = float(np.median(scen_d_diff))
        by_scenario[scen] = {
            "n_families": len(fams),
            "family_mean_triplet_rate": float(np.mean(scen_fam_rates)),
            "family_min_triplet_rate": float(np.min(scen_fam_rates)),
            "family_max_triplet_rate": float(np.max(scen_fam_rates)),
            "n_pass": scen_pass, "n_ties": scen_ties, "n_fail": scen_fail, "n_total": scen_tot,
            "family_mean_auroc": float(np.mean(scen_fam_aurocs)) if scen_fam_aurocs else None,
            "pooled_auroc": exact_auroc(scen_d_scale, scen_d_diff),
            "med_d_scale": med_s_sc, "med_d_diff": med_s_df,
            "Sep": safe_sep(med_s_df, med_s_sc),
        }

    # Overall summary across ONLY the 4 primary scenarios (A_access, B_join, C_skew, D_width; nf=12)!
    prim_scens = ("A_access", "B_join", "C_skew", "D_width")
    prim_fams = [f for sc in prim_scens for f in families_by_scen.get(sc, [])]
    prim_rates = [by_family[f]["triplet_rate"] for f in prim_fams]
    prim_aurocs = [by_family[f]["auroc"] for f in prim_fams if by_family[f]["auroc"] is not None]
    prim_pass = sum(by_family[f]["n_pass"] for f in prim_fams)
    prim_ties = sum(by_family[f]["n_ties"] for f in prim_fams)
    prim_tot = sum(by_family[f]["n_total"] for f in prim_fams)

    return {
        "primary_4_scenarios_overall": {
            "n_families": len(prim_fams),
            "family_mean_triplet_rate": float(np.mean(prim_rates)) if prim_rates else None,
            "family_mean_auroc": float(np.mean(prim_aurocs)) if prim_aurocs else None,
            "n_pass": prim_pass, "n_ties": prim_ties, "n_total": prim_tot,
        },
        "by_scenario": by_scenario,
        "by_family": by_family,
    }


def main() -> None:
    # 1. Verify protocol lockfile
    proc = subprocess.run(["sha256sum", "-c", "FAZA2_PROTOCOL_SHA256SUMS"], cwd=str(PROTO_DIR), capture_output=True, text=True)
    assert proc.returncode == 0, f"Protocol lock check failed:\n{proc.stdout}\n{proc.stderr}"

    freeze_doc = json.loads((PROTO_DIR / "faza2_scalers_freeze.json").read_text(encoding="utf-8"))
    freeze_v11 = json.loads((CJEV_DIR / "model_freeze_v1_1_zscore.json").read_text(encoding="utf-8"))
    plan = json.loads((MAIN_DIR / "campaign_plan.json").read_text(encoding="utf-8"))

    # 2. Verify all 168 archive SHA-256 sums and extract raw paths
    entries = []
    meta_by_state: dict[str, dict[str, Any]] = {}
    for s in plan["states"]:
        sid = s["state_id"]
        meta_by_state[sid] = {
            **s,
            "block_id": "faza2_main",
            "reg_wm": plan["reg_work_mem"],
            "wrk_wm": plan["wrk_work_mem"],
            "wan_ms": 0,
            "logical_question_id": s["family_id"],
            "subpanel": s["scenario"],
        }
        for rep in (1, 2, 3):
            tag = f"{sid}__r{rep}"
            rdir = MAIN_DIR / "runs" / tag
            tar_path = rdir / "capture.tar.gz"
            exp_sha = (rdir / "archive.sha256").read_text(encoding="utf-8").split()[0]
            got_sha = hashlib.sha256(tar_path.read_bytes()).hexdigest()
            assert got_sha == exp_sha, f"Archive SHA-256 mismatch: {tag}"
            entries.append({
                "source_path": str(tar_path),
                "source_kind": "tar",
                "tar_member": "./trace/trace-document.json",
                "campaign_id": s["panel"],
                "dataset_group": s["scenario"],
                "schema_name": s["schema_name"],
                "state_id": sid,
                "repetition_id": str(rep),
                "logical_question_id": s["family_id"],
                "sql_family": s["family_id"],
                "template_or_variant": sid,
                "declared_scale": s["data_scale"],
                "declared_wan_ms": 0,
                "declared_topology": "r3w2",
            })

    print(f"Verified {len(entries)}/{len(entries)} main archive SHA-256 sums. Extracting traces...", flush=True)
    execs_all, paths_all, exts_all = [], [], []
    remote_sqls_by_state: dict[str, list[dict[str, Any]]] = {}
    with ProcessPoolExecutor(max_workers=8) as pool:
        for res in pool.map(_extract_main_run, entries, chunksize=4):
            assert not res.get("error"), f"Extraction error: {res.get('error')}"
            execs_all.append(res["exec"])
            paths_all.extend(res["paths"])
            exts_all.extend(res["exts"])
            if res.get("remote_sqls_r1"):
                remote_sqls_by_state[res["exec"]["state_id"]] = res["remote_sqls_r1"]

    assert len(execs_all) == 168 and len(paths_all) == 504 and len(exts_all) == 504
    ext11._write_csv(PROTO_DIR / "faza2_main_11d_raw.csv", exts_all)

    # 3. Aggregate repetitions into 168 canonical state-paths (56 states x 3 regions)
    recs = aggregate_live_state_paths(execs_all, paths_all, meta_by_state)
    p1.attach_11d_to_state_paths(recs, PROTO_DIR / "faza2_main_11d_raw.csv")
    # Attach scan/join types & metadata
    ext_by_sr = defaultdict(list)
    for e in exts_all:
        ext_by_sr[(e["state_id"], e["region"])].append(e)
    for r in recs:
        m = meta_by_state[r["state_id"]]
        r["panel"] = m["panel"]
        r["scenario"] = m["scenario"]
        r["family_id"] = m["family_id"]
        r["abcd_role"] = m["abcd_role"]
        r["strategy_name"] = m["strategy_name"]
        r["data_scale"] = m["data_scale"]
        es = ext_by_sr[(r["state_id"], r["region"])]
        r["scan_types"] = json.loads(es[0]["scan_types_json"]) if es else {}
        r["join_types"] = json.loads(es[0]["join_types_json"]) if es else {}
        r["B_over_Rg"] = (r["B"] / r["R_g"]) if (r.get("B") is not None and r.get("R_g") and r["R_g"] > 0) else None

    # 4. Data-quality & physical mechanism audit across all 168 executions / 504 raw paths
    spills = [
        (e["state_id"], e["repetition_id"], e.get("gac_spill_bytes"), p["region"], p["T_w_bytes"], p["T_c_bytes"])
        for e, p in zip(
            [e for e in execs_all for _ in range(3)],
            paths_all,
        )
        if (e.get("gac_spill_bytes") or 0) > 0 or (p.get("T_w_bytes") or 0) > 0 or (p.get("T_c_bytes") or 0) > 0
    ]
    unobs_8d = sum(1 for p in paths_all if p["p_core_8d_status"] != "observed")
    unobs_11d = sum(1 for e in exts_all if e["p_cand_11d_status"] != "observed")
    undrained = sum(1 for p in paths_all if not p["C_drained"])
    guc_vals = Counter((e.get("regional_work_mem_kb"), e.get("worker_work_mem_kb")) for e in execs_all)

    # Per-family physical mechanism verification table (EU median across 3 reps)
    by_fr = {(r["family_id"], r["abcd_role"], r["region"]): r for r in recs}
    families_by_scen: dict[str, list[str]] = defaultdict(list)
    for s in plan["states"]:
        if s["family_id"] not in families_by_scen[s["scenario"]]:
            families_by_scen[s["scenario"]].append(s["family_id"])

    mech_summary: dict[str, Any] = {}
    for scen, fams in sorted(families_by_scen.items()):
        for fam in sorted(fams):
            fam_entry = {"scenario": scen, "states": {}}
            for role in ("A", "B", "C", "D"):
                r_eu = by_fr[(fam, role, "eu")]
                w_tot = r_eu["W"]
                w_max = r_eu.get("W_max_worker_rows")
                fam_entry["states"][role] = {
                    "state_id": r_eu["state_id"],
                    "strategy": r_eu["strategy_name"],
                    "scale": r_eu["data_scale"],
                    "W": w_tot, "R_g": r_eu["R_g"], "DRF": r_eu["DRF"],
                    "B": r_eu["B"], "B_over_Rg": r_eu["B_over_Rg"], "B_over_W": r_eu["B_over_W"],
                    "A_w_blocks": r_eu["A_w_blocks"], "A_w_over_W": r_eu["A_w_over_W"],
                    "J_agg_rows": r_eu["J_agg_rows"], "J_agg_over_W": r_eu["J_agg_over_W"],
                    "W_max_worker_share": (w_max / w_tot) if (w_max and w_tot) else None,
                    "ISF_W": r_eu["ISF_W"],
                    "R_f_over_C": r_eu["fdw_local_rej"],
                    "C_over_KfSf": r_eu["fdw_visit_cap"],
                    "K_fetch": r_eu["K_fetch"], "S_fetch": r_eu["S_fetch"],
                    "T_w": r_eu["T_w_bytes"], "T_c": r_eu["T_c_bytes"],
                    "D_rep": r_eu["D_rep_bytes"],
                    "scan_types": r_eu["scan_types"],
                    "join_types": r_eu["join_types"],
                    "remote_sql_r1_sample": (remote_sqls_by_state.get(r_eu["state_id"]) or [None])[0],
                }
            mech_summary[fam] = fam_entry

    # 5. Zero-refit evaluation across zscore (primary) and median_iqr (secondary)
    eval_results: dict[str, Any] = {}
    for sc_mode in ("zscore", "median_iqr"):
        sc_map = {rn: FrozenScaler.from_dict(d) for rn, d in freeze_doc["scalers"][sc_mode].items()}

        rep_specs: list[tuple[str, str, np.ndarray | None]] = [
            ("B0_time_fdw", "B0_time_fdw", None),
            ("B1_match_8D", "B1_match_8D", None),
            ("B1_match_11D", "B1_match_11D", None),
            ("B2_match_8D", "B2_match_8D", None),
            ("B2_match_11D", "B2_match_11D", None),
            ("P_core_8D_eq_coord", "P_core_8D", p1.W_8D_COORD),
            ("P_core_8D_eq_group", "P_core_8D", p1.W_8D_GROUP),
            ("P_cand_11D_BRg_eq_coord", "P_cand_11D_BRg", p1.W_11D_COORD),
            ("P_cand_11D_BRg_eq_group", "P_cand_11D_BRg", p1.W_11D_GROUP),
            ("P_cand_11D_BW_eq_coord", "P_cand_11D_BW", p1.W_11D_COORD),
            ("P_cand_11D_BW_eq_group", "P_cand_11D_BW", p1.W_11D_GROUP),
            ("P_cand_11D_BRg_Jmax_coord", "P_cand_11D_BRg_Jmax", p1.W_11D_COORD),
        ]

        mode_res: dict[str, Any] = {}
        for name, base, w in rep_specs:
            sc = sc_map[base]
            z_cache: dict[str, np.ndarray] = {}
            for r in recs:
                v = fz.get_vec_faza2(r, base)
                assert v is not None, f"Missing vector for {name} on {r['state_id']} {r['region']}"
                z_cache[f"{r['state_id']}:{r['region']}"] = sc.transform([v])[0]

            def _make_df(zc: dict[str, np.ndarray], ww: np.ndarray | None):
                def _df(ra: dict[str, Any], rb: dict[str, Any]) -> float:
                    return p1.weighted_dist(zc[f"{ra['state_id']}:{ra['region']}"], zc[f"{rb['state_id']}:{rb['region']}"], ww)
                return _df

            mode_res[name] = evaluate_abcd_for_method(families_by_scen, by_fr, _make_df(z_cache, w))

        # Frozen v1.1-zscore 8D prototypes reconstructed in standardized 8D physical space (zscore only!)
        if sc_mode == "zscore":
            sc8 = FrozenScaler.from_dict(freeze_v11["models_by_rep"]["P_core_8D"]["scaler"])
            for K in (6, 12):
                for alg, mode_lbl, pname in (
                    ("KM", "hard", f"frozen_v11_KM_hard_K{K}"),
                    ("KM", "soft", f"frozen_v11_KM_soft_K{K}"),
                    ("FCM", "soft", f"frozen_v11_FCM_soft_K{K}"),
                ):
                    zc_p: dict[str, np.ndarray] = {}
                    for r in recs:
                        v = fz.get_vec_faza2(r, "P_core_8D")
                        assert v is not None
                        z8 = sc8.transform([v])[0]
                        zc_p[f"{r['state_id']}:{r['region']}"] = _proto_reconstruct_8d(z8, freeze_v11, K, alg, mode_lbl)

                    def _make_pf(zc: dict[str, np.ndarray]):
                        def _df(ra: dict[str, Any], rb: dict[str, Any]) -> float:
                            return p1.weighted_dist(zc[f"{ra['state_id']}:{ra['region']}"], zc[f"{rb['state_id']}:{rb['region']}"])
                        return _df

                    mode_res[pname] = evaluate_abcd_for_method(families_by_scen, by_fr, _make_pf(zc_p))

        eval_results[sc_mode] = mode_res

    out_doc = {
        "protocol_version": "faza2-v2.0-frozen",
        "data_quality_audit": {
            "n_measured_executions": len(execs_all),
            "n_raw_paths": len(paths_all),
            "n_canonical_state_paths": len(recs),
            "n_spills_any_layer": len(spills),
            "spill_details": spills[:20],
            "unobserved_8d_raw_paths": unobs_8d,
            "unobserved_11d_raw_paths": unobs_11d,
            "undrained_fdw_raw_paths": undrained,
            "observed_reg_wrk_work_mem_kb": {str(k): v for k, v in guc_vals.items()},
        },
        "mechanism_verification_eu_medians": mech_summary,
        "evaluation": eval_results,
    }
    out_path = PROTO_DIR / "faza2_results.json"
    out_path.write_text(json.dumps(out_doc, indent=2) + "\n", encoding="utf-8")

    # Compact console summary (primary zscore)
    print(f"\n=== DATA QUALITY: {len(execs_all)} execs / {len(paths_all)} paths | spills={len(spills)} | unobs11D={unobs_11d} | undrained={undrained} ===")
    print(f"    work_mem_kb observed: {dict(guc_vals)}")
    scens_order = ("A_access", "B_join", "C_skew", "D_width", "D_g5_filter", "D_g5_fetch")
    print("\n=== PRIMARY A-B-C-D ANCHOR-TRIPLET SUCCESS RATE (zscore, family-mean | ties = non-success!) ===")
    hdr = f"{'Method':28s} | {'Prim4':>6s} | " + " | ".join(f"{sc:>12s}" for sc in scens_order)
    print(hdr)
    print("-" * len(hdr))
    for mname, mres in eval_results["zscore"].items():
        p4 = mres["primary_4_scenarios_overall"]["family_mean_triplet_rate"]
        cols = []
        for sc in scens_order:
            sr = mres["by_scenario"][sc]
            cols.append(f"{sr['family_mean_triplet_rate']*100:5.1f}%({sr['n_ties']:2d}t)")
        print(f"{mname:28s} | {p4*100:5.1f}% | " + " | ".join(cols))

    print("\n=== SEPARATION FACTOR Sep (med_diff / med_scale; inf/undef guarded) ===")
    hdr2 = f"{'Method':28s} | " + " | ".join(f"{sc:>12s}" for sc in scens_order)
    print(hdr2)
    print("-" * len(hdr2))
    for mname, mres in eval_results["zscore"].items():
        cols = []
        for sc in scens_order:
            sv = mres["by_scenario"][sc]["Sep"]
            cols.append(f"{sv:11.2f}x" if isinstance(sv, (int, float)) else f"{str(sv):>12s}")
        print(f"{mname:28s} | " + " | ".join(cols))


if __name__ == "__main__":
    main()
