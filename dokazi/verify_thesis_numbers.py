#!/usr/bin/env python3
"""
Provjera integriteta i ključnih numeričkih tvrdnji magistarskog rada iz
samostalnog paketa dokaza (`dokazi/`).

Skripta koristi isključivo standardnu biblioteku Pythona 3 i čita samo fajlove
unutar direktorija `dokazi/`.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import pathlib
import statistics
import sys

ROOT = pathlib.Path(__file__).resolve().parent


def load_json(rel: str):
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


def load_csv(rel: str) -> list[dict[str, str]]:
    with (ROOT / rel).open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


class Verifier:
    def __init__(self) -> None:
        self.passed = 0
        self.failed: list[str] = []

    def check(self, label: str, condition: bool, detail: str = "") -> None:
        if condition:
            self.passed += 1
            print(f"[OK]   {label}")
        else:
            msg = f"{label}" + (f" ({detail})" if detail else "")
            self.failed.append(msg)
            print(f"[FAIL] {msg}")

    def close(self, label: str, actual: float, expected: float, tol: float = 1e-4) -> None:
        ok = math.isclose(actual, expected, rel_tol=0.0, abs_tol=tol)
        self.check(label, ok, f"dobijeno={actual:.6f}, očekivano={expected:.6f}, tol={tol}")


def verify_manifest(v: Verifier) -> None:
    manifest = load_json("MANIFEST.json")
    files = manifest["files"]
    v.check("MANIFEST sadrži 168 izvornih dokaznih fajlova", len(files) == 168, f"n={len(files)}")

    missing = 0
    bad_hash = 0
    for item in files:
        p = ROOT / item["path"]
        if not p.is_file():
            missing += 1
            continue
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        if digest != item["sha256"]:
            bad_hash += 1
    v.check("Svi fajlovi iz MANIFEST.json postoje na disku", missing == 0, f"nedostaje={missing}")
    v.check("Sve SHA-256 sume iz MANIFEST.json se podudaraju", bad_hash == 0, f"neslaganja={bad_hash}")


def verify_part1(v: Verifier) -> None:
    # 1. Native source comparison v3
    native = load_json("01-tehnicka-validacija/native-source-comparison-v3/summary.json")
    primary = {c["case"]: c for c in native["primary"]}
    v.check(
        "P1 native-source-comparison-v3: multi_region end-to-end 66/66",
        primary["multi_region"]["end_to_end"]["citracer"]["exact"] == 66
        and primary["multi_region"]["end_to_end"]["citracer"]["n"] == 66,
    )

    # 2. Citracer overhead panel v2 (5 SQL oblika, konkurentni pgbench, 50 offline paketa)
    ov_sql = load_json("01-tehnicka-validacija/overhead-panel-v2/sql-panel/summary.json")["sql"]
    ov_cfm = load_json("01-tehnicka-validacija/overhead-panel-v2/gac-pgbench-confirm/summary.json")
    panel_sql = {
        "regional_pushdown": ov_sql["regional_pushdown"],
        "fdw_flow": ov_sql["fdw_flow"],
        "gac_finalize": ov_cfm["sql"]["gac_finalize"],
        "fdw_large": ov_sql["fdw_large"],
        "repartition": ov_sql["repartition"],
    }
    pcts = [q["overhead_pct"] for q in panel_sql.values()]
    v.close("P1 overhead-panel-v2: minimalni pomak medijana (-1.89%)", min(pcts), -1.89, tol=0.05)
    v.close("P1 overhead-panel-v2: maksimalni pomak medijana (+10.86%)", max(pcts), 10.86, tol=0.05)
    v.close("P1 overhead-panel-v2: gac_finalize (n=5) pomak medijana (+8.36%)",
            panel_sql["gac_finalize"]["overhead_pct"], 8.36, tol=0.05)
    v.close("P1 overhead-panel-v2: fdw_large pomak medijana (+3.60%)",
            panel_sql["fdw_large"]["overhead_pct"], 3.60, tol=0.05)
    v.close("P1 overhead-panel-v2: fdw_large uparena delta (+76.9 ms)",
            panel_sql["fdw_large"]["delta_median_ms"], 76.9, tol=0.1)
    v.close("P1 overhead-panel-v2: repartition pomak medijana (+1.91%)",
            panel_sql["repartition"]["overhead_pct"], 1.91, tol=0.05)

    # Provjera hash pariteta i nultog gubitka u redu iz sirovih zapisa
    all_recs = (
        [r for r in load_json("01-tehnicka-validacija/overhead-panel-v2/sql-panel/records.json")
         if not r.get("warmup") and r["query"] != "gac_finalize"]
        + [r for r in load_json("01-tehnicka-validacija/overhead-panel-v2/gac-pgbench-confirm/records.json")
           if not r.get("warmup")]
    )
    by_q: dict[str, set[str]] = {}
    for r in all_recs:
        by_q.setdefault(r["query"], set()).add(r["result_sha256"])
    full_recs = [r for r in all_recs if r["arm"] == "full"]
    v.check("P1 overhead-panel-v2: jednak result_sha256 i nulti gubitak u redu na svih 5 oblika",
            len(by_q) == 5
            and all(len(hashes) == 1 for hashes in by_q.values())
            and all(r.get("loss_observed") is False and r.get("capture_quality") == "complete" for r in full_recs))

    # Konkurentni pgbench (GAC 4c/4j, 20 s, prosjek 2 ponavljanja)
    pgb = ov_cfm["pgbench"]
    il_tps = statistics.mean(x["tps"] for x in pgb["IL"])
    fl_tps = statistics.mean(x["tps"] for x in pgb["FL"])
    il_p95 = statistics.mean(x["p95_ms"] for x in pgb["IL"])
    fl_p95 = statistics.mean(x["p95_ms"] for x in pgb["FL"])
    v.close("P1 overhead-panel-v2: pgbench FL vs IL TPS (-2.48%)", (fl_tps - il_tps) / il_tps * 100.0, -2.48, tol=0.1)
    v.close("P1 overhead-panel-v2: pgbench p95 latencija (1.801 ms vs 1.522 ms)", fl_p95 - il_p95, 0.279, tol=0.01)

    # Offline rekonstrukcija i fizički obračun (50 arhiviranih paketa)
    off = load_csv("01-tehnicka-validacija/overhead-panel-v2/offline-50-bundles.csv")
    off_ms = sorted(float(r["elapsed_ms"]) for r in off)
    off_rss = sorted(int(r["peak_rss_kib"]) for r in off)
    v.check("P1 overhead-panel-v2: offline panel sadrži 50 jedinstvenih paketa",
            len(off) == 50 and len({r["sha256"] for r in off}) == 50)
    v.close("P1 overhead-panel-v2: offline medijan trajanja (634.5 ms)", statistics.median(off_ms), 634.514, tol=0.2)
    v.close("P1 overhead-panel-v2: offline maksimum trajanja (2191.3 ms)", max(off_ms), 2191.280, tol=0.2)
    v.close("P1 overhead-panel-v2: offline medijan RSS (55.9 MiB / 57282 KiB)",
            statistics.median(off_rss) / 1024.0, 55.94, tol=0.05)

    # 3. Live diff localization
    diff_live = load_json("01-tehnicka-validacija/diff-localization-v1/live-baseline-v1/summary.json")
    v.check("P1 diff-localization-v1 (live): 48 parova i 8 stanja",
            diff_live["counts"]["pairs_evaluated"] == 48 and diff_live["distinct_states_evaluated"] == 8)

    # 4. Closed-loop accounting diff
    closed_ep = load_csv("01-tehnicka-validacija/accounting-diff-closed-loop-v1/episode-summary.csv")
    v.check("P1 accounting-diff-closed-loop-v1: epizodni sažetak neprazan", len(closed_ep) > 0)


def verify_h4(v: Verifier) -> None:
    s = load_json("02-h4-kompaktan-izlaz/h4-existing-evidence-v1/results/summary.json")
    v.check("H4: 18 parova (5 JOIN, 13 placement), 36 stanja, 72 verifikovana traga",
            s["equal_boundary_pairs"] == 18
            and s["included_pairs"]["join"] == 5
            and s["included_pairs"]["placement"] == 13
            and s["states"] == 36
            and s["raw_traces_verified"] == 72)
    v.check("H4: 12 od 13 placement parova mijenja worker ISF", s["placement_isf_changed_pairs"] == 12)
    hs = s["join_subplan_share"]
    v.close("H4: h_s medijana 97.84%", hs["median"] * 100.0, 97.8371, tol=0.02)
    v.close("H4: h_s raspon minimum 96.18%", hs["minimum"] * 100.0, 96.1842, tol=0.02)
    v.close("H4: h_s raspon maksimum 98.25%", hs["maximum"] * 100.0, 98.2527, tol=0.02)
    sens = {row["limit_bytes"]: row["pairs"] for row in s["sensitivity"]}
    v.check("H4: osjetljivost praga (16 KiB=13, 64 KiB=18, 256 KiB=18)",
            sens.get(16384) == 13 and sens.get(65536) == 18 and sens.get(262144) == 18)


def verify_h1(v: Verifier) -> None:
    # H1-F: FDW
    fdw = {r["contrast_id"]: r for r in load_csv("03-h1-pokazatelji/fdw-h1-v1/tables/KONTRASTI.csv")}
    v.close("H1-F: B/C pod 4x volumenom (160.55 -> 160.54 B/red)",
            float(fdw["fdw-line-volume-1"]["B_per_C_before"]), 160.55015, tol=0.01)
    v.close("H1-F: B/C nakon 4x volumena (160.54 B/red)",
            float(fdw["fdw-line-volume-1"]["B_per_C_after"]), 160.54329, tol=0.01)
    v.close("H1-F: B/C širina 32 B -> 64.28 B/red",
            float(fdw["fdw-line-width-1"]["B_per_C_before"]), 64.27929, tol=0.01)
    v.close("H1-F: B/C širina 512 B -> 545.58 B/red",
            float(fdw["fdw-line-width-2"]["B_per_C_after"]), 545.57729, tol=0.01)

    # H1-G: GAC temp
    gac_pairs = load_csv("03-h1-pokazatelji/gac-temp-h1-v1/tables/PAROVI.csv")
    sort_rows = [r for r in gac_pairs if r["contrast_id"] == "local-gac_fdw-sort-volume-1"]
    v.close("H1-G: Sort J_before = 1269.76 B/red", float(sort_rows[0]["J_before"]), 1269.76, tol=0.01)
    v.close("H1-G: Sort J_after = 1268.94 B/red", float(sort_rows[0]["J_after"]), 1268.9408, tol=0.01)

    # H1-E: Citus exchange
    ex_states = {r["state_id"]: r for r in load_csv("03-h1-pokazatelji/citus-exchange-h1-v1/tables/states.csv")}
    reshuffle = ex_states["16-reshuffle-high-memory"]
    v.close("H1-E: 16-reshuffle-high-memory ukupni bajtovi 31,483,128 B",
            float(reshuffle["target_file_bytes_median"]), 31483128.0, tol=1.0)
    v.close("H1-E: 16-reshuffle-high-memory lokalnost po fragmentima 2/3",
            float(reshuffle["locality_count_median"]), 2.0 / 3.0, tol=1e-4)

    # H1-temp-scope
    ts = load_csv("03-h1-pokazatelji/h1-temp-scope-v1/RESULTS.csv")
    gmax_abs = sum(int(r["correct"]) for r in ts if r["scope"] == "global_max" and r["view"] == "full" and r["representation"] == "absolute")
    gmax_norm = sum(int(r["correct"]) for r in ts if r["scope"] == "global_max" and r["view"] == "full" and r["representation"] == "normalized")
    gac_abs = sum(int(r["correct"]) for r in ts if r["scope"] == "gac_root" and r["view"] == "full" and r["representation"] == "absolute")
    gac_norm = sum(int(r["correct"]) for r in ts if r["scope"] == "gac_root" and r["view"] == "full" and r["representation"] == "normalized")
    v.check("H1 temp-scope: global_max full (apsolutni 8/16, normalizovani 16/16)",
            gmax_abs == 8 and gmax_norm == 16, f"abs={gmax_abs}, norm={gmax_norm}")
    v.check("H1 temp-scope: gac_root full (apsolutni 16/16, normalizovani 16/16)",
            gac_abs == 16 and gac_norm == 16, f"abs={gac_abs}, norm={gac_norm}")

    # H1-scale-transfer
    st = load_json("03-h1-pokazatelji/h1-scale-transfer-v1/results/summary.json")
    v.check("H1 scale-transfer: 9 stanja, 45 tragova, 6/6 vs 6/6 primarni i 18/18 svi volumeni",
            st["states"] == 9 and st["traces"] == 45
            and st["totals"]["primary"]["absolute"]["correct"] == 6
            and st["totals"]["primary"]["normalized"]["correct"] == 6
            and st["totals"]["all_reference_volumes"]["absolute"]["correct"] == 18
            and st["totals"]["all_reference_volumes"]["normalized"]["correct"] == 18)

    # H1-physical-transfer-v2
    pt = load_json("03-h1-pokazatelji/h1-physical-transfer-v2/RESULTS.json")
    v.check("H1 physical-transfer-v2: panel kompletan", bool(pt.get("panel_complete")))


def verify_h2(v: Verifier) -> None:
    # Feasibility (global vector vs path)
    feas = load_json("04-h2-grupisanje/h1-h2-feasibility-v1/results/summary.json")
    skew = feas["controlled_pair_summary"]["skew_only"]
    wm = feas["controlled_pair_summary"]["work_mem"]
    v.check("H2 izvodivost (globalni vektor): 18/20 identični vektori, 20/20 ista oznaka (skew)",
            skew["exact_same_vector"] == 18 and skew["pairs"] == 20 and skew["same_label"] == 20)
    v.check("H2 izvodivost (globalni vektor): 5/5 ista oznaka (work_mem)",
            wm["pairs"] == 5 and wm["same_label"] == 5)

    # Path clustering v2 (L1)
    pc = load_json("04-h2-grupisanje/path-clustering-v2/summary.json")
    v.check("H2 path-clustering-v2: k=5, 444 stanja, 936 putanja, 13/13 foldova",
            pc["selected_k"] == 5 and pc["states"] == 444 and pc["state_paths"] == 936 and pc["successful_folds"] == 13)
    all_m = pc["h2"]["all"]["macro"]
    co_m = pc["h2"]["coexistence"]["macro"]
    v.close("H2 L1 (svi, macro): FCM 0.10781", all_m["fcm_membership"], 0.10781, tol=1e-4)
    v.close("H2 L1 (svi, macro): FCM-dom 0.11432", all_m["fcm_dominant"], 0.11432, tol=1e-4)
    v.close("H2 L1 (svi, macro): k-means 0.11483", all_m["kmeans"], 0.11483, tol=1e-4)
    v.close("H2 L1 (koegzistencija, macro): FCM 0.22919", co_m["fcm_membership"], 0.22919, tol=1e-4)
    v.close("H2 L1 (koegzistencija, macro): FCM-dom 0.26066", co_m["fcm_dominant"], 0.26066, tol=1e-4)
    v.close("H2 L1 (koegzistencija, macro): k-means 0.26256", co_m["kmeans"], 0.26256, tol=1e-4)

    # Path description fidelity v1 (L2)
    fid = load_json("04-h2-grupisanje/path-description-fidelity-v1/summary.json")
    centers = fid["approaches"]["centers"]
    cm = centers["all"]["means"]
    v.close("H2 L2 (vjernost opisa, svi): meka mješavina 0.45979", cm["fcm_center_soft"], 0.45979, tol=1e-4)
    v.close("H2 L2 (vjernost opisa, svi): tvrdi FCM 0.36282", cm["fcm_center_hard"], 0.36282, tol=1e-4)
    v.close("H2 L2 (vjernost opisa, svi): k-means 0.38392", cm["kmeans_center"], 0.38392, tol=1e-4)
    v.check("H2 L2: kriterij nije zadovoljen (criterion_met == False)", centers["criterion_met"] is False)

    # Offline sensitivity v1 (L3)
    sens_rows = load_csv("04-h2-grupisanje/h2-offline-sensitivity-v1/tables/AGGREGATE.csv")
    by_key = {(r["profile"], r["calibration"], r["validation"], r["population"], r["method"]): r for r in sens_rows}
    f_fcm = by_key[("full4", "dominant", "family", "all", "full_fcm")]
    f_km = by_key[("full4", "dominant", "family", "all", "kmeans")]
    v.close("H2 L3 (full4, dominant, family, all): FCM MSE 0.12810", float(f_fcm["temp_brier"]), 0.12810, tol=1e-4)
    v.close("H2 L3 (full4, dominant, family, all): k-means MSE 0.10222", float(f_km["temp_brier"]), 0.10222, tol=1e-4)
    v.close("H2 L3 (full4, dominant, family, all): FCM worker greška 0.06250", float(f_fcm["worker_error"]), 0.06250, tol=1e-4)
    v.close("H2 L3 (full4, dominant, family, all): FCM coordinator greška 0.19370", float(f_fcm["coordinator_error"]), 0.19370, tol=1e-4)


def verify_h3(v: Verifier) -> None:
    # Controlled panel v2
    cp = load_json("05-h3-ponavljanje/h3-controlled-panel-v2/main-results/summary.json")
    v.check("H3 kontrolisani panel: 21 stanje, 105 mjerenih tragova, 18 parova, 129/129 kompletno",
            cp["states"] == 21 and cp["measured"] == 105 and cp["pairs"] == 18
            and cp["complete"] == 129 and cp["verified_traces"] == 129)
    fn = cp["factors"]["n"]
    fe = cp["factors"]["eu_share"]
    fd = cp["factors"]["delay_ms"]
    v.check("H3 panel: isti prototip 18/18 (n=6/6, eu_share=6/6, delay_ms=6/6)",
            fn["same_prototype"] == 6 and fe["same_prototype"] == 6 and fd["same_prototype"] == 6)
    v.check("H3 panel: stroga fizička sličnost (n=0/6, eu_share=6/6, delay_ms=6/6)",
            fn["strict_physical_similarity"] == 0 and fe["strict_physical_similarity"] == 6 and fd["strict_physical_similarity"] == 6)
    v.close("H3 panel: delay_ms TVD = 0.00000", fd["membership_tvd"]["maximum"], 0.0, tol=1e-9)

    # Path transfer v2
    pt = load_json("05-h3-ponavljanje/h3-path-transfer-v2/summary.json")
    v.check("H3 prenos putanja: 105 snimaka, 210 putanja, 42 stanja-putanje, 0 ekstrapolacija",
            pt["captures"] == 105 and pt["capture_paths"] == 210 and pt["eligible_state_paths"] == 42
            and all(val == 0 for val in pt["extrapolation"].values()))

    # Linked profiles v1
    lp = load_json("05-h3-ponavljanje/h3-linked-profiles-v1/data/summary.json")
    v.check("H3 uvezani profili: 21 stanje, 105 tragova, 18 poređenja",
            lp["states"] == 21 and lp["traces"] == 105 and lp["comparisons"] == 18)
    v.check("H3 uvezani profili: 18/18 jednaka struktura i temp lokacije",
            lp["structure"]["equal"] == 18 and lp["temp_locations"]["equal"] == 18)
    out = lp["outcomes"]
    v.check("H3 uvezani profili: 4 očuvana, 12 promijenjenih komponenti, 2 neodlučiva",
            out["preserved_selected_profile"] == 4
            and out["changed_component"] == 12
            and out["undecidable_full_profile"] == 2)


def main() -> int:
    v = Verifier()
    verify_manifest(v)
    verify_part1(v)
    verify_h4(v)
    verify_h1(v)
    verify_h2(v)
    verify_h3(v)
    print("-" * 60)
    print(f"Ukupno provjera: {v.passed + len(v.failed)} | Prošlo: {v.passed} | Palo: {len(v.failed)}")
    if v.failed:
        print("Neuspjele provjere:")
        for item in v.failed:
            print(f"  - {item}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
