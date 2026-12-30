#!/usr/bin/env python3
"""Core frozen algorithms, feature builders, scalers, metrics, and convex-hull bound solver.

Implements benchmarks/reprezentacije-v1/protokol/implementation_manifest.md (v1.0-frozen).
"""

from __future__ import annotations

import csv
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
INV = ROOT / "inventar"
sys.path.insert(0, str(ROOT))
from inventar.corpus_environment import load_corpus_environment

CORE_TARGETS = (
    "regional_agg_present",
    "repartition_present",
    "worker_spill_present",
    "regional_spill_present",
)
AUX_TARGETS = (
    "gac_agg_present",
    "window_present",
    "broadcast_present",
    "worker_join_present",
    "high_skew",
)
SEEDS = (101, 102, 103, 104, 105, 106, 107, 108, 109, 110)
BOOTSTRAP_N = 2000
BOOTSTRAP_SEED = 2026

D1_DEV_CAMPAIGNS = ("corpus", "h1_physical", "formula")


def _f(row: dict[str, str], col: str) -> float | None:
    v = row.get(col, "")
    if v == "" or v is None:
        return None
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except ValueError:
        return None


def _b(row: dict[str, str], col: str) -> int:
    return 1 if str(row.get(col, "")).lower() == "true" else 0


def load_inventory(*, historical: bool = False) -> tuple[list[dict[str, str]], list[dict[str, str]], list[dict[str, str]]]:
    source = ROOT.parents[1] / "dokazi/06-reprezentacije-v1/inventar" if historical else INV
    with (source / "execution_inventory.csv").open(encoding="utf-8") as f:
        exec_rows = list(csv.DictReader(f))
    if not historical:
        environments = load_corpus_environment()
        for row in exec_rows:
            if row["campaign_id"] == "corpus":
                env = environments[row["state_id"]]
                fields = env.keys() if "wan_delay_profile" in row else ("fetch_size",)
                if any(row[field] != env[field] for field in fields):
                    raise ValueError(f"Inventory differs from the protocol for {row['state_id']}")
                row.update(env)
    with (source / "path_inventory.csv").open(encoding="utf-8") as f:
        path_rows = list(csv.DictReader(f))
    with (source / "pair_manifest.csv").open(encoding="utf-8") as f:
        pair_rows = list(csv.DictReader(f))
    return exec_rows, path_rows, pair_rows


def aggregate_state_paths(
    exec_rows: list[dict[str, str]],
    path_rows: list[dict[str, str]],
) -> list[dict[str, Any]]:
    """Deduplicate repetitions into canonical state-path records (median continuous, majority discrete).

    Also computes per-execution global aggregated baselines G_sum and G_mean for H1b.
    """
    exec_map = {e["execution_id"]: e for e in exec_rows}

    # Assign deterministic branch_ordinal within each (execution_id, region)
    by_er: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for p in path_rows:
        by_er[(p["execution_id"], p["region"])].append(p)

    grouped: dict[tuple[str, str, str, int], list[dict[str, str]]] = defaultdict(list)
    for (eid, reg), ps in by_er.items():
        for idx, p in enumerate(sorted(ps, key=lambda x: (x.get("fdw_branch_id", ""), x["path_id"]))):
            key = (p["campaign_id"], p["state_id"], reg, idx)
            grouped[key].append(p)

    num_cols = [
        "W", "R_g", "T_w_bytes", "T_w_max_worker_bytes", "T_c_bytes",
        "T_c_outer_bytes", "T_c_internal_bytes", "D_rep_bytes", "D_remote_bytes",
        "B", "E", "R_f", "C", "K_fetch", "S_fetch", "K_times_S",
        "W_max_worker_rows", "W_spread_abs", "W_isf_denom_abs", "I_c",
        "fdw_elapsed_ms", "reg_elapsed_ms",
        "DRF", "Tw_over_W", "Tw_max_over_W", "Tc_over_W", "Tc_over_Ic", "Tr_over_Rg",
        "D_rep_over_W", "B_over_W", "B_over_C", "fdw_visit_cap", "fdw_local_rej",
        "ISF_W", "U_T", "L", "N_D_eff",
    ]
    bool_cols = [
        "regional_agg_present", "gac_agg_present", "window_present",
        "worker_join_present", "intermediate_exchange_present",
        "repartition_present", "broadcast_present", "exchange_type_unknown",
        "worker_spill_present", "regional_spill_present", "multiphase_pipeline",
    ]

    records: list[dict[str, Any]] = []
    for (camp, sid, reg, b_ord), ps in sorted(grouped.items()):
        p0 = ps[0]
        rec: dict[str, Any] = {
            "state_path_id": f"{camp}:{sid}:{reg}:b{b_ord}",
            "campaign_id": camp,
            "schema_name": p0["schema_name"],
            "state_id": sid,
            "region": reg,
            "branch_ordinal": b_ord,
            "logical_question_id": p0["logical_question_id"],
            "semantic_sql_family": p0["semantic_sql_family"],
            "topology_id": p0["topology_id"],
            "region_count": int(p0["region_count"] or 0),
            "workers_per_region": int(p0["workers_per_region"] or 0),
            "n_reps": len(ps),
            "branches_in_same_region": int(p0["branches_in_same_region"] or 1),
            "agg_locus": Counter(p["agg_locus"] for p in ps).most_common(1)[0][0],
            "p_core_8d_status": Counter(p["p_core_8d_status"] for p in ps).most_common(1)[0][0],
            "p_core_9d_status": Counter(p["p_core_9d_status"] for p in ps).most_common(1)[0][0],
            "C_drained": Counter(p["C_drained"] for p in ps).most_common(1)[0][0] == "true",
            "max_worker_host": Counter(p["max_worker_host"] for p in ps).most_common(1)[0][0],
            "max_spill_host": Counter(p["max_spill_host"] for p in ps).most_common(1)[0][0],
        }
        # GAC duration median from matching executions
        gac_durs = [_f(exec_map[p["execution_id"]], "gac_duration_ms") for p in ps if p["execution_id"] in exec_map]
        gac_durs_ok = [v for v in gac_durs if v is not None]
        rec["gac_duration_ms"] = float(np.median(gac_durs_ok)) if gac_durs_ok else None
        gac_spills = [_b(exec_map[p["execution_id"]], "gac_spill_present") for p in ps if p["execution_id"] in exec_map]
        rec["gac_spill_present"] = int(round(sum(gac_spills) / len(gac_spills))) if gac_spills else 0

        for col in num_cols:
            vals = [_f(p, col) for p in ps]
            ok = [v for v in vals if v is not None]
            rec[col] = float(np.median(ok)) if len(ok) == len(ps) and ok else None
        for col in bool_cols:
            vals_b = [_b(p, col) for p in ps]
            rec[col] = 1 if sum(vals_b) * 2 >= len(vals_b) else 0
        rec["high_skew"] = 1 if (rec["ISF_W"] is not None and rec["ISF_W"] >= 0.35) else 0
        rec["core_bits"] = tuple(rec[t] for t in CORE_TARGETS)
        rec["core_5bits"] = rec["core_bits"] + (rec["high_skew"],)
        rec["n_active_core"] = sum(rec["core_bits"])
        rec["is_mixed_core"] = int(rec["n_active_core"] >= 2)
        records.append(rec)

    # Attach global aggregated baselines (G_sum and G_mean) per (campaign_id, state_id) for H1b
    by_state: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_state[(r["campaign_id"], r["state_id"])].append(r)

    for (camp, sid), group in by_state.items():
        # G_sum: ratios computed from raw sums across all paths of the state
        def sum_col(c: str) -> float | None:
            vs = [x[c] for x in group]
            return float(sum(vs)) if all(v is not None for v in vs) else None

        w_g = sum_col("W")
        rg_g = sum_col("R_g")
        tw_g = sum_col("T_w_bytes")
        twm_vals = [x["T_w_max_worker_bytes"] for x in group]
        twm_g = float(max(twm_vals)) if all(v is not None for v in twm_vals) else None
        tc_g = sum_col("T_c_bytes")
        drep_g = sum_col("D_rep_bytes")
        b_g = sum_col("B")
        c_g = sum_col("C")
        rf_g = sum_col("R_f")
        ks_g = sum_col("K_times_S")
        isf_vals = [x["ISF_W"] for x in group]
        isf_g = float(np.mean(isf_vals)) if all(v is not None for v in isf_vals) else None

        g_sum_ok = all(v is not None for v in (w_g, rg_g, tw_g, twm_g, tc_g, drep_g, c_g, rf_g, ks_g, isf_g)) and (w_g > 0 and rg_g > 0 and c_g > 0 and ks_g > 0)
        if g_sum_ok:
            g_sum_vec = [
                math.log1p(w_g / rg_g),
                math.log1p(tw_g / w_g),
                math.log1p(twm_g / w_g),
                math.log1p(tc_g / w_g),
                isf_g,
                math.log1p(c_g / ks_g),
                rf_g / c_g,
                math.log1p(drep_g / w_g),
            ]
        else:
            g_sum_vec = None

        # G_mean: mean of P_core 8D vectors across paths of state
        p8_vecs = [extract_feature_vector(x, "P_core_8D") for x in group]
        g_mean_vec = np.mean(p8_vecs, axis=0).tolist() if all(v is not None for v in p8_vecs) else None

        for x in group:
            x["_G_sum_8D"] = g_sum_vec
            x["_G_mean_8D"] = g_mean_vec

    return records


def _lp(v: float | None) -> float | None:
    if v is None or v < 0:
        return None
    return math.log1p(v)


def extract_feature_vector(rec: dict[str, Any], rep_name: str) -> list[float] | None:
    """Return raw (pre-standardized) feature vector for the named representation, or None if unavailable."""
    if rep_name == "B0_time_fdw":
        vals = [_lp(rec["gac_duration_ms"]), _lp(rec["fdw_elapsed_ms"]), _lp(rec["reg_elapsed_ms"]), _lp(rec["B"]), _lp(rec["E"])]
    elif rep_name == "B1_match_8D":
        vals = [
            rec["W"], rec["R_g"], rec["T_w_bytes"], rec["T_w_max_worker_bytes"],
            rec["T_c_bytes"], rec["W_spread_abs"], rec["W_isf_denom_abs"],
            rec["C"], rec["K_times_S"], rec["R_f"], rec["D_rep_bytes"],
        ]
    elif rep_name == "B2_match_8D":
        raw = extract_feature_vector(rec, "B1_match_8D")
        return [_lp(v) for v in raw] if raw is not None else None
    elif rep_name == "B1_match_9D":
        raw8 = extract_feature_vector(rec, "B1_match_8D")
        vals = (raw8 + [rec["B"]]) if raw8 is not None else [None]
    elif rep_name == "B2_match_9D":
        raw = extract_feature_vector(rec, "B1_match_9D")
        return [_lp(v) for v in raw] if raw is not None else None
    elif rep_name == "P_core_7D":
        vals = [
            _lp(rec["DRF"]), _lp(rec["Tw_over_W"]), _lp(rec["Tw_max_over_W"]),
            _lp(rec["Tc_over_W"]), rec["ISF_W"], _lp(rec["fdw_visit_cap"]), rec["fdw_local_rej"],
        ]
    elif rep_name in ("P_core_8D", "B3_match_8D"):
        vals = [
            _lp(rec["DRF"]), _lp(rec["Tw_over_W"]), _lp(rec["Tw_max_over_W"]),
            _lp(rec["Tc_over_W"]), rec["ISF_W"], _lp(rec["fdw_visit_cap"]), rec["fdw_local_rej"],
            _lp(rec["D_rep_over_W"]),
        ]
    elif rep_name in ("P_core_9D", "B3_match_9D"):
        p8 = extract_feature_vector(rec, "P_core_8D")
        vals = (p8 + [_lp(rec["B_over_W"])]) if p8 is not None else [None]
    elif rep_name == "B4_match_8D":
        b2 = extract_feature_vector(rec, "B2_match_8D")
        b3 = extract_feature_vector(rec, "B3_match_8D")
        return (b2 + b3) if (b2 is not None and b3 is not None) else None
    elif rep_name == "B4_match_9D":
        b2 = extract_feature_vector(rec, "B2_match_9D")
        b3 = extract_feature_vector(rec, "B3_match_9D")
        return (b2 + b3) if (b2 is not None and b3 is not None) else None
    elif rep_name == "P_core_8D_TcRg":
        vals = [
            _lp(rec["DRF"]), _lp(rec["Tw_over_W"]), _lp(rec["Tw_max_over_W"]),
            _lp(rec["Tr_over_Rg"]), rec["ISF_W"], _lp(rec["fdw_visit_cap"]), rec["fdw_local_rej"],
            _lp(rec["D_rep_over_W"]),
        ]
    elif rep_name == "P_ext_A_single_stage":
        vals = [
            _lp(rec["DRF"]), _lp(rec["Tw_over_W"]), _lp(rec["Tw_max_over_W"]),
            _lp(rec["Tc_over_Ic"]), rec["ISF_W"], _lp(rec["fdw_visit_cap"]), rec["fdw_local_rej"],
            rec["U_T"],
        ]
    elif rep_name == "P_ext_B_drained":
        p8 = extract_feature_vector(rec, "P_core_8D")
        vals = (p8 + [_lp(rec["B_over_C"])]) if (p8 is not None and rec["C_drained"]) else [None]
    elif rep_name == "P_ext_C_repartition":
        p8 = extract_feature_vector(rec, "P_core_8D")
        vals = (p8 + [rec["L"], _lp(rec["N_D_eff"])]) if (p8 is not None and rec["repartition_present"] == 1) else [None]
    elif rep_name == "H1b_G_sum_8D":
        return rec.get("_G_sum_8D")
    elif rep_name == "H1b_G_mean_8D":
        return rec.get("_G_mean_8D")
    else:
        raise ValueError(f"Unknown representation: {rep_name}")

    if any(v is None or not math.isfinite(v) for v in vals):
        return None
    return [float(v) for v in vals]


class FrozenScaler:
    """Robust median/IQR scaler (with std fallback and constant-coord zeroing) or z-score."""

    def __init__(self, mode: str = "median_iqr"):
        self.mode = mode
        self.center_: np.ndarray | None = None
        self.scale_: np.ndarray | None = None
        self.fallback_flags_: list[str] = []

    def fit(self, X: np.ndarray) -> "FrozenScaler":
        X = np.asarray(X, dtype=float)
        d = X.shape[1]
        centers = np.zeros(d, dtype=float)
        scales = np.ones(d, dtype=float)
        flags: list[str] = []
        for j in range(d):
            col = X[:, j]
            std = float(np.std(col))
            if self.mode == "median_iqr":
                med = float(np.median(col))
                q75, q25 = float(np.percentile(col, 75)), float(np.percentile(col, 25))
                iqr = q75 - q25
                centers[j] = med
                if iqr >= 1e-12:
                    scales[j] = iqr
                    flags.append("iqr")
                elif std >= 1e-12:
                    scales[j] = std
                    flags.append("std_fallback")
                else:
                    scales[j] = 0.0
                    flags.append("constant_zero")
            elif self.mode == "zscore":
                centers[j] = float(np.mean(col))
                if std >= 1e-12:
                    scales[j] = std
                    flags.append("std")
                else:
                    scales[j] = 0.0
                    flags.append("constant_zero")
            else:
                raise ValueError(self.mode)
        self.center_ = centers
        self.scale_ = scales
        self.fallback_flags_ = flags
        return self

    def transform(self, X: np.ndarray) -> np.ndarray:
        assert self.center_ is not None and self.scale_ is not None
        X = np.asarray(X, dtype=float)
        out = np.zeros_like(X, dtype=float)
        for j in range(X.shape[1]):
            if self.scale_[j] > 0.0:
                out[:, j] = (X[:, j] - self.center_[j]) / self.scale_[j]
            else:
                out[:, j] = 0.0
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "center": self.center_.tolist() if self.center_ is not None else [],
            "scale": self.scale_.tolist() if self.scale_ is not None else [],
            "flags": list(self.fallback_flags_),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "FrozenScaler":
        sc = cls(d["mode"])
        sc.center_ = np.asarray(d["center"], dtype=float)
        sc.scale_ = np.asarray(d["scale"], dtype=float)
        sc.fallback_flags_ = list(d["flags"])
        return sc


def canonical_sort_centers(centers: np.ndarray) -> np.ndarray:
    order = sorted(range(centers.shape[0]), key=lambda i: tuple(round(float(v), 10) for v in centers[i]))
    return centers[order].copy()


def _pairwise_sqdists(Z: np.ndarray, centers: np.ndarray) -> np.ndarray:
    """Fast exact pairwise squared Euclidean distances (n, k) via BLAS."""
    z2 = np.einsum("ij,ij->i", Z, Z)[:, None]
    c2 = np.einsum("ij,ij->i", centers, centers)[None, :]
    d2 = z2 + c2 - 2.0 * (Z @ centers.T)
    return np.maximum(d2, 0.0)


def fcm_membership(Z: np.ndarray, centers: np.ndarray, m: float = 2.0) -> np.ndarray:
    """Exact FCM membership u_k(z) with deterministic zero-distance handling (BLAS vectorized)."""
    Z = np.asarray(Z, dtype=float)
    centers = np.asarray(centers, dtype=float)
    d2 = _pairwise_sqdists(Z, centers)  # (n, k)
    zero_mask = d2 < 1e-24
    any_zero = np.any(zero_mask, axis=1)
    U = np.empty_like(d2)
    nz = ~any_zero
    if np.any(nz):
        if m == 2.0:
            inv = 1.0 / d2[nz]
        else:
            inv = np.power(d2[nz], -1.0 / (m - 1.0))
        U[nz] = inv / np.sum(inv, axis=1, keepdims=True)
    if np.any(any_zero):
        zm = zero_mask[any_zero].astype(float)
        U[any_zero] = zm / np.sum(zm, axis=1, keepdims=True)
    return U


def hard_assign(Z: np.ndarray, centers: np.ndarray) -> np.ndarray:
    """Deterministic nearest center index (lowest index tie-break on canonical centers)."""
    return np.argmin(_pairwise_sqdists(Z, centers), axis=1)


def _kmeans_once(Z: np.ndarray, k: int, seed: int, max_iter: int = 300) -> tuple[np.ndarray, float, int]:
    rng = np.random.default_rng(seed)
    n, d = Z.shape
    z2 = np.einsum("ij,ij->i", Z, Z)
    # k-means++ init
    centers = np.empty((k, d), dtype=float)
    idx0 = int(rng.integers(0, n))
    centers[0] = Z[idx0]
    min_d2 = np.maximum(z2 + float(np.dot(centers[0], centers[0])) - 2.0 * (Z @ centers[0]), 0.0)
    for c in range(1, k):
        tot = float(np.sum(min_d2))
        if tot <= 1e-15:
            idx = int(rng.integers(0, n))
        else:
            idx = int(rng.choice(n, p=min_d2 / tot))
        centers[c] = Z[idx]
        if c + 1 < k:
            dc2 = np.maximum(z2 + float(np.dot(centers[c], centers[c])) - 2.0 * (Z @ centers[c]), 0.0)
            min_d2 = np.minimum(min_d2, dc2)

    for _ in range(max_iter):
        d2 = _pairwise_sqdists(Z, centers)
        labels = np.argmin(d2, axis=1)
        new_centers = centers.copy()
        for j in range(k):
            mask = labels == j
            if np.any(mask):
                new_centers[j] = np.mean(Z[mask], axis=0)
            else:
                new_centers[j] = Z[int(np.argmax(np.min(d2, axis=1)))]
        if np.max(np.linalg.norm(new_centers - centers, axis=1)) < 1e-7:
            centers = new_centers
            break
        centers = new_centers

    centers = canonical_sort_centers(centers)
    labels = hard_assign(Z, centers)
    empty = sum(1 for j in range(k) if not np.any(labels == j))
    obj = float(np.sum(np.sum((Z - centers[labels]) ** 2, axis=1)))
    return centers, obj, empty


def fit_kmeans(Z: np.ndarray, k: int, seeds: tuple[int, ...] = SEEDS) -> tuple[np.ndarray, dict[str, Any]]:
    best = None
    for s in seeds:
        c, obj, empty = _kmeans_once(Z, k, s)
        cand = (empty, obj, s, c)
        if best is None or (cand[0], cand[1]) < (best[0], best[1]):
            best = cand
    assert best is not None
    empty, obj, seed, centers = best
    return centers, {"seed": seed, "objective": obj, "empty_clusters": empty}


def _fcm_once(Z: np.ndarray, k: int, m: float, seed: int, max_iter: int = 300) -> tuple[np.ndarray, float]:
    rng = np.random.default_rng(seed)
    n, d = Z.shape
    z2 = np.einsum("ij,ij->i", Z, Z)[:, None]
    # Initialize memberships from Dirichlet(1)
    U = rng.dirichlet(np.ones(k), size=n)
    centers = np.zeros((k, d), dtype=float)
    inv_pow = -1.0 / (m - 1.0)
    for _ in range(max_iter):
        Um = (U * U) if m == 2.0 else np.power(U, m)
        denom = np.sum(Um, axis=0)  # (k,)
        valid_c = denom > 1e-15
        if np.all(valid_c):
            new_centers = (Um.T @ Z) / denom[:, None]
        else:
            new_centers = centers.copy()
            for j in range(k):
                if valid_c[j]:
                    new_centers[j] = (Um[:, j] @ Z) / denom[j]
                else:
                    new_centers[j] = Z[int(rng.integers(0, n))]
        # Fast BLAS membership update
        c2 = np.einsum("ij,ij->i", new_centers, new_centers)[None, :]
        d2 = np.maximum(z2 + c2 - 2.0 * (Z @ new_centers.T), 0.0)
        zero_mask = d2 < 1e-24
        any_zero = np.any(zero_mask, axis=1)
        U_new = np.empty_like(d2)
        nz = ~any_zero
        if np.any(nz):
            inv = (1.0 / d2[nz]) if m == 2.0 else np.power(d2[nz], inv_pow)
            U_new[nz] = inv / np.sum(inv, axis=1, keepdims=True)
        if np.any(any_zero):
            zm = zero_mask[any_zero].astype(float)
            U_new[any_zero] = zm / np.sum(zm, axis=1, keepdims=True)

        shift = float(np.max(np.linalg.norm(new_centers - centers, axis=1)))
        centers = new_centers
        U = U_new
        if shift < 1e-7:
            break
    centers = canonical_sort_centers(centers)
    d2 = _pairwise_sqdists(Z, centers)
    U = fcm_membership(Z, centers, m=m)
    Um = (U * U) if m == 2.0 else np.power(U, m)
    obj = float(np.sum(Um * d2))
    return centers, obj


def fit_fcm(Z: np.ndarray, k: int, m: float = 2.0, seeds: tuple[int, ...] = SEEDS) -> tuple[np.ndarray, dict[str, Any]]:
    best = None
    for s in seeds:
        c, obj = _fcm_once(Z, k, m, s)
        if best is None or obj < best[0]:
            best = (obj, s, c)
    assert best is not None
    obj, seed, centers = best
    return centers, {"seed": seed, "objective": obj, "m": m}


def fit_prototype_profiles(
    Z_train: np.ndarray,
    Y_train: np.ndarray,
    centers: np.ndarray,
    *,
    method_family: str,
    m: float = 2.0,
) -> tuple[np.ndarray, int]:
    """Fit fixed semantic/numeric prototype profile q_k from dominant training members only.

    Exact fallback rule per implementation_manifest.md §1.3:
      - KM empty dominant: nearest training point
      - FCM empty dominant: membership-weighted training mean
    Returns (Q_profiles [k, d_y], n_empty_dominant).
    """
    k = centers.shape[0]
    d_y = Y_train.shape[1]
    if method_family == "fcm":
        U = fcm_membership(Z_train, centers, m=m)
        dom = np.argmax(U, axis=1)
    else:
        U = None
        dom = hard_assign(Z_train, centers)

    Q = np.zeros((k, d_y), dtype=float)
    n_empty = 0
    for j in range(k):
        mask = dom == j
        if np.any(mask):
            Q[j] = np.mean(Y_train[mask], axis=0)
        else:
            n_empty += 1
            if method_family == "fcm" and U is not None:
                w = U[:, j]
                sw = float(np.sum(w))
                Q[j] = (w @ Y_train) / sw if sw > 1e-15 else np.mean(Y_train, axis=0)
            else:
                dists = np.linalg.norm(Z_train - centers[j], axis=1)
                Q[j] = Y_train[int(np.argmin(dists))]
    return Q, n_empty


def project_simplex(v: np.ndarray) -> np.ndarray:
    """Euclidean projection onto probability simplex Delta^{k-1} (Duchi et al., 2008)."""
    v = np.asarray(v, dtype=float)
    n = v.shape[0]
    u = np.sort(v)[::-1]
    cssv = np.cumsum(u) - 1.0
    ind = np.arange(1, n + 1)
    cond = u - cssv / ind > 0
    rho = ind[cond][-1]
    theta = cssv[cond][-1] / float(rho)
    return np.maximum(v - theta, 0.0)


def convex_hull_brier_lower_bound(y: np.ndarray, Q: np.ndarray) -> tuple[float, np.ndarray, float]:
    """Exact analytical lower bound E_min(y; Q) = min_{v in Delta^{k-1}} (1/d) ||Q^T v - y||_2^2.

    Solved via Nesterov-accelerated projected gradient descent on simplex with KKT verification.
    Returns (e_min, v_star, kkt_gap).
    """
    y = np.asarray(y, dtype=float)
    Q = np.asarray(Q, dtype=float)  # (k, d)
    k, d = Q.shape
    A = Q @ Q.T  # (k, k)
    b = Q @ y    # (k,)
    L = float(np.linalg.norm(A, ord=2))
    if L < 1e-15:
        v = np.full(k, 1.0 / k)
        err = float(np.mean((Q.T @ v - y) ** 2))
        return err, v, 0.0
    step = 1.0 / L
    v = np.full(k, 1.0 / k)
    w = v.copy()
    t = 1.0
    for _ in range(4000):
        grad = A @ w - b
        v_next = project_simplex(w - step * grad)
        t_next = 0.5 * (1.0 + math.sqrt(1.0 + 4.0 * t * t))
        w = v_next + ((t - 1.0) / t_next) * (v_next - v)
        if float(np.max(np.abs(v_next - v))) < 1e-12:
            v = v_next
            break
        v = v_next
        t = t_next
    grad = A @ v - b
    # KKT optimality gap on simplex: max_j (v^T grad - grad_j)
    kkt_gap = float(np.max(float(v @ grad) - grad))
    e_min = float(np.mean((Q.T @ v - y) ** 2))
    return e_min, v, max(0.0, kkt_gap)


def exact_auroc(neg_scores: np.ndarray, pos_scores: np.ndarray) -> float | None:
    """AUROC where higher score = positive (different regime); exact Mann-Whitney with ties = 0.5."""
    neg = np.asarray(neg_scores, dtype=float)
    pos = np.asarray(pos_scores, dtype=float)
    n0, n1 = len(neg), len(pos)
    if n0 == 0 or n1 == 0:
        return None
    # Exact tie-aware rank sum
    all_s = np.concatenate([neg, pos])
    order = np.argsort(all_s, kind="mergesort")
    ranks = np.empty(n0 + n1, dtype=float)
    i = 0
    while i < n0 + n1:
        j = i
        while j + 1 < n0 + n1 and all_s[order[j + 1]] == all_s[order[i]]:
            j += 1
        avg_r = 0.5 * (i + j) + 1.0
        ranks[order[i : j + 1]] = avg_r
        i = j + 1
    r_pos = float(np.sum(ranks[n0:]))
    u = r_pos - n1 * (n1 + 1) / 2.0
    return u / float(n0 * n1)


def block_bootstrap_ci(
    family_values: dict[str, float],
    n_boot: int = BOOTSTRAP_N,
    seed: int = BOOTSTRAP_SEED,
) -> dict[str, float | int | None]:
    """Equal-weight mean across semantic SQL families + 95% percentile block-bootstrap CI."""
    vals = np.array([v for v in family_values.values() if v is not None and math.isfinite(v)], dtype=float)
    n = len(vals)
    if n == 0:
        return {"n_families": 0, "mean": None, "ci_lo": None, "ci_hi": None}
    mean_v = float(np.mean(vals))
    if n == 1:
        return {"n_families": 1, "mean": mean_v, "ci_lo": mean_v, "ci_hi": mean_v}
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, n, size=(n_boot, n))
    boot_means = np.mean(vals[idx], axis=1)
    lo, hi = np.percentile(boot_means, [2.5, 97.5])
    return {"n_families": n, "mean": mean_v, "ci_lo": float(lo), "ci_hi": float(hi)}


def center_geometry_diagnostics(centers: np.ndarray, U: np.ndarray) -> dict[str, float]:
    """Mean pairwise center distance (center shrinkage check) & mean membership entropy."""
    k = centers.shape[0]
    if k >= 2:
        dists = [
            float(np.linalg.norm(centers[i] - centers[j]))
            for i in range(k)
            for j in range(i + 1, k)
        ]
        mean_cd = float(np.mean(dists))
        min_cd = float(np.min(dists))
    else:
        mean_cd = min_cd = 0.0
    u_safe = np.clip(U, 1e-15, 1.0)
    ent = float(np.mean(-np.sum(U * np.log(u_safe), axis=1)))
    norm_ent = ent / math.log(k) if k > 1 else 0.0
    return {
        "mean_center_dist": mean_cd,
        "min_center_dist": min_cd,
        "mean_entropy": ent,
        "norm_entropy": norm_ent,
    }
