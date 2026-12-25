#!/usr/bin/env python3
"""Assemble self-contained, SHA-256-verified evidence package dokazi/07-faza2-obuhvat/.

Leaves dokazi/01-06, dokazi/SHA256SUMS, dokazi/MANIFEST.json, and dokazi/verify_thesis_numbers.py
100% untouched.
"""

from __future__ import annotations

import csv
import hashlib
import json
import shutil
import subprocess
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SRC_DIR = Path(__file__).resolve().parent
LIVE_DIR = REPO_ROOT / "local" / "live-faza2-tpch"
PKG_DIR = REPO_ROOT / "dokazi" / "07-faza2-obuhvat"


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> None:
    if PKG_DIR.exists():
        shutil.rmtree(PKG_DIR)
    (PKG_DIR / "protokol").mkdir(parents=True)
    (PKG_DIR / "faza1_offline").mkdir(parents=True)
    (PKG_DIR / "faza2_live").mkdir(parents=True)

    # 1. Copy locked protocol & frozen scalers
    for fn in ("PROTOKOL_FAZA2_SPILL_FREE_TPCH.md", "FAZA2_PROTOCOL_SHA256SUMS", "faza2_scalers_freeze.json"):
        shutil.copy2(SRC_DIR / fn, PKG_DIR / "protokol" / fn)

    # 2. Copy Phase 1 offline expansion reports & structured JSONs
    for fn in ("PHASE1_OFFLINE_REPORT.md", "availability_11d_audit.json", "phase1_results.json", "prefreeze_audits.json"):
        shutil.copy2(SRC_DIR / fn, PKG_DIR / "faza1_offline" / fn)

    # 3. Copy Phase 2 live results, manifests, pilot & restoration audits
    for fn in ("FAZA2_RESULTS_SUMMARY.md", "faza2_results.json", "faza2_main_11d_raw.csv"):
        shutil.copy2(SRC_DIR / fn, PKG_DIR / "faza2_live" / fn)
    for src_p, dst_fn in (
        (LIVE_DIR / "before_cluster_state.json", "before_cluster_state.json"),
        (LIVE_DIR / "setup_manifest.json", "setup_manifest.json"),
        (LIVE_DIR / "restoration_verified.json", "restoration_verified.json"),
        (LIVE_DIR / "pilot" / "pilot_mechanism_audit.json", "pilot_mechanism_audit.json"),
        (LIVE_DIR / "pilot" / "pilot_mechanism_audit_v1_pre_fix.json", "pilot_mechanism_audit_v1_pre_fix.json"),
        (LIVE_DIR / "main" / "campaign_plan.json", "campaign_plan.json"),
        (LIVE_DIR / "main" / "block_audits.json", "block_audits.json"),
    ):
        shutil.copy2(src_p, PKG_DIR / "faza2_live" / dst_fn)

    # 4. Build FAZA2_TRACE_INDEX.csv for all 168 main + 56 pilot tarballs
    idx_rows = []
    tot_bytes = 0
    for split, root_runs in (("main", LIVE_DIR / "main" / "runs"), ("pilot", LIVE_DIR / "pilot" / "runs")):
        for rdir in sorted(root_runs.iterdir()):
            tar_p = rdir / "capture.tar.gz"
            sha_p = rdir / "archive.sha256"
            if not tar_p.exists():
                continue
            digest = sha_p.read_text(encoding="utf-8").split()[0] if sha_p.exists() else sha256_file(tar_p)
            sz = tar_p.stat().st_size
            tot_bytes += sz
            idx_rows.append({
                "split": split,
                "run_tag": rdir.name,
                "relative_archive_path": str(tar_p.relative_to(REPO_ROOT)),
                "size_bytes": sz,
                "sha256": digest,
            })
    assert sum(1 for r in idx_rows if r["split"] == "main") == 168
    assert sum(1 for r in idx_rows if r["split"] == "pilot") == 56

    with (PKG_DIR / "faza2_live" / "FAZA2_TRACE_INDEX.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["split", "run_tag", "relative_archive_path", "size_bytes", "sha256"])
        w.writeheader()
        w.writerows(idx_rows)

    # 5. Write pure-stdlib verifier verify_faza2_obuhvat.py
    verifier_code = '''#!/usr/bin/env python3
"""Pure Python 3 stdlib verifier for dokazi/07-faza2-obuhvat/ (Phase 1 offline + Phase 2 live)."""

from __future__ import annotations

import csv
import hashlib
import json
import sys
from pathlib import Path

PKG = Path(__file__).resolve().parent


def check_close(name: str, got: float, exp: float, tol: float = 1e-3) -> None:
    assert abs(got - exp) <= tol, f"MISMATCH {name}: got={got}, expected={exp} (tol={tol})"


def main() -> None:
    # 1. Verify SHA256SUMS of all package files
    sha_lines = [ln.strip() for ln in (PKG / "SHA256SUMS").read_text(encoding="utf-8").splitlines() if ln.strip()]
    for ln in sha_lines:
        exp, rel = ln.split("  ", 1)
        got = hashlib.sha256((PKG / rel).read_bytes()).hexdigest()
        assert got == exp, f"SHA256 mismatch for {rel}: {got} != {exp}"

    # 2. Phase 1 offline checks
    p1 = json.loads((PKG / "faza1_offline" / "phase1_results.json").read_text(encoding="utf-8"))
    pf = json.loads((PKG / "faza1_offline" / "prefreeze_audits.json").read_text(encoding="utf-8"))
    avail = json.loads((PKG / "faza1_offline" / "availability_11d_audit.json").read_text(encoding="utf-8"))

    assert avail["offline_all"]["level_1_raw_paths"]["n_raw_paths"] == 3947
    assert avail["offline_all"]["level_3_canonical_state_paths"]["p_cand_11d_all_reps_observed"] == 1951
    assert avail["live_L1_L2_L3"]["level_3_canonical_state_paths"]["p_cand_11d_all_reps_observed"] == 324

    # 5-group ablation & equal-group weights (zscore)
    ab = p1["analysis_1_group_ablation_and_weights"]["zscore"]["variants"]
    check_close("D1 full_8D_eq_coord", ab["full_8D_eq_coord"]["d1_dev"]["family_auroc"]["mean"], 0.9766)
    check_close("D1 full_8D_eq_group", ab["full_8D_eq_group"]["d1_dev"]["family_auroc"]["mean"], 0.9756)
    check_close("L2 full_8D_eq_group", ab["full_8D_eq_group"]["l2_prospective"]["scale_only_P2_vs_P3"], 0.9710)
    check_close("L2 minus_G2", ab["minus_G2_materialization"]["l2_prospective"]["scale_only_P2_vs_P3"], 0.5217)
    check_close("L2 minus_G3 skew", ab["minus_G3_distribution"]["l2_prospective"]["by_mechanism_vs_P2_scale"]["skew_vs_unif"]["auroc_vs_P2_scale"], 0.0833)
    check_close("L2 minus_G4 rep", ab["minus_G4_exchange"]["l2_prospective"]["by_mechanism_vs_P2_scale"]["coloc_vs_rep"]["auroc_vs_P2_scale"], 0.5000)

    # S+ without spill coordinates
    sp_d1 = pf["audit_2_Splus_no_spill"]["D1_S+_P2_scale_vs_P3_nonspill"]["methods"]
    check_close("D1 S+ 8D_no_spill", sp_d1["P_core_8D_no_spill"]["auroc"], 0.9668)
    check_close("D1 S+ 8D_no_spill Sep", sp_d1["P_core_8D_no_spill"]["Sep"], 105.23, tol=0.1)
    sp_l2 = pf["audit_2_Splus_no_spill"]["L2_S+_EXTERNAL_S0_P2_scale_ref_vs_P3_nonspill"]["methods"]
    check_close("L2 S+ 8D_no_spill", sp_l2["P_core_8D_no_spill"]["auroc"], 0.8333)

    # D1 P2 decomposition
    dec = pf["audit_3_D1_P2_decomposition"]["by_structural_category"]
    assert dec["scan_strategy_changed"]["n"] == 84
    assert dec["index_or_bitmap_vs_seq_flip"]["n"] == 66
    check_close("D1 P2 data_scale 11D-BRg Sep", dec["controlled_data_scale_only"]["Sep_11D_BRg_vs_all_P3"], 19.23, tol=0.1)

    # 3. Phase 2 live checks (168 runs, 0 spills, exact A-B-C-D scores)
    f2 = json.loads((PKG / "faza2_live" / "faza2_results.json").read_text(encoding="utf-8"))
    dq = f2["data_quality_audit"]
    assert dq["n_measured_executions"] == 168
    assert dq["n_raw_paths"] == 504
    assert dq["n_spills_any_layer"] == 0
    assert dq["unobserved_11d_raw_paths"] == 0
    assert dq["undrained_fdw_raw_paths"] == 0

    ez = f2["evaluation"]["zscore"]
    check_close("F2 B0 Prim4", ez["B0_time_fdw"]["primary_4_scenarios_overall"]["family_mean_triplet_rate"], 0.3542)
    check_close("F2 B1-11D Prim4", ez["B1_match_11D"]["primary_4_scenarios_overall"]["family_mean_triplet_rate"], 0.7292)
    check_close("F2 B2-8D Prim4", ez["B2_match_8D"]["primary_4_scenarios_overall"]["family_mean_triplet_rate"], 0.2639)
    check_close("F2 B2-11D Prim4", ez["B2_match_11D"]["primary_4_scenarios_overall"]["family_mean_triplet_rate"], 0.4861)
    check_close("F2 8D Prim4", ez["P_core_8D_eq_coord"]["primary_4_scenarios_overall"]["family_mean_triplet_rate"], 0.2500)
    check_close("F2 11D-BRg Prim4", ez["P_cand_11D_BRg_eq_coord"]["primary_4_scenarios_overall"]["family_mean_triplet_rate"], 0.9792)
    check_close("F2 11D-BRg D_width Sep", ez["P_cand_11D_BRg_eq_coord"]["by_scenario"]["D_width"]["Sep"], 64.14, tol=0.1)
    check_close("F2 11D-BW D_width Sep", ez["P_cand_11D_BW_eq_coord"]["by_scenario"]["D_width"]["Sep"], 16.19, tol=0.1)
    check_close("F2 8D C_skew", ez["P_core_8D_eq_coord"]["by_scenario"]["C_skew"]["family_mean_triplet_rate"], 1.0000)
    check_close("F2 8D DF1", ez["P_core_8D_eq_coord"]["by_scenario"]["D_g5_filter"]["family_mean_triplet_rate"], 1.0000)
    check_close("F2 8D DF2", ez["P_core_8D_eq_coord"]["by_scenario"]["D_g5_fetch"]["family_mean_triplet_rate"], 1.0000)
    check_close("F2 KM-hard K6 C_skew", ez["frozen_v11_KM_hard_K6"]["by_scenario"]["C_skew"]["family_mean_triplet_rate"], 0.3333)
    check_close("F2 KM-soft K6 C_skew", ez["frozen_v11_KM_soft_K6"]["by_scenario"]["C_skew"]["family_mean_triplet_rate"], 1.0000)
    check_close("F2 KM-hard K6 DF2", ez["frozen_v11_KM_hard_K6"]["by_scenario"]["D_g5_fetch"]["family_mean_triplet_rate"], 0.0000)
    check_close("F2 KM-soft K6 DF2", ez["frozen_v11_KM_soft_K6"]["by_scenario"]["D_g5_fetch"]["family_mean_triplet_rate"], 1.0000)

    # Restoration & equivalence checks
    rest = json.loads((PKG / "faza2_live" / "restoration_verified.json").read_text(encoding="utf-8"))
    assert rest["all_verified"] is True
    setup = json.loads((PKG / "faza2_live" / "setup_manifest.json").read_text(encoding="utf-8"))
    assert len(setup["equivalence_28_pairs"]) == 28
    assert all(v["exact_match"] for v in setup["equivalence_28_pairs"].values())

    with (PKG / "faza2_live" / "FAZA2_TRACE_INDEX.csv").open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 224

    print(f"ALL 07-faza2-obuhvat CHECKS PASSED! ({len(sha_lines)} SHA-256 files, 224 indexed archives, 0 spills)")


if __name__ == "__main__":
    main()
'''
    (PKG_DIR / "verify_faza2_obuhvat.py").write_text(verifier_code, encoding="utf-8")
    (PKG_DIR / "verify_faza2_obuhvat.py").chmod(0o755)

    # 6. Write README.md and PROVENANCE.json
    readme = f"""# Dokazni paket `07-faza2-obuhvat` — Doprinos fizičkih grupa (RQ4) i namjenski spill-free benchmark obuhvata (8D vs 11D)

Ovaj paket dokumentuje završnu eksperimentalnu dopunu rada:
1. **Faza 1 (`faza1_offline/`):** ablacija 5 fizičkih grupa i kontrola jednakih grupnih težina (RQ4), analiza bez spilla (`S0`) i uz stalni spill (`S+`, uključujući varijantu bez svih spill koordinata `8D_no_spill`), empirijska dekompozicija pada `D1_dev Sep` (`27,43× → 7,92×`) i arhivska revizija FDW koordinata.
2. **Faza 2 (`protokol/` i `faza2_live/`):** zaključani protokol `v2.0-frozen`, zamrznuti `D1_dev` skaleri (`faza2_scalers_freeze.json`, bez refita i bez treniranja `11D` prototipova), odvojeni tehnički pilot (`56` stanja) i prospektivna spill-free TPC-H-inspirisana kampanja (**`168`** mjerenih izvršenja = `144` osnovnog panela `A–D` + `24` FDW-G5 kontrola, **`0`** privremenih upisa na disk, potpuna obnova svih 10 čvorova).

Sirove arhive (`168` glavnih + `56` pilotskih = `224` arhive, `{tot_bytes / (1024*1024):.1f} MiB`) indeksirane su SHA-256 sumama u `faza2_live/FAZA2_TRACE_INDEX.csv`.

## Provjera integriteta

```sh
(cd dokazi/07-faza2-obuhvat && sha256sum -c SHA256SUMS)
python3 dokazi/07-faza2-obuhvat/verify_faza2_obuhvat.py
```
"""
    (PKG_DIR / "README.md").write_text(readme, encoding="utf-8")

    prov = {
        "package_id": "07-faza2-obuhvat",
        "created_at_unix": time.time(),
        "protocol_version": "faza2-v2.0-frozen",
        "untouched_packages": ["01-tehnicka-validacija", "02-h4-kompaktan-izlaz", "03-h1-pokazatelji", "04-h2-grupisanje", "05-h3-ponavljanje", "06-reprezentacije-v1"],
        "n_indexed_raw_archives": len(idx_rows),
        "n_main_archives": 168,
        "n_pilot_archives": 56,
        "raw_archives_total_bytes": tot_bytes,
        "new_11d_prototypes_trained": False,
    }
    (PKG_DIR / "PROVENANCE.json").write_text(json.dumps(prov, indent=2) + "\n", encoding="utf-8")

    # 7. Write SHA256SUMS for every file in PKG_DIR except SHA256SUMS itself
    all_files = sorted(p for p in PKG_DIR.rglob("*") if p.is_file() and p.name != "SHA256SUMS")
    sha_lines = [f"{sha256_file(p)}  {p.relative_to(PKG_DIR).as_posix()}" for p in all_files]
    (PKG_DIR / "SHA256SUMS").write_text("\n".join(sha_lines) + "\n", encoding="utf-8")
    print(f"Packaged dokazi/07-faza2-obuhvat/ with {len(all_files)} checksummed files ({tot_bytes/(1024*1024):.1f} MiB raw archives indexed).")


if __name__ == "__main__":
    main()
