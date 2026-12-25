#!/usr/bin/env python3
"""Offline stdlib-only verifier for dokazi/06-reprezentacije-v1/.

Level 1 verification: checks SHA-256 integrity of packaged artifacts and frozen
locks, then verifies every key numerical claim cited in Chapters 5, 7, 9, 10,
11, 12, 13, frontmatter, and Appendix B of the thesis without requiring third-party
Python packages or multi-gigabyte raw trace archives.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_sha_file(sha_path: Path, base_dir: Path) -> int:
    count = 0
    for raw in sha_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        expected, rel = line.split(None, 1)
        target = base_dir / rel.strip()
        assert target.is_file(), f"Missing file in {sha_path.name}: {target}"
        actual = sha256_file(target)
        assert actual == expected, f"SHA-256 mismatch for {rel}: expected {expected}, got {actual}"
        count += 1
    return count


def approx(actual: float, expected: float, tol: float = 1e-4, label: str = "") -> None:
    if not math.isclose(actual, expected, abs_tol=tol, rel_tol=0.0):
        raise AssertionError(f"{label}: expected {expected}, got {actual} (tol={tol})")


def main() -> int:
    # 1. Integrity checks
    n_pkg = check_sha_file(ROOT / "SHA256SUMS", ROOT)
    n_p10 = check_sha_file(ROOT / "protokol/PROTOCOL_SHA256SUMS", ROOT / "protokol")
    n_p11 = check_sha_file(ROOT / "protokol/PROTOCOL_V1_1_SHA256SUMS", ROOT / "protokol")
    n_m10 = check_sha_file(ROOT / "modeli/MODEL_FREEZE.sha256", ROOT / "modeli")
    n_m11 = check_sha_file(ROOT / "modeli/MODEL_FREEZE_V1_1.sha256", ROOT / "modeli")
    assert (n_p10, n_p11, n_m10, n_m11) == (4, 1, 1, 1)
    print(f"[OK] SHA-256 locks verified: {n_pkg} package files + 7 frozen protocol/model locks")

    # 2. Inventory & extended T_c regression gate (Ch. 5 & Ch. 7)
    reg = json.loads((ROOT / "inventar/regression_audit.json").read_text(encoding="utf-8"))
    assert reg["n_executions"] == 1962
    assert reg["n_paths"] == 3947
    assert reg["checks"]["tc_decomposition"] == {"checked": 3947, "mismatch": 0}
    assert reg["checks"]["internal_stage_uniqueness"] == {"paths_checked": 557, "issues": 0}
    assert reg["checks"]["exchange_partition"] == {
        "intermediate_exchange": 293, "repartition": 241, "broadcast": 52, "unknown": 0, "inconsistent": 0
    }
    assert reg["checks"]["isf_identity"]["checked"] == 3923
    assert reg["checks"]["isf_identity"]["max_abs_err"] < 5e-7
    assert reg["checks"]["tw_max_over_w_safety"]["failures"] == 0
    assert reg["checks"]["p_core_availability"]["p_core_8d"] == {
        "observed": 3923, "undefined_zero_denominator": 8, "missing": 16
    }
    assert reg["checks"]["semantic_family_splits"]["D1_dev"] == 20
    assert reg["checks"]["semantic_family_splits"]["total_distinct_semantic_families"] == 54
    print("[OK] Pre-flight inventory & extended T_c regression gate (8/8 checks)")

    # 3. Offline H1 (strict common intersection n=1180, nf=8) & H1b (Ch. 9)
    h1 = json.loads((ROOT / "rezultati_offline/h1_offline_results.json").read_text(encoding="utf-8"))
    h3a = json.loads((ROOT / "rezultati_offline/h3_verdict_audit_v1_0_and_v1_1.json").read_text(encoding="utf-8"))
    assert h1["D1_dev_summary"]["n_state_paths"] == 1184
    assert h1["D1_dev_summary"]["n_semantic_families"] == 20
    ci1180 = h3a["h1_common_intersection_audit"]
    assert ci1180["n_d1_common"] == 1180
    assert ci1180["n_families_with_both_P2_and_P3"] == 8
    assert ci1180["p2_p3_p4_identical_between_1184_and_1180"] is True

    h1_med_s = ci1180["strict_common_1180_results"]["median_iqr"]["summary"]
    h1_z_s = ci1180["strict_common_1180_results"]["zscore"]["summary"]
    approx(h1_med_s["B0_time_fdw"]["P2_vs_P3"]["mean"], 0.7657, 2e-4, "H1 B0 med 1180")
    approx(h1_med_s["B1_match_8D"]["P2_vs_P3"]["mean"], 0.2925, 2e-4, "H1 B1 med 1180")
    approx(h1_med_s["B2_match_8D"]["P2_vs_P3"]["mean"], 0.9664, 2e-4, "H1 B2 med 1180")
    approx(h1_med_s["B3_match_8D"]["P2_vs_P3"]["mean"], 0.9509, 2e-4, "H1 B3 med 1180")
    approx(h1_z_s["B3_match_8D"]["P2_vs_P3"]["mean"], 0.9766, 2e-4, "H1 B3 zscore 1180")
    approx(h1_z_s["B2_match_8D"]["P2_vs_P3"]["mean"], 0.9602, 2e-4, "H1 B2 zscore 1180")
    approx(h1_z_s["B3_match_8D"]["Sep_P3_over_P2"], 27.43, 0.05, "H1 B3 zscore Sep")
    approx(h1_z_s["B2_match_8D"]["Sep_P3_over_P2"], 3.40, 0.05, "H1 B2 zscore Sep")
    print("[OK] Offline H1a (strict n=1180, nf=8) & H1b metrics verified")

    # 4. Offline H2 2x2 ablation & learned K=6 prototypes (Ch. 10)
    h2 = json.loads((ROOT / "rezultati_offline/h2_offline_results.json").read_text(encoding="utf-8"))
    p10 = h2["H2_primary_P_core_8D_m2"]["primary_H2"]
    approx(p10["Delta_H2_FCMsoft_minus_KMhard_mixed_K246"]["mean"], -0.0093, 2e-4, "H2 v1.0 primary delta")
    approx(p10["Decomp_soft_decoding_KMsoft_minus_KMhard_mixed_K246"]["mean"], -0.0032, 2e-4, "H2 v1.0 soft decoding")
    approx(p10["Decomp_centers_FCMsoft_minus_KMsoft_mixed_K246"]["mean"], -0.0061, 2e-4, "H2 v1.0 FCM centers")
    approx(p10["MAE_FCMsoft_minus_KMhard_K246"]["mean"], 0.2044, 2e-4, "H2 v1.0 MAE delta")
    p11 = h2["H2_sensitivity_zscore"]["primary_H2"]
    approx(p11["Delta_H2_FCMsoft_minus_KMhard_mixed_K246"]["mean"], 0.0141, 2e-4, "H2 v1.1 primary delta")

    protos = json.loads((ROOT / "modeli/learned_prototypes_k6.json").read_text(encoding="utf-8"))
    km6_v11 = protos["v1_1_zscore"]["methods"]["km"]["clusters"]
    assert len(km6_v11) == 6
    assert sum(c["n_dominant"] for c in km6_v11) == 1180
    assert km6_v11[2]["n_dominant"] == 723
    approx(km6_v11[2]["semantic_profile_core"]["regional_spill_present"], 0.9723, 2e-4, "v1.1 C2 reg_spill")
    assert km6_v11[4]["n_dominant"] == 70
    approx(km6_v11[4]["semantic_profile_core"]["repartition_present"], 1.0000, 1e-4, "v1.1 C4 rep")
    print("[OK] Offline H2 2x2 ablation & K=6 learned prototypes verified")

    # 5. Offline H3 verdict audit (Ch. 11)
    h3_v11 = h3a["h3_retro_verdicts"]["v1_1_zscore"]["sets"]
    assert h3_v11["D2_retro_topo_r3w6"]["by_K"]["6"]["methods"]["KM-hard"]["ALL"]["verdict"] == "PASS"
    assert h3_v11["D2_retro_topo_r4w2"]["by_K"]["6"]["methods"]["FCM-soft"]["ALL"]["verdict"] == "PASS"
    assert h3_v11["D2_retro_panel_h3_panel"]["by_K"]["6"]["methods"]["KM-hard"]["KNOWN_COMBOS"]["verdict"] == "PASS"
    assert h3_v11["D2_retro_log_logistika"]["by_K"]["12"]["methods"]["KM-soft"]["ALL"]["verdict"] == "PASS"
    assert h3_v11["D2_retro_log_logistika"]["by_K"]["12"]["methods"]["KM-hard"]["ALL"]["verdict"] == "FAIL"
    print("[OK] Offline/retro H3 verdicts verified")

    # 6. Prospective Live L1-L3 + Final Offline Audit (Ch. 9, 10, 11, 12)
    live = json.loads((ROOT / "rezultati_live/live_prospective_results.json").read_text(encoding="utf-8"))
    aud = json.loads((ROOT / "rezultati_live/final_offline_audit.json").read_text(encoding="utf-8"))

    # Audit 1: Rule B JSON consistency
    assert aud["audit_1_rule_b_verification"]["live"]["json_internal_mismatches"] == 0
    assert aud["audit_1_rule_b_verification"]["offline"]["json_internal_mismatches"] == 0

    # Audit 2: Prospective H1 L2
    a2z = aud["audit_2_prospective_h1_l2"]["by_scaler"]["zscore"]
    approx(a2z["B3_match_8D"]["pooled_all_P2_vs_P3"]["auroc"], 0.9855, 1e-4, "L2 B3 pooled")
    approx(a2z["B3_match_8D"]["pooled_scale_only_P2_vs_P3"]["auroc"], 0.9710, 1e-4, "L2 B3 scale-only")
    approx(a2z["B3_match_8D"]["pooled_scale_only_P2_vs_P3"]["sep"], 8.2, 0.1, "L2 B3 scale-only Sep")
    approx(a2z["B2_match_8D"]["pooled_scale_only_P2_vs_P3"]["auroc"], 0.9130, 1e-4, "L2 B2 scale-only")
    approx(a2z["B2_match_8D"]["pooled_scale_only_P2_vs_P3"]["sep"], 2.8, 0.1, "L2 B2 scale-only Sep")
    approx(a2z["B3_match_8D"]["common_fam_weighted_scale_only_P2_vs_P3"], 0.9583, 1e-4, "L2 B3 common nf=2")
    approx(a2z["B2_match_8D"]["common_fam_weighted_scale_only_P2_vs_P3"], 0.8333, 1e-4, "L2 B2 common nf=2")

    # Prospective H3 L2_all verdicts & per-target breakdown
    l2_v11_k12 = live["prospective_H3"]["v1_1_zscore"]["sets"]["L2_all"]["by_K"]["12"]["methods"]
    for m in ("KM-hard", "KM-soft", "FCM-hard", "FCM-soft"):
        assert l2_v11_k12[m]["ALL"]["verdict"] == "FAIL"
    approx(l2_v11_k12["KM-hard"]["ALL"]["famBS"], 0.2793, 1e-4, "L2_all v1.1 K12 KMh")
    approx(l2_v11_k12["KM-soft"]["ALL"]["famBS"], 0.1977, 1e-4, "L2_all v1.1 K12 KMs")
    approx(l2_v11_k12["KM-hard"]["per_target_brier_unweighted"]["worker_spill_present"], 0.0001, 1e-4, "L2 wsp")
    approx(l2_v11_k12["KM-hard"]["per_target_brier_unweighted"]["regional_spill_present"], 0.7837, 1e-4, "L2 rsp")

    # Audit 3: L3 curves & M1_s1 N/A check
    l3c = aud["audit_3_l3_semantics"]["counts"]
    assert l3c["any_spill_reduction"] == 7
    assert l3c["at_least_1_partial_intermediate_step"] == 5
    assert l3c["at_least_2_partial_intermediate_steps"] == 3
    m1s1 = next(c for c in aud["audit_3_l3_semantics"]["curves"] if c["curve_id"] == "M1_s1")
    assert all(v is None for v in m1s1["ordinary_pct_change_phys"]), "M1_s1 ordinary pct must be None (N/A)"
    assert all(v == 0.0 for v in m1s1["sym_rel_delta_phys"]), "M1_s1 sym delta must be 0.0"

    # Audit 4: Effective work_mem across 324 main + 29 pilot
    a4 = aud["audit_4_effective_work_mem_and_execution"]["main_324_guc_audit"]
    assert a4["n_runs"] == 324
    assert a4["regional_node_snapshots_exact_match"] == 324
    assert a4["worker_node_snapshots_exact_match"] == 324
    assert a4["target_backends_pg18_zero_defect_runs"] == 324
    assert a4["collector_bundle_declared_session_settings_exact_match"] == 324
    assert a4["gac_plan_gather_nodes_observed"] == 0
    assert a4["gac_root_spill_runs_observed"] == 0
    assert a4["block_audits_guc_pre_eq_post"] == 16

    # Audit 5: Deterministic 3-target baseline
    a5 = aud["audit_5_deterministic_direct_baseline"]
    assert a5["total_state_paths_checked"] == 2123
    assert a5["total_direct_3t_mismatches"] == 0
    approx(a5["by_dataset"]["L2_all"]["hybrid_4t_with_d1_reg_agg_prev_famBS"], 0.0693, 1e-4, "L2_all hybrid 4t")

    # Audit 6: Semantic family grouping invariance on L2_all
    a6 = aud["audit_6_semantic_family_sensitivity"]["L2_all_sensitivity"]
    for vkey in ("v1_0_frozen", "v1_1_zscore"):
        for scheme, sblock in a6[vkey].items():
            for k_str in ("6", "12"):
                for m in ("KM-hard", "KM-soft", "FCM-hard", "FCM-soft"):
                    assert sblock["by_K"][k_str]["ALL"]["methods"][m]["verdict"] == "FAIL", f"{vkey}/{scheme}/K={k_str}/{m}"

    # 7. Live trace index completeness (324 main + 29 pilot)
    with (ROOT / "rezultati_live/LIVE_TRACE_INDEX.csv").open(encoding="utf-8") as f:
        trows = list(csv.DictReader(f))
    n_main = sum(1 for r in trows if r["phase"] == "main")
    n_pilot = sum(1 for r in trows if r["phase"] == "pilot")
    assert n_main == 324 and n_pilot == 29
    assert all(len(r["sha256"]) == 64 for r in trows)
    print(f"[OK] Prospective L1-L3, Audits 1-6, and LIVE_TRACE_INDEX ({n_main}+{n_pilot} archives) verified")
    print("ALL 06-reprezentacije-v1 CHECKS PASSED!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
