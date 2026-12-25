#!/usr/bin/env python3
"""Freeze Phase 2 D1_dev scalers (zero refit on new Phase 2 data!) and write SHA-256 lockfile.

Fits ONLY on D1_dev strict common state-paths (n = 1,180), using both zscore (primary)
and median_iqr (secondary sensitivity), for the complete 3x2 representation matrix:
  B0_time_fdw, B1_match_8D, B1_match_11D, B2_match_8D, B2_match_11D,
  P_core_8D, P_cand_11D_BRg (primary 11D), P_cand_11D_BW (secondary control),
  P_cand_11D_BRg_Jmax (diagnostic).

Trains ZERO new clustering/prototype models (Reviewer Correction #8).
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[3]
CJEV_DIR = REPO_ROOT / "benchmarks" / "reprezentacije-v1" / "cjevovod"
OUT_DIR = Path(__file__).resolve().parent

sys.path.insert(0, str(CJEV_DIR))
sys.path.insert(0, str(OUT_DIR))

from core_utils import D1_DEV_CAMPAIGNS, FrozenScaler, aggregate_state_paths, load_inventory  # noqa: E402
import run_phase1_analyses as p1  # noqa: E402
import run_phase1_prefreeze_audits as pf  # noqa: E402


REPS_TO_FREEZE = (
    "B0_time_fdw",
    "B1_match_8D",
    "B1_match_11D",
    "B2_match_8D",
    "B2_match_11D",
    "P_core_8D",
    "P_cand_11D_BRg",
    "P_cand_11D_BW",
    "P_cand_11D_BRg_Jmax",
)


def get_vec_faza2(rec: dict[str, Any], rep: str) -> list[float] | None:
    if rep == "P_cand_11D_BW":
        return pf.get_vec_ext(rec, "P_cand_11D")
    if rep == "P_cand_11D_BRg_Jmax":
        p8 = pf.get_vec_ext(rec, "P_core_8D")
        if p8 is None:
            return None
        b_val, rg_val = rec.get("B"), rec.get("R_g")
        brg = (b_val / rg_val) if (b_val is not None and rg_val is not None and rg_val > 0) else None
        ext = [pf._lp(brg), pf._lp(rec.get("A_w_over_W")), pf._lp(rec.get("J_max_single_over_W"))]
        if any(v is None for v in ext):
            return None
        return p8 + [float(v) for v in ext]  # type: ignore[arg-type]
    return pf.get_vec_ext(rec, rep)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    exec_rows, path_rows, _ = load_inventory()
    all_off = aggregate_state_paths(exec_rows, path_rows)
    p1.attach_11d_to_state_paths(all_off, OUT_DIR / "extension_11d_raw_offline.csv")

    d1_recs = [r for r in all_off if r["campaign_id"] in D1_DEV_CAMPAIGNS]
    strict_ids = sorted(
        r["state_path_id"] for r in d1_recs
        if all(get_vec_faza2(r, rn) is not None for rn in REPS_TO_FREEZE)
    )
    d1_strict = [r for r in d1_recs if r["state_path_id"] in set(strict_ids)]
    assert len(d1_strict) == 1180, f"Expected 1180 D1_dev strict state-paths, got {len(d1_strict)}"

    # Cross-check P_core_8D zscore scaler against already-frozen v1.1-zscore lockfile!
    v11 = json.loads((CJEV_DIR / "model_freeze_v1_1_zscore.json").read_text(encoding="utf-8"))
    v11_sc = v11["models_by_rep"]["P_core_8D"]["scaler"]

    scalers: dict[str, dict[str, Any]] = {"zscore": {}, "median_iqr": {}}
    for mode in ("zscore", "median_iqr"):
        for rn in REPS_TO_FREEZE:
            X = np.asarray([get_vec_faza2(r, rn) for r in d1_strict], dtype=float)
            sc = FrozenScaler(mode).fit(X)
            scalers[mode][rn] = sc.to_dict()

    # Exact parity check vs frozen v1.1-zscore P_core_8D scaler!
    c_new = np.asarray(scalers["zscore"]["P_core_8D"]["center"], dtype=float)
    s_new = np.asarray(scalers["zscore"]["P_core_8D"]["scale"], dtype=float)
    c_old = np.asarray(v11_sc["center"], dtype=float)
    s_old = np.asarray(v11_sc["scale"], dtype=float)
    assert np.allclose(c_new, c_old, atol=1e-12) and np.allclose(s_new, s_old, atol=1e-12), (
        f"Scaler mismatch vs frozen v1.1-zscore!\nc_diff={np.max(np.abs(c_new-c_old))}, s_diff={np.max(np.abs(s_new-s_old))}"
    )

    freeze_doc = {
        "protocol_version": "faza2-v2.0-frozen",
        "training_corpus": "D1_dev (corpus + h1_physical + formula), strict common intersection",
        "n_d1_state_paths": len(d1_strict),
        "d1_state_path_ids_sha256": hashlib.sha256("\n".join(strict_ids).encode("utf-8")).hexdigest(),
        "v1_1_zscore_8d_scaler_exact_match": True,
        "frozen_8d_prototypes_source": "benchmarks/reprezentacije-v1/cjevovod/model_freeze_v1_1_zscore.json",
        "frozen_8d_prototypes_sha256": sha256_file(CJEV_DIR / "model_freeze_v1_1_zscore.json"),
        "new_11d_prototypes_trained": False,
        "primary_11d_rep": "P_cand_11D_BRg",
        "secondary_11d_control": "P_cand_11D_BW",
        "feature_orders": {
            "B0_time_fdw": ["ln1p(gac_ms)", "ln1p(fdw_ms)", "ln1p(reg_ms)", "ln1p(B)", "ln1p(E)"],
            "B1_match_8D": ["W", "R_g", "T_w_bytes", "T_w_max_worker_bytes", "T_c_bytes", "W_spread_abs", "W_isf_denom_abs", "C", "K_times_S", "R_f", "D_rep_bytes"],
            "B1_match_11D": ["W", "R_g", "T_w_bytes", "T_w_max_worker_bytes", "T_c_bytes", "W_spread_abs", "W_isf_denom_abs", "C", "K_times_S", "R_f", "D_rep_bytes", "B", "A_w_blocks", "J_agg_rows"],
            "B2_match_8D": ["ln1p(x) for x in B1_match_8D"],
            "B2_match_11D": ["ln1p(x) for x in B1_match_11D"],
            "P_core_8D": ["ln1p(DRF)", "ln1p(Tw/W)", "ln1p(Tw_max/W)", "ln1p(Tc/W)", "ISF_W", "ln1p(C/(Kf*Sf))", "Rf/C", "ln1p(D_rep/W)"],
            "P_cand_11D_BRg": ["P_core_8D[0..7]", "ln1p(B/R_g)", "ln1p(A_w/W)", "ln1p(J_agg/W)"],
            "P_cand_11D_BW": ["P_core_8D[0..7]", "ln1p(B/W)", "ln1p(A_w/W)", "ln1p(J_agg/W)"],
            "P_cand_11D_BRg_Jmax": ["P_core_8D[0..7]", "ln1p(B/R_g)", "ln1p(A_w/W)", "ln1p(J_max_single/W)"],
        },
        "group_weights": {
            "8D_eq_coord": p1.W_8D_COORD.tolist(),
            "8D_eq_group": p1.W_8D_GROUP.tolist(),
            "11D_eq_coord": p1.W_11D_COORD.tolist(),
            "11D_eq_group": p1.W_11D_GROUP.tolist(),
        },
        "scalers": scalers,
    }
    freeze_path = OUT_DIR / "faza2_scalers_freeze.json"
    freeze_path.write_text(json.dumps(freeze_doc, indent=2) + "\n", encoding="utf-8")

    # Write SHA-256 lockfile covering frozen protocol, scalers, and Phase 1 pre-freeze audits!
    lock_files = [
        "PROTOKOL_FAZA2_SPILL_FREE_TPCH.md",
        "faza2_scalers_freeze.json",
        "PHASE1_OFFLINE_REPORT.md",
        "prefreeze_audits.json",
    ]
    lines = [f"{sha256_file(OUT_DIR / fn)}  {fn}" for fn in lock_files]
    (OUT_DIR / "FAZA2_PROTOCOL_SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("LOCKED PHASE 2 PROTOCOL & SCALERS (exact parity with v1.1-zscore 8D scaler verified!):")
    for ln in lines:
        print(" ", ln)


if __name__ == "__main__":
    main()
