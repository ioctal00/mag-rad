#!/usr/bin/env python3
"""Prospective live campaign runner for L1 (60) + L2 (144) + L3 (120) = 324 measured runs (+ 108 warmups).

Follows live_manifest.md (v1.0-frozen) and citracer-experiments skill:
  - Strictly separate from pilot/ (writes to local/live-reprezentacije-v1/main/)
  - Deterministic block-level randomized execution order (seed=20261125)
  - 1 warmup + 3 measured repetitions per unique state (108 states -> 324 measured + 108 warmups)
  - Fresh-session GUC verification before & after each budget block
  - Strictly scoped SQL-only WAN 40ms netem (TCP port 5432 to US/APAC coordinators only) in L2d_wan40
    with guaranteed try/finally removal and tc audit snapshots
  - Fully resumable via per-run archive.sha256 / warmup.done markers + controller label reconciliation
  - Automatic full cluster restoration + verification against before_cluster_state.json upon completion
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

from live_common import (
    ALL_NODES,
    CAMPAIGN_DIR,
    COORDS,
    GAC_HOST,
    REGIONS,
    LiveControllerSession,
    apply_sql_wan_40ms,
    atomic_write_json,
    capture_cluster_state,
    clear_sql_wan_40ms,
    psql_exec,
    set_layer_work_mem,
)
from setup_and_pilot import GAC_SETTINGS, gac_agg_sql, gac_none_sql

MAIN_DIR = CAMPAIGN_DIR / "main"
PLAN_SEED = 20261125


def build_campaign_blocks() -> list[dict[str, Any]]:
    """Build exact 108 unique states matching live_manifest.md (L1: 20, L2: 48, L3: 40)."""
    blocks: list[dict[str, Any]] = []

    def st(panel: str, subpanel: str, schema: str, family: str, state_id: str, scale: str, sql: str) -> dict[str, Any]:
        return {
            "panel": panel,
            "subpanel": subpanel,
            "schema_name": schema,
            "logical_question_id": family,
            "state_id": state_id,
            "data_scale": scale,
            "sql": sql,
            "sql_sha256": hashlib.sha256(sql.encode("utf-8")).hexdigest(),
        }

    # --- PANEL L1 (20 states = 60 measured) ---
    # L1 Block 1: (reg=64MB, wrk=64MB) -> L1a (6 states) + L1c (4 states) = 10 states
    l1_64m_64m = [
        st("L1", "L1a", "events", "E_rep_agg_1", "L1a_E_rep_agg_1_s1", "S1", gac_agg_sql("live25_l1", "v_rep_agg_1_s1")),
        st("L1", "L1a", "events", "E_rep_agg_1", "L1a_E_rep_agg_1_s2", "S2", gac_agg_sql("live25_l1", "v_rep_agg_1_s2")),
        st("L1", "L1a", "events", "E_rep_agg_2", "L1a_E_rep_agg_2_s1", "S1", gac_agg_sql("live25_l1", "v_rep_agg_2_s1")),
        st("L1", "L1a", "events", "E_rep_agg_2", "L1a_E_rep_agg_2_s2", "S2", gac_agg_sql("live25_l1", "v_rep_agg_2_s2")),
        st("L1", "L1a", "events", "E_rep_agg_3", "L1a_E_rep_agg_3_s1", "S1", gac_agg_sql("live25_l1", "v_rep_agg_3_s1")),
        st("L1", "L1a", "events", "E_rep_agg_3", "L1a_E_rep_agg_3_s2", "S2", gac_agg_sql("live25_l1", "v_rep_agg_3_s2")),
        st("L1", "L1c", "events", "E_rep_gac_1", "L1c_E_rep_gac_1_gac", "S1", gac_agg_sql("live25_l1", "v_rep_raw_1")),
        st("L1", "L1c", "events", "E_rep_gac_1", "L1c_E_rep_gac_1_none", "S1", gac_none_sql("live25_l1", "v_rep_raw_1")),
        st("L1", "L1c", "events", "E_rep_gac_2", "L1c_E_rep_gac_2_gac", "S1", gac_agg_sql("live25_l1", "v_rep_raw_2")),
        st("L1", "L1c", "events", "E_rep_gac_2", "L1c_E_rep_gac_2_none", "S1", gac_none_sql("live25_l1", "v_rep_raw_2")),
    ]
    blocks.append({"block_id": "L1_64M_64M", "reg_wm": "64MB", "wrk_wm": "64MB", "wan_ms": 0, "states": l1_64m_64m})

    # L1 Block 2: (reg=64MB, wrk=64kB) -> L1b (6 states) + L1d (4 states) = 10 states
    l1_64m_64k = [
        st("L1", "L1b", "events", "E_rep_agg_1", "L1b_E_rep_agg_1_s1", "S1", gac_agg_sql("live25_l1", "v_rep_agg_1_s1")),
        st("L1", "L1b", "events", "E_rep_agg_1", "L1b_E_rep_agg_1_s2", "S2", gac_agg_sql("live25_l1", "v_rep_agg_1_s2")),
        st("L1", "L1b", "events", "E_rep_agg_2", "L1b_E_rep_agg_2_s1", "S1", gac_agg_sql("live25_l1", "v_rep_agg_2_s1")),
        st("L1", "L1b", "events", "E_rep_agg_2", "L1b_E_rep_agg_2_s2", "S2", gac_agg_sql("live25_l1", "v_rep_agg_2_s2")),
        st("L1", "L1b", "events", "E_rep_agg_3", "L1b_E_rep_agg_3_s1", "S1", gac_agg_sql("live25_l1", "v_rep_agg_3_s1")),
        st("L1", "L1b", "events", "E_rep_agg_3", "L1b_E_rep_agg_3_s2", "S2", gac_agg_sql("live25_l1", "v_rep_agg_3_s2")),
        st("L1", "L1d", "events", "E_col_sp_1", "L1d_E_col_sp_1_gac", "S2", gac_agg_sql("live25_l1", "v_col_raw_1")),
        st("L1", "L1d", "events", "E_col_sp_1", "L1d_E_col_sp_1_none", "S2", gac_none_sql("live25_l1", "v_col_raw_1")),
        st("L1", "L1d", "events", "E_col_sp_2", "L1d_E_col_sp_2_gac", "S2", gac_agg_sql("live25_l1", "v_col_raw_2")),
        st("L1", "L1d", "events", "E_col_sp_2", "L1d_E_col_sp_2_none", "S2", gac_none_sql("live25_l1", "v_col_raw_2")),
    ]
    blocks.append({"block_id": "L1_64M_64K", "reg_wm": "64MB", "wrk_wm": "64kB", "wan_ms": 0, "states": l1_64m_64k})

    # --- PANEL L2 (48 states = 144 measured) ---
    def l2a_states(btag: str) -> list[dict[str, Any]]:
        return [
            st("L2", "L2a", "logistika", "LQ1", f"L2a_LQ1_partial_{btag}", "1x", gac_agg_sql("live25_l2", "v_lq1_partial")),
            st("L2", "L2a", "logistika", "LQ1", f"L2a_LQ1_detail_{btag}", "1x", gac_agg_sql("live25_l2", "v_lq1_detail")),
            st("L2", "L2a", "logistika", "LQ2", f"L2a_LQ2_partial_{btag}", "1x", gac_agg_sql("live25_l2", "v_lq2_partial")),
            st("L2", "L2a", "logistika", "LQ2", f"L2a_LQ2_detail_{btag}", "1x", gac_agg_sql("live25_l2", "v_lq2_detail")),
            st("L2", "L2a", "logistika", "LQ3_raw_sort", f"L2a_LQ3_raw_sort_{btag}", "1x", gac_none_sql("live25_l2", "v_lq3_raw_sort")),
            st("L2", "L2a", "logistika", "LQ4_window", f"L2a_LQ4_window_{btag}", "1x", gac_none_sql("live25_l2", "v_lq4_window")),
        ]

    def l2b_states(btag: str) -> list[dict[str, Any]]:
        return [
            st("L2", "L2b", "logistika", "LQ5", f"L2b_LQ5_rep_partial_{btag}", "1x", gac_agg_sql("live25_l2", "v_lq5_rep_partial")),
            st("L2", "L2b", "logistika", "LQ5", f"L2b_LQ5_rep_detail_{btag}", "1x", gac_agg_sql("live25_l2", "v_lq5_rep_detail")),
            st("L2", "L2b", "logistika", "LQ5", f"L2b_LQ5_col_partial_{btag}", "1x", gac_agg_sql("live25_l2", "v_lq5_col_partial")),
            st("L2", "L2b", "logistika", "LQ5", f"L2b_LQ5_col_detail_{btag}", "1x", gac_agg_sql("live25_l2", "v_lq5_col_detail")),
            st("L2", "L2b", "logistika", "LQ6", f"L2b_LQ6_rep_partial_{btag}", "1x", gac_agg_sql("live25_l2", "v_lq6_rep_partial")),
            st("L2", "L2b", "logistika", "LQ6", f"L2b_LQ6_rep_detail_{btag}", "1x", gac_agg_sql("live25_l2", "v_lq6_rep_detail")),
            st("L2", "L2b", "logistika", "LQ6", f"L2b_LQ6_col_partial_{btag}", "1x", gac_agg_sql("live25_l2", "v_lq6_col_partial")),
            st("L2", "L2b", "logistika", "LQ6", f"L2b_LQ6_col_detail_{btag}", "1x", gac_agg_sql("live25_l2", "v_lq6_col_detail")),
        ]

    def l2c_states(btag: str) -> list[dict[str, Any]]:
        return [
            st("L2", "L2c", "logistika", "LQ1_skew", f"L2c_LQ1_skew_{btag}", "1x", gac_agg_sql("live25_l2", "v_l2c_q1_skew")),
            st("L2", "L2c", "logistika", "LQ1_skew", f"L2c_LQ1_unif_{btag}", "1x", gac_agg_sql("live25_l2", "v_l2c_q1_unif")),
            st("L2", "L2c", "logistika", "LQ2_skew", f"L2c_LQ2_skew_{btag}", "1x", gac_agg_sql("live25_l2", "v_l2c_q2_skew")),
            st("L2", "L2c", "logistika", "LQ2_skew", f"L2c_LQ2_unif_{btag}", "1x", gac_agg_sql("live25_l2", "v_l2c_q2_unif")),
        ]

    l2d_4x = [
        st("L2", "L2d_scale4x", "logistika", "LQ1", "L2d_LQ1_partial_4x", "4x", gac_agg_sql("live25_l2_4x", "v_lq1_partial")),
        st("L2", "L2d_scale4x", "logistika", "LQ1", "L2d_LQ1_detail_4x", "4x", gac_agg_sql("live25_l2_4x", "v_lq1_detail")),
        st("L2", "L2d_scale4x", "logistika", "LQ5", "L2d_LQ5_rep_partial_4x", "4x", gac_agg_sql("live25_l2_4x", "v_lq5_rep_partial")),
    ]
    l2d_wan = [
        st("L2", "L2d_wan40", "logistika", "LQ1", "L2d_LQ1_partial_wan40", "1x", gac_agg_sql("live25_l2", "v_lq1_partial")),
        st("L2", "L2d_wan40", "logistika", "LQ1", "L2d_LQ1_detail_wan40", "1x", gac_agg_sql("live25_l2", "v_lq1_detail")),
        st("L2", "L2d_wan40", "logistika", "LQ5", "L2d_LQ5_rep_partial_wan40", "1x", gac_agg_sql("live25_l2", "v_lq5_rep_partial")),
    ]

    blocks.append({
        "block_id": "L2_64M_64M_wan0", "reg_wm": "64MB", "wrk_wm": "64MB", "wan_ms": 0,
        "states": l2a_states("64M_64M") + l2b_states("64M_64M") + l2c_states("64M_64M") + l2d_4x,
    })
    blocks.append({
        "block_id": "L2_64M_64K_wan0", "reg_wm": "64MB", "wrk_wm": "64kB", "wan_ms": 0,
        "states": l2a_states("64M_64K") + l2b_states("64M_64K") + l2c_states("64M_64K"),
    })
    blocks.append({
        "block_id": "L2_64K_64M_wan0", "reg_wm": "64kB", "wrk_wm": "64MB", "wan_ms": 0,
        "states": l2a_states("64K_64M"),
    })
    blocks.append({
        "block_id": "L2_64M_64M_wan40", "reg_wm": "64MB", "wrk_wm": "64MB", "wan_ms": 40,
        "states": l2d_wan,
    })

    # --- PANEL L3 (40 states = 120 measured; 8 curves x 5 work_mem steps) ---
    steps_wm = ("64kB", "256kB", "1MB", "4MB", "16MB")
    for wm in steps_wm:
        wtag = wm.replace("kB", "K").replace("MB", "M")
        # 6 worker-sweep curves (M1 s1/s2, M3 s1/s2, M4 s1/s2)
        blocks.append({
            "block_id": f"L3_wrk_{wtag}", "reg_wm": "64MB", "wrk_wm": wm, "wan_ms": 0,
            "states": [
                st("L3", "L3_wrk", "events", "L3_M1", f"L3_M1_s1_w{wtag}", "S1", gac_agg_sql("live25_l1", "v_l3_m1_s1")),
                st("L3", "L3_wrk", "events", "L3_M1", f"L3_M1_s2_w{wtag}", "S2", gac_agg_sql("live25_l1", "v_l3_m1_s2")),
                st("L3", "L3_wrk", "events", "L3_M3", f"L3_M3_s1_w{wtag}", "S1", gac_agg_sql("live25_l1", "v_l3_m3_s1")),
                st("L3", "L3_wrk", "events", "L3_M3", f"L3_M3_s2_w{wtag}", "S2", gac_agg_sql("live25_l1", "v_l3_m3_s2")),
                st("L3", "L3_wrk", "logistika", "L3_M4", f"L3_M4_s1_w{wtag}", "1x", gac_agg_sql("live25_l2", "v_l3_m4")),
                st("L3", "L3_wrk", "logistika", "L3_M4", f"L3_M4_s2_w{wtag}", "4x", gac_agg_sql("live25_l2_4x", "v_l3_m4")),
            ],
        })
    for wm in steps_wm:
        rtag = wm.replace("kB", "K").replace("MB", "M")
        # 2 coordinator-sweep curves (M2 s1/s2)
        blocks.append({
            "block_id": f"L3_reg_{rtag}", "reg_wm": wm, "wrk_wm": "64MB", "wan_ms": 0,
            "states": [
                st("L3", "L3_reg", "events", "L3_M2", f"L3_M2_s1_r{rtag}", "S1", gac_agg_sql("live25_l1", "v_l3_m2_s1")),
                st("L3", "L3_reg", "events", "L3_M2", f"L3_M2_s2_r{rtag}", "S2", gac_agg_sql("live25_l1", "v_l3_m2_s2")),
            ],
        })

    # Assert exact frozen budget counts from live_manifest.md!
    panel_counts = Counter(s["panel"] for b in blocks for s in b["states"])
    assert panel_counts == {"L1": 20, "L2": 48, "L3": 40}, f"State count mismatch: {panel_counts}"
    return blocks


def restore_cluster() -> dict[str, Any]:
    """Drop all live25_* isolated schemas, reset role GUC overrides, clear netem, verify vs before_cluster_state.json."""
    print("\n=== RESTORING CLUSTER TO CLEAN-SLATE BASELINE ===", flush=True)
    wan_clear = clear_sql_wan_40ms()
    # Drop GAC foreign schemas
    drop_gac = []
    for prefix in ("live25_l1", "live25_l2", "live25_l2_4x"):
        for reg in REGIONS:
            drop_gac.append(f"DROP SCHEMA IF EXISTS {prefix}_{reg} CASCADE;")
    psql_exec(GAC_HOST, "\n".join(drop_gac))
    # Drop regional schemas on all 3 coordinators
    for coord in COORDS:
        psql_exec(coord, "DROP SCHEMA IF EXISTS live25_l1 CASCADE; DROP SCHEMA IF EXISTS live25_l2 CASCADE; DROP SCHEMA IF EXISTS live25_l2_4x CASCADE;")
    # Reset role work_mem overrides across all 9 DB nodes
    guc_restored = set_layer_work_mem(None, None, restore=True)
    after = capture_cluster_state()
    before = json.loads((CAMPAIGN_DIR / "before_cluster_state.json").read_text(encoding="utf-8"))

    checks = {}
    for n in ALL_NODES:
        b_db = before["nodes"][n]["db"]
        a_db = after["nodes"][n]["db"]
        assert a_db["live25_schemas"] == [], f"Leftover live25 schemas on {n}: {a_db['live25_schemas']}"
        assert a_db["work_mem"] == b_db["work_mem"], f"work_mem drift on {n}: {a_db['work_mem']} vs {b_db['work_mem']}"
        assert a_db["role_settings"] == b_db["role_settings"], f"role_settings drift on {n}"
        assert all("netem" not in ln for ln in after["nodes"][n]["tc_qdisc"]), f"netem leftover on {n}"
        checks[n] = {"schemas_clean": True, "work_mem_restored": a_db["work_mem"], "role_settings_match": True, "no_netem": True}

    report = {
        "restored_at_unix": time.time(),
        "wan_clear": wan_clear,
        "guc_restored": guc_restored,
        "node_checks": checks,
        "all_verified": True,
    }
    atomic_write_json(CAMPAIGN_DIR / "restoration_verified.json", report)
    print("ALL 10 NODES VERIFIED CLEAN & RESTORED TO before_cluster_state.json!", flush=True)
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--panels", nargs="+", default=["L1", "L2", "L3"], choices=["L1", "L2", "L3"])
    parser.add_argument("--no-cleanup", action="store_true", help="Keep schemas after run (e.g. if running panels in stages)")
    parser.add_argument("--cleanup-only", action="store_true", help="Only run full cluster restoration & verification")
    args = parser.parse_args()

    if args.cleanup_only:
        restore_cluster()
        return

    MAIN_DIR.mkdir(parents=True, exist_ok=True)
    blocks = build_campaign_blocks()
    rng = random.Random(PLAN_SEED)

    # Save frozen campaign plan before executing any run!
    plan_doc = {
        "plan_seed": PLAN_SEED,
        "protocol_version": "v1.0-frozen + v1.1-zscore-addendum",
        "total_states": sum(len(b["states"]) for b in blocks),
        "total_measured_runs": sum(len(b["states"]) * 3 for b in blocks),
        "total_warmups": sum(len(b["states"]) for b in blocks),
        "blocks": blocks,
    }
    atomic_write_json(MAIN_DIR / "campaign_plan.json", plan_doc)

    selected_blocks = [b for b in blocks if any(s["panel"] in args.panels for s in b["states"])]
    total_measured_sel = sum(len(b["states"]) * 3 for b in selected_blocks)
    done_measured = 0
    t0_all = time.time()
    audits_path = MAIN_DIR / "block_audits.json"
    block_audits: dict[str, Any] = json.loads(audits_path.read_text(encoding="utf-8")) if audits_path.exists() else {}

    with LiveControllerSession(CAMPAIGN_DIR / "campaign.lock") as sess:
        for b_idx, blk in enumerate(selected_blocks, 1):
            bid = blk["block_id"]
            b_states = blk["states"]
            # Check if EVERY measured run in this block is already complete (fast skip on resume!)
            all_done = all(
                (MAIN_DIR / "runs" / f"{s['state_id']}__r{rep}" / "archive.sha256").exists()
                for s in b_states
                for rep in (1, 2, 3)
            )
            if all_done:
                done_measured += len(b_states) * 3
                print(f"[{b_idx}/{len(selected_blocks)}] Block {bid}: already complete ({len(b_states)*3} measured), skipping.", flush=True)
                continue

            print(
                f"\n[{b_idx}/{len(selected_blocks)}] === BLOCK {bid} | reg={blk['reg_wm']} wrk={blk['wrk_wm']} wan={blk['wan_ms']}ms | {len(b_states)} states ({len(b_states)*3} measured) ===",
                flush=True,
            )
            guc_pre = set_layer_work_mem(blk["reg_wm"], blk["wrk_wm"])
            wan_audit: dict[str, Any] | None = None
            t_blk = time.time()
            try:
                if blk["wan_ms"] > 0:
                    wan_audit = apply_sql_wan_40ms()
                    print(f"    Applied SQL-only WAN {blk['wan_ms']}ms on {wan_audit['dev']} ({wan_audit['treated_targets']})", flush=True)

                # Round 0: warmups via direct psql on GAC with identical session settings (warms PG buffers without cluttering RunStore)
                warm_order = list(b_states)
                rng.shuffle(warm_order)
                for s in warm_order:
                    wdir = MAIN_DIR / "warmups" / s["state_id"]
                    wdir.mkdir(parents=True, exist_ok=True)
                    if not (wdir / "warmup.done").exists():
                        wsql = (
                            "SET work_mem = '64MB';\n"
                            "SET max_parallel_workers_per_gather = '0';\n"
                            "SET hash_mem_multiplier = '2';\n"
                            f"SELECT count(*) FROM ({s['sql'].strip().rstrip(';')}) _w;\n"
                        )
                        out_cnt = psql_exec(GAC_HOST, wsql).strip()
                        (wdir / "warmup.done").write_text(f"rows={out_cnt}\n", encoding="utf-8")
                print(f"    Warmups done ({len(warm_order)} states).", flush=True)

                # Rounds 1..3: measured repetitions (randomized within each round!)
                for rep in (1, 2, 3):
                    rep_order = list(b_states)
                    rng.shuffle(rep_order)
                    for s in rep_order:
                        tag = f"{s['state_id']}__r{rep}"
                        rdir = MAIN_DIR / "runs" / tag
                        t_run = time.time()
                        sess.execute_and_archive(
                            run_dir=rdir,
                            label=f"live25-main-{tag}",
                            sql=s["sql"],
                            logical_question_id=s["logical_question_id"],
                            query_variant_id=s["state_id"],
                            session_settings=GAC_SETTINGS,
                            save_archive=True,
                        )
                        done_measured += 1
                        dt = time.time() - t_run
                        elapsed_min = (time.time() - t0_all) / 60.0
                        print(
                            f"    [{done_measured:3d}/{total_measured_sel}] {tag:34s} | {dt:5.2f}s | total {elapsed_min:5.1f}m",
                            flush=True,
                        )
            finally:
                if blk["wan_ms"] > 0:
                    wan_clr = clear_sql_wan_40ms()
                    if wan_audit is not None:
                        wan_audit["post_clear"] = wan_clr
                    print(f"    Cleared SQL-only WAN netem cleanly on {wan_clr['dev']}.", flush=True)

            # Verify GUC did not drift during block
            guc_post = set_layer_work_mem(blk["reg_wm"], blk["wrk_wm"])
            block_audits[bid] = {
                "block_id": bid,
                "reg_wm": blk["reg_wm"],
                "wrk_wm": blk["wrk_wm"],
                "wan_ms": blk["wan_ms"],
                "elapsed_s": round(time.time() - t_blk, 2),
                "guc_pre": guc_pre,
                "guc_post": guc_post,
                "wan_audit": wan_audit,
            }
            atomic_write_json(audits_path, block_audits)

    print(f"\nALL SELECTED PANELS COMPLETE ({done_measured}/{total_measured_sel} measured runs) in {(time.time()-t0_all)/60.0:.1f} min!", flush=True)
    if not args.no_cleanup and set(args.panels) == {"L1", "L2", "L3"}:
        restore_cluster()


if __name__ == "__main__":
    main()
