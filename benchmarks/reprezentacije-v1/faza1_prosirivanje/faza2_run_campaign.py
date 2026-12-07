#!/usr/bin/env python3
"""Phase 2 Main Live Campaign Runner (56 states x 3 reps = 168 measured runs: 144 primary + 24 FDW-G5 ctrl).

Strictly obeys PROTOKOL_FAZA2_SPILL_FREE_TPCH.md (v2.0-frozen) & citracer-experiments skill:
  - Verifies FAZA2_PROTOCOL_SHA256SUMS before starting
  - Strictly separate from pilot/ (writes to local/live-faza2-tpch/main/)
  - Deterministic full randomization across strategies, scenarios, and scales (seed=20261126)
  - 1 warmup + 3 measured repetitions per unique state
  - Safe calculated spill-free memory settings verified on fresh connections before & after
  - Fully resumable via per-run archive.sha256 + controller label reconciliation
  - Automatic full cluster restoration + exact verification against before_cluster_state.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
PROTO_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT / "benchmarks" / "reprezentacije-v1" / "live"))
sys.path.insert(0, str(PROTO_DIR))

import live_common as lc  # noqa: E402
import faza2_common as f2  # noqa: E402

MAIN_DIR = f2.FAZA2_DIR / "main"
PLAN_SEED = 20261126


def verify_protocol_lock() -> None:
    proc = subprocess.run(
        ["sha256sum", "-c", "FAZA2_PROTOCOL_SHA256SUMS"],
        cwd=str(PROTO_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Protocol lockfile check FAILED!\n{proc.stdout}\n{proc.stderr}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-cleanup", action="store_true", help="Keep faza2 schemas after run")
    parser.add_argument("--cleanup-only", action="store_true", help="Only restore cluster & verify")
    args = parser.parse_args()

    if args.cleanup_only:
        f2.restore_faza2_cluster()
        return

    verify_protocol_lock()
    print("Verified FAZA2_PROTOCOL_SHA256SUMS OK.", flush=True)

    MAIN_DIR.mkdir(parents=True, exist_ok=True)
    states = f2.build_faza2_states()
    rng = random.Random(PLAN_SEED)

    # Pre-generate deterministic randomized schedules for warmups + 3 measured rounds
    warm_order = list(states)
    rng.shuffle(warm_order)
    round_orders: dict[int, list[str]] = {}
    state_map = {s["state_id"]: s for s in states}
    for rep in (1, 2, 3):
        ro = list(states)
        rng.shuffle(ro)
        round_orders[rep] = [s["state_id"] for s in ro]

    plan_doc = {
        "protocol_version": "faza2-v2.0-frozen",
        "protocol_sha256sums_sha256": hashlib.sha256((PROTO_DIR / "FAZA2_PROTOCOL_SHA256SUMS").read_bytes()).hexdigest(),
        "plan_seed": PLAN_SEED,
        "reg_work_mem": f2.REG_WORK_MEM,
        "wrk_work_mem": f2.WRK_WORK_MEM,
        "coord_pool_size": f2.COORD_POOL_SIZE,
        "gac_settings": f2.GAC_SETTINGS,
        "n_primary_states": sum(1 for s in states if s["panel"] == "primary"),
        "n_fdw_g5_ctrl_states": sum(1 for s in states if s["panel"] == "fdw_g5_ctrl"),
        "total_states": len(states),
        "total_measured_runs": len(states) * 3,
        "warmup_order": [s["state_id"] for s in warm_order],
        "round_orders": {str(k): v for k, v in round_orders.items()},
        "states": states,
    }
    lc.atomic_write_json(MAIN_DIR / "campaign_plan.json", plan_doc)

    guc_pre = f2.apply_faza2_gucs(restore=False)
    print(f"Applied & verified pre-run GUCs: coord={guc_pre['eu-coord-1']} worker={guc_pre['eu-worker-1']}", flush=True)

    t0_all = time.time()
    total_measured = len(states) * 3
    done_measured = 0

    with lc.LiveControllerSession(f2.FAZA2_DIR / "campaign.lock") as sess:
        # Round 0: Warmups via direct psql on GAC (warms shared buffers without cluttering RunStore)
        t_warm = time.time()
        n_warm_new = 0
        for s in warm_order:
            wdir = MAIN_DIR / "warmups" / s["state_id"]
            wdir.mkdir(parents=True, exist_ok=True)
            if not (wdir / "warmup.done").exists():
                wsql = (
                    f"SET work_mem = '{f2.GAC_SETTINGS['work_mem']}';\n"
                    f"SET max_parallel_workers_per_gather = '{f2.GAC_SETTINGS['max_parallel_workers_per_gather']}';\n"
                    f"SET hash_mem_multiplier = '{f2.GAC_SETTINGS['hash_mem_multiplier']}';\n"
                    f"SELECT count(*) FROM ({s['sql'].strip().rstrip(';')}) _w;\n"
                )
                out_cnt = lc.psql_exec(f2.GAC_HOST, wsql, timeout=180).strip()
                (wdir / "warmup.done").write_text(f"rows={out_cnt}\n", encoding="utf-8")
                n_warm_new += 1
        print(f"Warmups complete ({len(warm_order)} states, {n_warm_new} executed fresh in {time.time()-t_warm:.1f}s).", flush=True)

        # Rounds 1..3: Fully randomized measured runs (strategies, scenarios, and scales interleaved!)
        for rep in (1, 2, 3):
            print(f"\n=== MEASURED ROUND {rep}/3 ({len(states)} states, randomized order) ===", flush=True)
            for sid in round_orders[rep]:
                s = state_map[sid]
                tag = f"{sid}__r{rep}"
                rdir = MAIN_DIR / "runs" / tag
                t_run = time.time()
                already = (rdir / "archive.sha256").exists()
                sess.execute_and_archive(
                    run_dir=rdir,
                    label=f"faza2-main-{tag}",
                    sql=s["sql"],
                    logical_question_id=s["family_id"],
                    query_variant_id=sid,
                    session_settings=f2.GAC_SETTINGS,
                    timeout_seconds=180,
                    save_archive=True,
                )
                done_measured += 1
                if not already:
                    dt = time.time() - t_run
                    el_m = (time.time() - t0_all) / 60.0
                    print(
                        f"  [{done_measured:3d}/{total_measured}] {tag:40s} | {dt:5.2f}s | elapsed {el_m:5.1f}m",
                        flush=True,
                    )

    guc_post = f2.apply_faza2_gucs(restore=False)
    lc.atomic_write_json(
        MAIN_DIR / "block_audits.json",
        {
            "completed_at_unix": time.time(),
            "elapsed_s": round(time.time() - t0_all, 2),
            "total_measured": done_measured,
            "guc_pre": guc_pre,
            "guc_post": guc_post,
        },
    )
    print(f"\nPHASE 2 MAIN CAMPAIGN COMPLETE ({done_measured}/{total_measured} measured runs) in {(time.time()-t0_all)/60.0:.1f} min!", flush=True)

    if not args.no_cleanup:
        f2.restore_faza2_cluster()


if __name__ == "__main__":
    main()
