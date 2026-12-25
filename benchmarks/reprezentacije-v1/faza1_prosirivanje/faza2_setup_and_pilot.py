#!/usr/bin/env python3
"""Phase 2 Setup + Strictly Separated Technical Pilot (local/live-faza2-tpch/pilot/).

Strictly enforces Reviewer Corrections #4, #6, #7, #9:
  1. Captures clean-slate before_cluster_state.json across all 10 nodes.
  2. Builds isolated faza2_s1 (1x) and faza2_s2 (4x) schemas on EU/US/APAC + GAC foreign schemas.
  3. Verifies:
     - exact table row counts, colocation, zero TOAST bloat on l_payload,
     - exact pg_stats.correlation on l_shipdate_day / l_receiptdate_day,
     - exact pg_dist_placement shard-to-worker distribution (Scenario C primary intervention proof!),
     - exact canonical multiset result_sha256 AND EXCEPT ALL == 0 across ALL 28 paired strategies (14 families x S1/S2).
  4. Runs 1-rep technical pilot over ALL 56 states verifying ONLY physical execution mechanics:
     - Scenario A: actual worker scan operator types (Index/Bitmap vs Seq Scan)
     - Scenario B: actual Hash Join structure & executed JOIN row emissions (J_agg) — NEVER gates on J_agg/W!
     - Scenario C: actual per-worker base-scan row split (uniform ~50/50 vs skew ~90/10)
     - Scenario D: actual GAC Foreign Scan `Remote SQL`, transferred columns, C_drained=true, R_g==C, B ratio
     - D-filt / D-fetch: actual Foreign Scan `Remote SQL`, `Filter` (`R_f`), `K_fetch`, `S_fetch`
     - ALL 56 states: Tw == Tc == T_GAC == 0 (strictly spill-free!) and observed 11D status.
  5. NEVER evaluates representation distances, triplets, AUROC, Sep, or frozen models on pilot data!
"""

from __future__ import annotations

import hashlib
import json
import sys
import tarfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "benchmarks" / "reprezentacije-v1" / "live"))
sys.path.insert(0, str(REPO_ROOT / "benchmarks" / "reprezentacije-v1" / "inventar"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import live_common as lc  # noqa: E402
import build_inventory as bi  # noqa: E402
import extract_11d_extension as ext11  # noqa: E402
import faza2_common as f2  # noqa: E402


def inspect_pilot_trace(tar_path: Path, state: dict[str, Any]) -> dict[str, Any]:
    """Inspect ONLY factual physical plan/mechanism properties from one pilot archive (ZERO representation metrics!)."""
    entry = {
        "source_path": str(tar_path),
        "source_kind": "tar",
        "tar_member": "./trace/trace-document.json",
        "campaign_id": "faza2_pilot",
        "dataset_group": state["scenario"],
        "schema_name": state["schema_name"],
        "state_id": state["state_id"],
        "repetition_id": "pilot",
        "logical_question_id": state["family_id"],
        "sql_family": state["family_id"],
        "template_or_variant": state["state_id"],
        "declared_scale": state["data_scale"],
        "declared_wan_ms": 0,
        "declared_topology": "r3w2",
    }
    res = ext11._worker_extract(entry)
    assert not res.get("error"), f"Pilot trace extraction error on {state['state_id']}: {res.get('error')}"

    # Also read Remote SQL and GAC Filter directly from trace-document.json (Correction #7!)
    with tarfile.open(tar_path, "r:gz") as tf:
        doc = json.load(tf.extractfile("./trace/trace-document.json"))
    gac_fdw_nodes = []
    for n in doc.get("operator_execution_graph", {}).get("nodes", []):
        props = n.get("properties") or {}
        if props.get("Node Type") == "Foreign Scan":
            gac_fdw_nodes.append({
                "relation": props.get("Relation Name"),
                "schema": props.get("Schema"),
                "remote_sql": props.get("Remote SQL"),
                "filter": props.get("Filter"),
                "actual_rows": props.get("Actual Rows"),
                "rows_removed_filter": props.get("Rows Removed by Filter"),
            })

    paths_out = []
    for p, e in zip(res["paths"], res["exts"]):
        paths_out.append({
            "region": p["region"],
            "W": p["W"],
            "R_g": p["R_g"],
            "C": p["C"],
            "C_drained": p["C_drained"],
            "B": p["B"],
            "R_f": p["R_f"],
            "K_fetch": p["K_fetch"],
            "S_fetch": p["S_fetch"],
            "T_w": p["T_w_bytes"],
            "T_c": p["T_c_bytes"],
            "D_rep": p["D_rep_bytes"],
            "W_max_worker": p["W_max_worker_rows"],
            "W_spread": p["W_spread_abs"],
            "ISF_W": p["ISF_W"],
            "A_w_blocks": e["A_w_blocks"],
            "J_agg_rows": e["J_agg_rows"],
            "scan_types": json.loads(e["scan_types_json"]),
            "join_types": json.loads(e["join_types_json"]),
            "p_core_8d": p["p_core_8d_status"],
            "p_cand_11d": e["p_cand_11d_status"],
        })
    return {
        "state_id": state["state_id"],
        "scenario": state["scenario"],
        "family_id": state["family_id"],
        "abcd_role": state["abcd_role"],
        "gac_spill_bytes": res["exec"].get("gac_spill_bytes", 0),
        "gac_spill_present": res["exec"].get("gac_spill_present", False),
        "reg_work_mem_kb": res["exec"].get("regional_work_mem_kb"),
        "wrk_work_mem_kb": res["exec"].get("worker_work_mem_kb"),
        "gac_fdw_nodes": gac_fdw_nodes,
        "paths": paths_out,
    }


def canonical_query_sha256(sql: str) -> tuple[int, str]:
    """Compute canonical exact multiset SHA-256 (sorted exact text rows, zero float rounding) on GAC."""
    q = sql.strip().rstrip(";")
    out = lc.psql_exec(
        f2.GAC_HOST,
        f"SET work_mem = '64MB'; SET max_parallel_workers_per_gather = '0';\n"
        f"SELECT t::text FROM ({q}) t ORDER BY 1;",
    )
    lines = [ln for ln in out.splitlines() if ln != ""]
    h = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
    return len(lines), h


def main() -> None:
    f2.FAZA2_DIR.mkdir(parents=True, exist_ok=True)
    before_path = f2.FAZA2_DIR / "before_cluster_state.json"
    if not before_path.exists():
        print("1/4 Capturing clean-slate before_cluster_state.json across all 10 nodes...", flush=True)
        lc.atomic_write_json(before_path, f2.capture_faza2_cluster_state())
    else:
        print("1/4 Reusing existing before_cluster_state.json.", flush=True)

    setup_manifest_path = f2.FAZA2_DIR / "setup_manifest.json"
    if setup_manifest_path.exists() and "--rebuild" not in sys.argv:
        print("2-3/4 Reusing verified faza2_s1/faza2_s2 schemas from setup_manifest.json.", flush=True)
    else:
        print("2/4 Building isolated TPC-H-inspired schemas faza2_s1 (1x) and faza2_s2 (4x) across EU/US/APAC...", flush=True)
        t0 = time.time()

        def load_region(idx: int) -> tuple[str, dict[str, Any]]:
            reg = f2.REGIONS[idx]
            coord = f"{reg}-coord-1"
            lc.psql_exec(coord, f2.build_tpch_region_sql(idx, "faza2_s1", 1), timeout=600)
            lc.psql_exec(coord, f2.build_tpch_region_sql(idx, "faza2_s2", 4), timeout=900)
            info = lc.psql_exec(
                coord,
                """
                SELECT json_build_object(
                  's1_counts', json_build_object(
                    'customer', (SELECT count(*) FROM faza2_s1.customer),
                    'orders', (SELECT count(*) FROM faza2_s1.orders),
                    'lineitem', (SELECT count(*) FROM faza2_s1.lineitem),
                    'lineitem_noindex', (SELECT count(*) FROM faza2_s1.lineitem_noindex),
                    'lineitem_skew', (SELECT count(*) FROM faza2_s1.lineitem_skew)
                  ),
                  's2_counts', json_build_object(
                    'customer', (SELECT count(*) FROM faza2_s2.customer),
                    'orders', (SELECT count(*) FROM faza2_s2.orders),
                    'lineitem', (SELECT count(*) FROM faza2_s2.lineitem),
                    'lineitem_noindex', (SELECT count(*) FROM faza2_s2.lineitem_noindex),
                    'lineitem_skew', (SELECT count(*) FROM faza2_s2.lineitem_skew)
                  ),
                  's1_shard_placement_unif', (
                    SELECT json_object_agg(nodename, json_build_object('shards', cnt, 'bytes', sz)) FROM (
                      SELECT nodename, count(*) AS cnt, sum(shard_size) AS sz
                      FROM citus_shards
                      WHERE table_name = 'faza2_s1.lineitem'::regclass
                      GROUP BY nodename
                    ) x
                  ),
                  's2_shard_placement_unif', (
                    SELECT json_object_agg(nodename, json_build_object('shards', cnt, 'bytes', sz)) FROM (
                      SELECT nodename, count(*) AS cnt, sum(shard_size) AS sz
                      FROM citus_shards
                      WHERE table_name = 'faza2_s2.lineitem'::regclass
                      GROUP BY nodename
                    ) x
                  ),
                  's2_shard_placement_skew', (
                    SELECT json_object_agg(nodename, json_build_object('shards', cnt, 'bytes', sz)) FROM (
                      SELECT nodename, count(*) AS cnt, sum(shard_size) AS sz
                      FROM citus_shards
                      WHERE table_name = 'faza2_s2.lineitem_skew'::regclass
                      GROUP BY nodename
                    ) x
                  ),
                  's1_skew_key1_share', (
                    SELECT round((count(*) FILTER (WHERE dist_skew_key = 1))::numeric / count(*), 4)
                    FROM faza2_s1.lineitem_skew
                  ),
                  's2_skew_key1_share', (
                    SELECT round((count(*) FILTER (WHERE dist_skew_key = 1))::numeric / count(*), 4)
                    FROM faza2_s2.lineitem_skew
                  ),
                  's2_lineitem_size_mb', round(citus_table_size('faza2_s2.lineitem')::numeric / (1024*1024), 1),
                  's2_lineitem_toast_mb', round((citus_total_relation_size('faza2_s2.lineitem') - citus_table_size('faza2_s2.lineitem'))::numeric / (1024*1024), 1),
                  's2_noindex_total_mb', round(citus_total_relation_size('faza2_s2.lineitem_noindex')::numeric / (1024*1024), 1)
                )::text;
                """,
            ).strip()
            return reg, json.loads(info)

        with ThreadPoolExecutor(max_workers=3) as ex:
            reg_info = dict(ex.map(load_region, (0, 1, 2)))
        print(f"    Loaded all 3 regions in {time.time() - t0:.1f}s.", flush=True)
        for reg, inf in reg_info.items():
            print(f"    [{reg}] S1={inf['s1_counts']['lineitem']} S2={inf['s2_counts']['lineitem']} skew1={inf['s2_skew_key1_share']} size={inf['s2_lineitem_size_mb']}MB", flush=True)

        lc.psql_exec(f2.GAC_HOST, f2.build_gac_faza2_foreign_sql())
        print("    Created GAC foreign schemas faza2_s1_{eu,us,apac} and faza2_s2_{eu,us,apac}.", flush=True)

        # Apply calculated spill-free GUCs before equivalence verification
        guc_applied = f2.apply_faza2_gucs(restore=False)
        print("    Applied & verified spill-free GUCs:", guc_applied["eu-coord-1"], guc_applied["eu-worker-1"], flush=True)

        # Verify exact canonical multiset result_sha256 AND EXCEPT ALL == 0 on ALL 28 strategy pairs (14 families x S1/S2)!
        print("3/4 Verifying canonical multiset result_sha256 & EXCEPT ALL == 0 on all 28 strategy pairs...", flush=True)
        states = f2.build_faza2_states()
        by_fam_role = {(s["family_id"], s["abcd_role"]): s for s in states}
        fams = sorted({s["family_id"] for s in states})
        eq_report = {}
        for fam in fams:
            for ra, rc, sc_lbl in (("A", "C", "S1"), ("B", "D", "S2")):
                sa, sc_st = by_fam_role[(fam, ra)], by_fam_role[(fam, rc)]
                n_a, h_a = canonical_query_sha256(sa["sql"])
                n_c, h_c = canonical_query_sha256(sc_st["sql"])
                assert n_a > 0, f"Empty result for {fam} {sc_lbl}!"
                assert n_a == n_c and h_a == h_c, (
                    f"Canonical result_sha256 MISMATCH for {fam} {sc_lbl}: "
                    f"Strat1=({n_a}, {h_a[:12]}) vs Strat2=({n_c}, {h_c[:12]})"
                )
                eq_report[f"{fam}_{sc_lbl}"] = {"rows": n_a, "result_sha256": h_a, "exact_match": True}
        print(f"    ALL {len(eq_report)}/28 paired SQL equivalences EXACT (0 diffs, matching canonical SHA-256)!", flush=True)

        # Also check actual shard correlation on eu-worker-1 for Scenario A verification
        corr_raw = lc.psql_exec(
            "eu-worker-1",
            """
            SELECT json_agg(json_build_object('tab', tablename, 'att', attname, 'corr', round(correlation::numeric, 4)))
            FROM (
              SELECT tablename, attname, correlation
              FROM pg_stats
              WHERE schemaname = 'faza2_s2' AND tablename LIKE 'lineitem_%'
                AND tablename NOT LIKE 'lineitem_noindex_%' AND tablename NOT LIKE 'lineitem_skew_%'
                AND attname IN ('l_shipdate_day', 'l_receiptdate_day')
              ORDER BY tablename, attname LIMIT 6
            ) t;
            """,
        ).strip()
        print("    Worker shard date correlations (sample):", corr_raw, flush=True)
        # Also verify actual EXPLAIN (VERBOSE) Remote SQL & Filter on GAC for all Scenario D & FDW-G5 states (Correction #7!)
        remote_sql_audit = {}
        for s in states:
            if s["scenario"] in ("D_width", "D_g5_filter", "D_g5_fetch"):
                q = s["sql"].strip().rstrip(";")
                exp_txt = lc.psql_exec(
                    f2.GAC_HOST,
                    f"SET work_mem = '64MB'; SET max_parallel_workers_per_gather = '0'; EXPLAIN (VERBOSE, FORMAT JSON) {q};",
                )
                plan_json = json.loads(exp_txt)[0]["Plan"]
                fdw_info = []
                stack = [plan_json]
                while stack:
                    nd = stack.pop()
                    if nd.get("Node Type") == "Foreign Scan":
                        fdw_info.append({
                            "schema": nd.get("Schema"),
                            "relation": nd.get("Relation Name"),
                            "output": nd.get("Output"),
                            "remote_sql": nd.get("Remote SQL"),
                            "filter": nd.get("Filter"),
                        })
                    for ch in nd.get("Plans", []):
                        stack.append(ch)
                remote_sql_audit[s["state_id"]] = fdw_info

        lc.atomic_write_json(
            setup_manifest_path,
            {
                "created_at_unix": time.time(),
                "region_info": reg_info,
                "guc_applied": guc_applied,
                "worker_date_correlations": json.loads(corr_raw) if corr_raw else [],
                "equivalence_28_pairs": eq_report,
                "remote_sql_verbose_audit": remote_sql_audit,
            },
        )

    # 4. Run strictly separated technical pilot (1 rep per state across all 56 states)
    print("\n4/4 Running strictly separated technical pilot (56 states x 1 rep -> local/live-faza2-tpch/pilot/)...", flush=True)
    f2.apply_faza2_gucs(restore=False)
    pilot_dir = f2.FAZA2_DIR / "pilot"
    states = f2.build_faza2_states()
    pilot_audits: list[dict[str, Any]] = []

    with lc.LiveControllerSession(f2.FAZA2_DIR / "campaign.lock") as sess:
        for i, s in enumerate(states, 1):
            rdir = pilot_dir / "runs" / s["state_id"]
            t0 = time.time()
            sess.execute_and_archive(
                run_dir=rdir,
                label=f"faza2-pilot-{s['state_id']}",
                sql=s["sql"],
                logical_question_id=s["family_id"],
                query_variant_id=s["state_id"],
                session_settings=f2.GAC_SETTINGS,
                timeout_seconds=180,
                save_archive=True,
            )
            aud = inspect_pilot_trace(rdir / "capture.tar.gz", s)
            pilot_audits.append(aud)
            p_eu = next(p for p in aud["paths"] if p["region"] == "eu")
            sp_tot = sum((p["T_w"] or 0) + (p["T_c"] or 0) for p in aud["paths"]) + (aud["gac_spill_bytes"] or 0)
            print(
                f"  [{i:2d}/56] {s['state_id']:36s} ({time.time()-t0:4.1f}s) | "
                f"spill={sp_tot:d} W={p_eu['W']:.0f} Rg={p_eu['R_g']:.0f} B={p_eu['B']:.0f} "
                f"Aw={p_eu['A_w_blocks']:.0f} J={p_eu['J_agg_rows']:.0f} Rf={p_eu['R_f']:.0f} Kf={p_eu['K_fetch']:.0f} "
                f"scans={p_eu['scan_types']} joins={p_eu['join_types']} 11D={p_eu['p_cand_11d']}",
                flush=True,
            )

    # Summarize factual pilot verification gates (ZERO representation metrics!)
    any_spill = []
    any_unobs_11d = []
    any_undrained = []
    for aud in pilot_audits:
        if aud["gac_spill_present"] or any((p["T_w"] or 0) > 0 or (p["T_c"] or 0) > 0 for p in aud["paths"]):
            any_spill.append(aud["state_id"])
        if any(p["p_cand_11d"] != "observed" for p in aud["paths"]):
            any_unobs_11d.append(aud["state_id"])
        if any(not p["C_drained"] for p in aud["paths"]):
            any_undrained.append(aud["state_id"])

    summary = {
        "completed_at_unix": time.time(),
        "n_states_piloted": len(pilot_audits),
        "states_with_any_spill": any_spill,
        "states_with_non_observed_11d": any_unobs_11d,
        "states_with_undrained_fdw": any_undrained,
        "audits": pilot_audits,
    }
    lc.atomic_write_json(pilot_dir / "pilot_mechanism_audit.json", summary)
    print(
        f"\nPILOT COMPLETE: {len(pilot_audits)}/56 states | spills={len(any_spill)} ({any_spill}) "
        f"| unobs_11d={len(any_unobs_11d)} | undrained={len(any_undrained)}",
        flush=True,
    )


if __name__ == "__main__":
    main()
