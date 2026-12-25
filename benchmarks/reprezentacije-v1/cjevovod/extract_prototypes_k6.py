#!/usr/bin/env python3
"""Zero-retraining readout of the frozen K=6 learned prototypes (v1.1-zscore & v1.0-frozen).

Reads frozen centers and semantic profiles directly from model_freeze_v1_1_zscore.json
and model_freeze.json, and evaluates exact membership counts over D1_dev from
benchmarks/reprezentacije-v1/inventar/path_inventory.csv.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np

from core_utils import (
    CORE_TARGETS,
    D1_DEV_CAMPAIGNS,
    FrozenScaler,
    aggregate_state_paths,
    extract_feature_vector,
    fcm_membership,
    hard_assign,
    load_inventory,
)

CJE = Path(__file__).resolve().parent
OUT_JSON = CJE / "rezultati_offline" / "learned_prototypes_k6.json"

FEATURE_META = [
    ("log1p_DRF", "DRF", True),
    ("log1p_Tw_over_W", "T_w/W", True),
    ("log1p_Tw_max_over_W", "T_{w,max}/W", True),
    ("log1p_Tc_over_W", "T_c/W", True),
    ("ISF_W", "ISF_W", False),
    ("log1p_fdw_visit_cap", "C/(K*S)", True),
    ("fdw_local_rej", "R_f/C", False),
    ("log1p_D_rep_over_W", "D_rep/W", True),
]
AUX_COLS = ("worker_join_present", "gac_agg_present")


def _untransform_center(z_vec: np.ndarray, sc: FrozenScaler) -> tuple[dict[str, float], dict[str, float]]:
    """Return (p_core_8d_transformed_space, back_transformed_physical_units)."""
    raw_t = z_vec * sc.scale_ + sc.center_
    t_dict: dict[str, float] = {}
    phys_dict: dict[str, float] = {}
    for j, (t_name, p_name, is_log1p) in enumerate(FEATURE_META):
        tv = float(raw_t[j])
        t_dict[t_name] = round(tv, 4)
        pv = math.expm1(max(0.0, tv)) if is_log1p else tv
        phys_dict[p_name] = round(pv, 4)
    return t_dict, phys_dict


def _inspect_freeze(freeze_path: Path, d1_recs: list[dict[str, Any]], X_raw: np.ndarray) -> dict[str, Any]:
    mj = json.loads(freeze_path.read_text(encoding="utf-8"))
    rep_name = mj["winning_representation"]
    rep = mj["models_by_rep"][rep_name]
    sc = FrozenScaler.from_dict(rep["scaler"])
    Z = sc.transform(X_raw)
    k6 = rep["by_K"]["6"]

    out: dict[str, Any] = {
        "freeze_file": freeze_path.name,
        "freeze_version": mj.get("freeze_version", "v1.0-frozen"),
        "scaler_mode": rep["scaler"]["mode"],
        "representation": rep_name,
        "n_train_state_paths": len(d1_recs),
        "n_train_families": len({r["semantic_sql_family"] for r in d1_recs}),
        "methods": {},
    }

    for algo in ("km", "fcm"):
        block = k6[algo]
        C = np.asarray(block["centers"], dtype=float)
        m_val = float(block.get("m", mj.get("m_primary", 2.0)))
        Q = np.asarray(block["Q_bundle"], dtype=float)  # shape (6, 14): 4 core + 2 aux + 8 Z

        U_soft = fcm_membership(Z, C, m=m_val)
        dom = np.argmax(U_soft, axis=1) if algo == "fcm" else hard_assign(Z, C)

        clusters = []
        for cid in range(C.shape[0]):
            mask = dom == cid
            n_dom = int(np.sum(mask))
            n_soft_u = float(np.sum(U_soft[:, cid]))
            n_soft_u2 = float(np.sum(U_soft[:, cid] ** 2))
            sub_recs = [d1_recs[i] for i in range(len(d1_recs)) if mask[i]]
            fams = Counter(r["semantic_sql_family"] for r in sub_recs)
            combos = Counter(str(r["core_bits"]) for r in sub_recs)

            t_coords, phys_coords = _untransform_center(C[cid], sc)

            raw_cols = [
                ("DRF", "DRF"),
                ("T_w/W", "Tw_over_W"),
                ("T_{w,max}/W", "Tw_max_over_W"),
                ("T_c/W", "Tc_over_W"),
                ("ISF_W", "ISF_W"),
                ("C/(K*S)", "fdw_visit_cap"),
                ("R_f/C", "fdw_local_rej"),
                ("D_rep/W", "D_rep_over_W"),
            ]
            emp_med: dict[str, float | None] = {}
            for p_name, col in raw_cols:
                vals = [r[col] for r in sub_recs if r[col] is not None]
                emp_med[p_name] = round(float(np.median(vals)), 4) if vals else None

            high_skew_rate = (
                round(float(np.mean([r["high_skew"] for r in sub_recs])), 4) if sub_recs else None
            )

            clusters.append({
                "cluster_index": cid,
                "n_dominant": n_dom,
                "share_dominant_pct": round(100.0 * n_dom / len(d1_recs), 2),
                "n_soft_u": round(n_soft_u, 2),
                "n_soft_u2": round(n_soft_u2, 2),
                "n_families_dominant": len(fams),
                "top_families_dominant": fams.most_common(4),
                "top_core_combos_dominant": combos.most_common(3),
                "center_z": [round(float(x), 4) for x in C[cid]],
                "center_p_core_transformed": t_coords,
                "center_physical_backtransformed": phys_coords,
                "empirical_median_physical_dominant": emp_med,
                "semantic_profile_core": {
                    t: round(float(Q[cid, j]), 4) for j, t in enumerate(CORE_TARGETS)
                },
                "semantic_profile_aux": {
                    t: round(float(Q[cid, 4 + j]), 4) for j, t in enumerate(AUX_COLS)
                },
                "empirical_high_skew_rate_dominant": high_skew_rate,
            })

        out["methods"][algo] = {
            "seed": block.get("seed"),
            "objective": round(float(block.get("objective", 0.0)), 4),
            "m": m_val,
            "clusters": clusters,
        }
    return out


def main() -> None:
    exec_rows, path_rows, _ = load_inventory()
    all_recs = aggregate_state_paths(exec_rows, path_rows)
    d1_recs = [
        r for r in all_recs
        if r["campaign_id"] in D1_DEV_CAMPAIGNS and extract_feature_vector(r, "P_core_8D") is not None
    ]
    X_raw = np.asarray([extract_feature_vector(r, "P_core_8D") for r in d1_recs], dtype=float)
    assert len(d1_recs) == 1180, f"Expected 1180 D1_dev state-paths, got {len(d1_recs)}"

    payload = {
        "note": "Zero-retraining deterministic inspection of frozen K=6 prototypes over D1_dev (n=1180 state-paths, 20 semantic SQL families).",
        "feature_order": [
            {"index": i, "transformed": t, "physical": p, "log1p": lg}
            for i, (t, p, lg) in enumerate(FEATURE_META)
        ],
        "core_targets": list(CORE_TARGETS),
        "aux_targets": list(AUX_COLS),
        "v1_1_zscore": _inspect_freeze(CJE / "model_freeze_v1_1_zscore.json", d1_recs, X_raw),
        "v1_0_frozen": _inspect_freeze(CJE / "model_freeze.json", d1_recs, X_raw),
    }

    OUT_JSON.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {OUT_JSON}")

    for vkey in ("v1_1_zscore", "v1_0_frozen"):
        print(f"\n================ {vkey} (K=6) ================")
        for algo in ("km", "fcm"):
            print(f"\n--- {algo.upper()} ---")
            for c in payload[vkey]["methods"][algo]["clusters"]:
                p = c["center_physical_backtransformed"]
                s = c["semantic_profile_core"]
                print(
                    f"C{c['cluster_index']}: n_dom={c['n_dominant']:4d} ({c['share_dominant_pct']:5.1f}%), n_soft={c['n_soft_u']:6.1f}, fam={c['n_families_dominant']:2d} | "
                    f"DRF={p['DRF']:7.2f}, Tw/W={p['T_w/W']:6.2f}, Twm/W={p['T_{w,max}/W']:6.2f}, Tc/W={p['T_c/W']:6.2f}, "
                    f"ISF={p['ISF_W']:5.3f}, C/KS={p['C/(K*S)']:5.2f}, Rf/C={p['R_f/C']:5.3f}, Drep/W={p['D_rep/W']:6.2f} | "
                    f"Q=({s['regional_agg_present']:.2f},{s['repartition_present']:.2f},{s['worker_spill_present']:.2f},{s['regional_spill_present']:.2f}) "
                    f"skew={c['empirical_high_skew_rate_dominant']}"
                )


if __name__ == "__main__":
    main()
