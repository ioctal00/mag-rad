#!/usr/bin/env python3
"""Assemble the self-contained, SHA-256 verified evidence package dokazi/06-reprezentacije-v1/.

Preserves dokazi/01-* through dokazi/05-*, dokazi/SHA256SUMS, dokazi/MANIFEST.json,
and dokazi/verify_thesis_numbers.py 100% untouched.

Captures Git commit, dependency versions, provenance manifest, SHA-256 sums for every
packaged artifact, and LIVE_TRACE_INDEX.csv linking the 324 main + 29 pilot raw
capture.tar.gz archives stored outside Git under local/live-reprezentacije-v1/.
"""

from __future__ import annotations

import csv
import hashlib
import json
import platform
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
REP = REPO / "benchmarks" / "reprezentacije-v1"
LOCAL_LIVE = REPO / "local" / "live-reprezentacije-v1"
DEST = REPO / "dokazi" / "06-reprezentacije-v1"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def git_info() -> dict[str, Any]:
    def _run(cmd: list[str]) -> str:
        return subprocess.check_output(cmd, cwd=REPO, text=True).strip()

    return {
        "head_commit": _run(["git", "rev-parse", "HEAD"]),
        "branch": _run(["git", "rev-parse", "--abbrev-ref", "HEAD"]),
        "base_commit_main": _run(["git", "rev-parse", "main"]),
        "status_note": "Package assembled on branch novi-eksperimenti at closure of experimental phase (zero live reruns, zero retraining).",
    }


def dep_versions() -> dict[str, Any]:
    pkgs: dict[str, str | None] = {}
    for mod in ("numpy", "scipy", "pandas", "sklearn"):
        try:
            m = __import__(mod)
            pkgs[mod] = getattr(m, "__version__", "unknown")
        except Exception:
            pkgs[mod] = None
    return {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "packages": pkgs,
        "verification_script_requires": "Python 3 standard library only (zero third-party dependencies)",
    }


def build_live_trace_index(out_csv: Path) -> dict[str, Any]:
    """Index all 324 main + 29 pilot capture.tar.gz archives with byte sizes & SHA-256."""
    rows: list[dict[str, Any]] = []
    total_bytes = 0

    # Main 324 runs
    plan = json.loads((LOCAL_LIVE / "main" / "campaign_plan.json").read_text(encoding="utf-8"))
    # Map run_id -> metadata from campaign_plan
    run_meta: dict[str, dict[str, Any]] = {}
    for blk in plan.get("blocks", []):
        bname = blk.get("block_id", "")
        for item in blk.get("runs", []):
            run_meta[item["run_id"]] = {
                "block_id": bname,
                "panel": item.get("panel", ""),
                "state_id": item.get("state_id", ""),
                "rep": item.get("rep", ""),
                "logical_question_id": item.get("logical_question_id", ""),
            }

    main_runs_dir = LOCAL_LIVE / "main" / "runs"
    main_count = 0
    for run_dir in sorted(main_runs_dir.iterdir()):
        if not run_dir.is_dir():
            continue
        tar_p = run_dir / "capture.tar.gz"
        if not tar_p.exists():
            continue
        main_count += 1
        sz = tar_p.stat().st_size
        total_bytes += sz
        meta = run_meta.get(run_dir.name, {})
        # Fallback to intent.json if needed
        if not meta.get("panel") and (run_dir / "intent.json").exists():
            ij = json.loads((run_dir / "intent.json").read_text(encoding="utf-8"))
            meta = {
                "block_id": ij.get("block_id", ""),
                "panel": ij.get("panel", ""),
                "state_id": ij.get("state_id", ""),
                "rep": ij.get("rep", ""),
                "logical_question_id": ij.get("logical_question_id", ""),
            }
        rows.append({
            "phase": "main",
            "archive_id": run_dir.name,
            "block_id": meta.get("block_id", ""),
            "panel": meta.get("panel", ""),
            "state_id": meta.get("state_id", ""),
            "rep": meta.get("rep", ""),
            "logical_question_id": meta.get("logical_question_id", ""),
            "relative_archive_path": str(tar_p.relative_to(LOCAL_LIVE)),
            "bytes": sz,
            "sha256": sha256_file(tar_p),
        })

    # Pilot 29 probes
    pilot_dir = LOCAL_LIVE / "pilot"
    pilot_count = 0
    for pdir in sorted(pilot_dir.iterdir()):
        if not pdir.is_dir():
            continue
        tar_p = pdir / "capture.tar.gz"
        if not tar_p.exists():
            continue
        pilot_count += 1
        sz = tar_p.stat().st_size
        total_bytes += sz
        rows.append({
            "phase": "pilot",
            "archive_id": pdir.name,
            "block_id": "pilot",
            "panel": pdir.name.split("_")[0],
            "state_id": pdir.name,
            "rep": 1,
            "logical_question_id": "",
            "relative_archive_path": str(tar_p.relative_to(LOCAL_LIVE)),
            "bytes": sz,
            "sha256": sha256_file(tar_p),
        })

    assert main_count == 324, f"Expected 324 main tarballs, got {main_count}"
    assert pilot_count == 29, f"Expected 29 pilot tarballs, got {pilot_count}"

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "phase", "archive_id", "block_id", "panel", "state_id", "rep",
        "logical_question_id", "relative_archive_path", "bytes", "sha256",
    ]
    with out_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)

    return {
        "main_archives": main_count,
        "pilot_archives": pilot_count,
        "total_archives": len(rows),
        "total_bytes": total_bytes,
        "total_gib": round(total_bytes / (1024 ** 3), 3),
    }


def main() -> None:
    if DEST.exists():
        shutil.rmtree(DEST)
    DEST.mkdir(parents=True)

    # Exact copy plan: (source_path, dest_rel_path)
    copies: list[tuple[Path, str]] = [
        # Protokol (v1.0-frozen + v1.1-zscore)
        (REP / "protokol/regime_definition.md", "protokol/regime_definition.md"),
        (REP / "protokol/experiment_protocol.md", "protokol/experiment_protocol.md"),
        (REP / "protokol/live_manifest.md", "protokol/live_manifest.md"),
        (REP / "protokol/implementation_manifest.md", "protokol/implementation_manifest.md"),
        (REP / "protokol/PROTOCOL_SHA256SUMS", "protokol/PROTOCOL_SHA256SUMS"),
        (REP / "protokol/protocol_v1_1_addendum.md", "protokol/protocol_v1_1_addendum.md"),
        (REP / "protokol/PROTOCOL_V1_1_SHA256SUMS", "protokol/PROTOCOL_V1_1_SHA256SUMS"),
        # Inventar & pre-flight regression
        (REP / "inventar/execution_inventory.csv", "inventar/execution_inventory.csv"),
        (REP / "inventar/path_inventory.csv", "inventar/path_inventory.csv"),
        (REP / "inventar/regime_coverage.csv", "inventar/regime_coverage.csv"),
        (REP / "inventar/pair_manifest.csv", "inventar/pair_manifest.csv"),
        (REP / "inventar/feature_contract.md", "inventar/feature_contract.md"),
        (REP / "inventar/coverage_report.md", "inventar/coverage_report.md"),
        (REP / "cjevovod/regression_audit.json", "inventar/regression_audit.json"),
        # Zamrznuti modeli & K=6 prototipovi
        (REP / "cjevovod/model_freeze.json", "modeli/model_freeze.json"),
        (REP / "cjevovod/MODEL_FREEZE.sha256", "modeli/MODEL_FREEZE.sha256"),
        (REP / "cjevovod/model_freeze_v1_1_zscore.json", "modeli/model_freeze_v1_1_zscore.json"),
        (REP / "cjevovod/MODEL_FREEZE_V1_1.sha256", "modeli/MODEL_FREEZE_V1_1.sha256"),
        (REP / "cjevovod/rezultati_offline/learned_prototypes_k6.json", "modeli/learned_prototypes_k6.json"),
        # Offline rezultati
        (REP / "cjevovod/rezultati_offline/h1_offline_results.json", "rezultati_offline/h1_offline_results.json"),
        (REP / "cjevovod/rezultati_offline/h2_offline_results.json", "rezultati_offline/h2_offline_results.json"),
        (REP / "cjevovod/rezultati_offline/h3_retro_results.json", "rezultati_offline/h3_retro_results.json"),
        (REP / "cjevovod/rezultati_offline/h3_verdict_audit_v1_0_and_v1_1.json", "rezultati_offline/h3_verdict_audit_v1_0_and_v1_1.json"),
        (REP / "cjevovod/rezultati_offline/h3_verdict_audit_tables.md", "rezultati_offline/h3_verdict_audit_tables.md"),
        (REP / "cjevovod/OFFLINE_RESULTS_SUMMARY.md", "rezultati_offline/OFFLINE_RESULTS_SUMMARY.md"),
        # Live prospektivni rezultati & operativni auditi
        (REP / "cjevovod/rezultati_live/live_prospective_results.json", "rezultati_live/live_prospective_results.json"),
        (REP / "cjevovod/rezultati_live/final_offline_audit.json", "rezultati_live/final_offline_audit.json"),
        (REP / "cjevovod/LIVE_RESULTS_SUMMARY.md", "rezultati_live/LIVE_RESULTS_SUMMARY.md"),
        (LOCAL_LIVE / "main/campaign_plan.json", "rezultati_live/campaign_plan.json"),
        (LOCAL_LIVE / "main/block_audits.json", "rezultati_live/block_audits.json"),
        (LOCAL_LIVE / "setup_manifest.json", "rezultati_live/setup_manifest.json"),
        (LOCAL_LIVE / "before_cluster_state.json", "rezultati_live/before_cluster_state.json"),
        (LOCAL_LIVE / "restoration_verified.json", "rezultati_live/restoration_verified.json"),
    ]

    pilot_audit = LOCAL_LIVE / "pilot" / "pilot_mechanism_audit.json"
    if pilot_audit.exists():
        copies.append((pilot_audit, "rezultati_live/pilot_mechanism_audit.json"))

    file_records: list[dict[str, Any]] = []
    for src, rel in copies:
        assert src.exists(), f"Missing source file: {src}"
        dst = DEST / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        file_records.append({
            "path": rel,
            "source": str(src.relative_to(REPO)),
            "bytes": dst.stat().st_size,
            "sha256": sha256_file(dst),
        })

    # Index 324 main + 29 pilot raw archives
    trace_index_rel = "rezultati_live/LIVE_TRACE_INDEX.csv"
    trace_index_path = DEST / trace_index_rel
    trace_stats = build_live_trace_index(trace_index_path)
    file_records.append({
        "path": trace_index_rel,
        "source": "generated from local/live-reprezentacije-v1/{main/runs,pilot}/*/capture.tar.gz",
        "bytes": trace_index_path.stat().st_size,
        "sha256": sha256_file(trace_index_path),
    })

    # Write PROVENANCE.json
    provenance = {
        "package_id": "dokazi/06-reprezentacije-v1",
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git": git_info(),
        "environment": dep_versions(),
        "experimental_closure_statement": (
            "Experimental phase closed prior to manuscript integration. "
            "No additional live runs, no v1.2 retraining, no rebalancing on L1-L3, "
            "and no post-hoc alteration of hypothesis thresholds."
        ),
        "historical_packages_policy": {
            "01-tehnicka-validacija": "ACTIVE source of truth for Part 1 (Chapter 6 and Appendix B.1); unaffected by legacy T_c omission.",
            "02-h4-kompaktan-izlaz": "ACTIVE source of truth for H4 (Chapter 8); unaffected by legacy T_c omission.",
            "03-h1-pokazatelji": "HISTORICAL REFERENCE (exploratory/initial H1 phase; individual probes unaffected, merged legacy scripts partially affected by T_c omission).",
            "04-h2-grupisanje": "HISTORICAL REFERENCE (exploratory/initial H2 phase; path-clustering-v2 and h2-offline-sensitivity-v1 affected by legacy regional_plan-only T_c omission on corpus/mixture).",
            "05-h3-ponavljanje": "HISTORICAL REFERENCE (initial H3 controlled panel; raw traces remain part of D2_retro_panel_h3_panel; 0 internal spills on h3_panel itself, legacy projected 6D model superseded by 06-reprezentacije-v1).",
            "06-reprezentacije-v1": "ACTIVE source of truth for Part 2 unified protocol (Chapters 7, 9, 10, 11, 12, 13, Appendix B.2/B.3), extended T_c = T_c_outer + T_c_internal, frozen v1.0 & v1.1 models, offline D1/D2, and prospective live L1-L3.",
        },
        "reproducibility_levels": {
            "level_1_result_verification": {
                "description": "Verify SHA-256 integrity of all packaged artifacts, frozen protocol/model lockfiles, and every numerical claim in Chapters 5, 7, 9, 10, 11, 12, 13, and Appendix B using only Python 3 stdlib.",
                "requires_external_archives": False,
                "commands": [
                    "(cd dokazi/06-reprezentacije-v1 && sha256sum -c SHA256SUMS)",
                    "python3 dokazi/06-reprezentacije-v1/verify_reprezentacije_v1.py",
                ],
            },
            "level_2_full_raw_reproduction": {
                "description": "Re-extract inventories from external multi-gigabyte offline archives (~2.5 GiB under ~/eldin/ archive) and 324+29 live capture.tar.gz archives (1.9 GiB under local/live-reprezentacije-v1/), refit frozen models on D1_dev, and re-run prospective evaluation + final offline audit.",
                "requires_external_archives": True,
                "external_live_archive_summary": trace_stats,
                "commands": [
                    "python3 benchmarks/reprezentacije-v1/inventar/build_inventory.py",
                    "python3 benchmarks/reprezentacije-v1/cjevovod/verify_inventory_regression.py",
                    "python3 benchmarks/reprezentacije-v1/cjevovod/run_h1_offline.py",
                    "python3 benchmarks/reprezentacije-v1/cjevovod/run_h2_offline.py",
                    "python3 benchmarks/reprezentacije-v1/cjevovod/freeze_and_run_h3_retro.py",
                    "python3 benchmarks/reprezentacije-v1/cjevovod/audit_and_freeze_v1_1.py",
                    "python3 benchmarks/reprezentacije-v1/live/evaluate_live_prospective.py",
                    "python3 benchmarks/reprezentacije-v1/cjevovod/run_final_offline_audit.py",
                    "python3 benchmarks/reprezentacije-v1/cjevovod/extract_prototypes_k6.py",
                ],
            },
        },
        "files": file_records,
    }
    prov_path = DEST / "PROVENANCE.json"
    prov_path.write_text(json.dumps(provenance, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(f"Copied {len(file_records)} artifacts into {DEST}")
    print(f"Indexed live archives: {trace_stats}")


if __name__ == "__main__":
    main()
