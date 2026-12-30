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
    push = next(r for r in closed_ep if r["case_id"] == "regional-pushdown")
    times = [float(push[k]) / 1000 for k in ("before_runtime_ms", "after_runtime_ms")]
    v.check("P5 vodeći upit: medijani klijentskog trajanja u sekundama",
            [round(t, 1) for t in times] == [3.9, 1.4], str(times))

    # Kontrola računa iz planskog ispisa. Tri operatora prenose kumulativnih
    # 8.440 blokova, uključujući 7.365 na Hash Joinu u prvom polaznom tragu.
    index = load_csv("01-tehnicka-validacija/accounting-diff-closed-loop-v1/trace-index.csv")
    trace = next(r["trace_sha256"] for r in index if r["case_id"] == "regional-pushdown" and r["state_role"] == "before")
    runs = load_csv("06-reprezentacije-v1/inventar/execution_inventory.csv")
    gac = next(int(r["gac_temp_bytes"]) for r in runs if r["trace_sha256"] == trace) / 8192
    v.check("P5 upisi: korijen 8.440, zbir očitanja s ponavljanjem 32.685",
            gac == 8440 and 3 * gac + 7365 == 32685)


def verify_h4(v: Verifier) -> None:
    s = load_json("02-h4-kompaktan-izlaz/h4-existing-evidence-v1/results/summary.json")
    v.check("H4: 18 parova (5 JOIN, 13 placement), 36 stanja, 72 verifikovana traga",
            s["equal_boundary_pairs"] == 18
            and s["included_pairs"]["join"] == 5
            and s["included_pairs"]["placement"] == 13
            and s["states"] == 36
            and s["raw_traces_verified"] == 72)
    pairs = load_csv("02-h4-kompaktan-izlaz/h4-existing-evidence-v1/results/paired-results.csv")
    pair = next(p for p in pairs if p["pair_id"] == "shard-010:pair-dfae178e594f57ba4e37d7bf")
    v.close("H4 kolocirano spajanje u sekundama", float(pair["after_client_ms_median"]) / 1000, 0.15, tol=0.005)
    v.close("H4 nekolocirano spajanje u sekundama", float(pair["before_client_ms_median"]) / 1000, 15.6, tol=0.05)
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


def verify_active_submanifests(v: Verifier) -> None:
    subpkgs = [
        "06-reprezentacije-v1",
        "07-faza2-obuhvat",
        "08-revizija",
        "09-tpch-prenos",
        "10-tpch-mreza",
        "11-dopunska-validacija",
        "12-makro-profil-i-prenos",
    ]
    for pkg in subpkgs:
        pkg_dir = ROOT / pkg
        manifest = pkg_dir / "SHA256SUMS"
        missing = 0
        bad_hash = 0
        checked = 0
        for raw in manifest.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line:
                continue
            expected, rel = line.split(None, 1)
            rel = rel.lstrip("*").strip()
            target = pkg_dir / rel
            if not target.is_file():
                missing += 1
                continue
            if hashlib.sha256(target.read_bytes()).hexdigest() != expected:
                bad_hash += 1
            checked += 1
        v.check(
            f"SHA256SUMS integritet paketa {pkg} ({checked} fajlova)",
            checked > 0 and missing == 0 and bad_hash == 0,
            f"checked={checked}, missing={missing}, bad_hash={bad_hash}",
        )


def verify_four_mode_cost(v: Verifier) -> None:
    """Odjeljak 6.2.2, ogled na deset servera. Dvije osnovice imaju različit obračun."""
    folder = "11-dopunska-validacija/live-validacija/e2-cetverorezimski-trosak"
    rows = [r for r in load_csv(f"{folder}/izvrsenja.csv") if r["warmup"] == "False"]
    summary = load_json(f"{folder}/sazetak.json")
    contrasts = {(c["q"], c["kind"], c["contrast"]): c for c in summary["contrasts"]}
    full = [a for a in summary["arms"] if a["arm"] == "full"]
    v.check("P6 četverorežimski trošak: svi full snimci potpuni bez gubitka u baferu",
            len(full) == 2 and all(a["all_complete"] and a["queue_loss_runs"] == 0 for a in full)
            and all(r["complete"] == "True" and r["queue_loss"] == "False" for r in rows if r["arm"] == "full"))

    for query, vs_vanilla, vs_idle in (("fdw_flow", 12.9, 12.17), ("gac_finalize", 11.0, 11.58)):
        measured = [r for r in rows if r["q"] == query]
        times = {arm: [float(r["duration_ms"]) for r in measured if r["arm"] == arm]
                 for arm in ("vanilla", "idle", "auto_explain", "full")}
        balanced = all(len(t) == 12 for t in times.values())
        v.check(f"P6 {query}: 12 mjerenja po načinu rada i isti SQL rezultat",
                balanced and len({r["result_sha256"] for r in measured}) == 1)
        if not balanced:
            continue

        # Bez Citracera i uz snimanje mjerene su odvojene faze.
        baseline = statistics.median(times["vanilla"])
        active = statistics.median(times["full"])
        pct = 100 * (active / baseline - 1)
        saved = contrasts[query, "medijani (nezavisni)", "full vs vanilla"]
        v.check(f"P6 {query}: porast medijana prema bazi bez Citracera (+{vs_vanilla:.1f}%)",
                round(pct, 1) == vs_vanilla and round(pct, 2) == saved["pct"]
                and round(active - baseline, 1) == saved["abs_ms"], f"dobijeno={pct:.4f}%")
        if query == "gac_finalize":
            v.check("P6 gac_finalize: osnovica 2,11 s i dodatnih 0,23 s",
                    round(baseline / 1000, 2) == 2.11 and round((active - baseline) / 1000, 2) == 0.23)

        # Uz učitanu ekstenziju porede se susjedna izvršenja unutar iste faze.
        pairs = {}
        for r in measured:
            if r["arm"] in ("full", "idle"):
                key = (r["phase"], (int(r["rep"]) - 1) // 2)
                pairs.setdefault(key, {})[r["arm"]] = float(r["duration_ms"])
        ratios = [100 * (p["full"] / p["idle"] - 1) for p in pairs.values() if len(p) == 2]
        saved = contrasts[query, "upareno unutar faze", "full vs idle"]
        v.check(f"P6 {query}: medijan uparenih promjena prema neaktivnoj ekstenziji (+{vs_idle:.2f}%)",
                len(ratios) == saved["n_pairs"] == 12 and round(statistics.median(ratios), 2) == saved["pct"] == vs_idle)


def verify_active_packages(v: Verifier) -> None:
    verify_four_mode_cost(v)

    # Odjeljak 6.2.2: trošak snimanja, ponovo izračunat iz pojedinačnih izvršenja
    ts_rows = load_csv("11-dopunska-validacija/trosak-snimanja-v1/izvrsenja.csv")
    ts_meas = [r for r in ts_rows if r["zagrijavanje"] == "0"]
    v.check("P6 trošak snimanja: 192 mjerena izvršenja, sva ispravna, 108 potpunih tragova bez gubitka",
            len(ts_rows) == 216 and len(ts_meas) == 192
            and all(r["status"] == "complete" and r["ispravno"] == "1" for r in ts_rows)
            and sum(r["trag_potpun"] == "True" and r["gubitak"] == "False" for r in ts_rows) == 108)
    v.check("P6 trošak snimanja: isti SQL odgovor u svim izvršenjima istog upita i uslova",
            all(len({r["odgovor_sha256"] for r in ts_meas if (r["uslov"], r["upit"]) == k}) == 1
                for k in {(r["uslov"], r["upit"]) for r in ts_meas}))
    ts_pairs: dict = {}
    for r in ts_meas:
        ts_pairs.setdefault((r["uslov"], r["upit"]), {}).setdefault(r["krug"], {})[r["snimanje"]] = float(r["trajanje_ms"])
    # (uslov, upit): medijan razlike u ms, medijan razlike u %, broj sporijih parova
    for key, (ms, pct, slower) in {
        ("A", "1"): (65.5, 27.2, 8), ("A", "2"): (177.8, 10.8, 8), ("A", "3"): (227.3, 2.8, 5), ("A", "4"): (7417.4, 11.6, 8),
        ("B", "1"): (43.4, 22.5, 8), ("B", "2"): (82.9, 5.1, 8), ("B", "3"): (154.1, 1.6, 5), ("B", "4"): (596.0, 1.1, 5),
        ("C", "1"): (84.7, 24.3, 8), ("C", "2"): (287.8, 7.9, 6), ("C", "3"): (1601.3, 3.5, 5), ("C", "4"): (8390.9, 13.3, 8),
    }.items():
        prs = list(ts_pairs[key].values())
        d_ms = [p["da"] - p["ne"] for p in prs]
        v.check(f"P6 trošak snimanja: uslov {key[0]}, upit {key[1]} (+{pct}%, sporije {slower}/8)",
                len(prs) == 8 and sum(x > 0 for x in d_ms) == slower
                and abs(statistics.median(d_ms) - ms) < 0.06
                and abs(statistics.median(100 * (p["da"] / p["ne"] - 1) for p in prs) - pct) < 0.06)
    # Dopunski parovi: tabela koristi sve parove, glavne i dopunske
    ts_dir = "11-dopunska-validacija/trosak-snimanja-v1/dopunski-parovi"
    ts_q3 = [(p["ne"], p["da"]) for p in ts_pairs[("A", "3")].values()]
    ts_q3 += [(float(r["bez_ms"]), float(r["sa_ms"])) for r in load_csv(f"{ts_dir}/upit3-parovi/parovi.csv")]
    ts_q4 = [(p["ne"], p["da"]) for p in ts_pairs[("B", "4")].values()]
    ts_cpu = []
    for name in ("upit4-dva-jezgra", "upit4-isti-raspored"):
        blocks: dict = {}
        for r in load_csv(f"{ts_dir}/{name}/po-izvrsenju.csv"):
            blocks.setdefault(r["blok"], {})[r["nacin"]] = r
        for b in blocks.values():
            ts_q4.append((1000 * float(b["obicno"]["trajanje_s"]), 1000 * float(b["sa"]["trajanje_s"])))
            ts_cpu.append(100 * (float(b["sa"]["ukupno_cpu_s"]) / float(b["obicno"]["ukupno_cpu_s"]) - 1))
    without = [statistics.median(p["ne"] for p in ts_pairs["B", q].values()) / 1000 for q in ("1", "2", "3")]
    without.append(statistics.median(a for a, _ in ts_q4) / 1000)
    v.check("P6 dvojezgreni klaster: medijani bez snimanja u sekundama",
            [round(t, n) for t, n in zip(without, (2, 2, 1, 1))] == [0.20, 1.57, 10.5, 45.0], str(without))
    for label, prs, n, slower, sec, pct in (("upit 3, uslov A", ts_q3, 28, 20, 0.26, 3.2), ("upit 4, uslov B", ts_q4, 32, 23, 1.1, 2.4)):
        v.check(f"P6 trošak snimanja, svi parovi: {label} (+{pct}%, sporije {slower}/{n})",
                len(prs) == n and sum(b > a for a, b in prs) == slower
                and abs(statistics.median(b - a for a, b in prs) / 1000 - sec) < 0.02
                and abs(statistics.median(100 * (b / a - 1) for a, b in prs) - pct) < 0.06)
    v.check("P6 trošak snimanja: GAC obrada, medijani svih parova 8,38 i 8,62 s",
            round(statistics.median(a for a, _ in ts_q3) / 1000, 2) == 8.38
            and round(statistics.median(b for _, b in ts_q3) / 1000, 2) == 8.62)
    v.check("P6 trošak snimanja: spajanje na dva jezgra troši oko 16% više CPU-a, u 24/24 bloka",
            len(ts_cpu) == 24 and all(x > 0 for x in ts_cpu) and round(statistics.median(ts_cpu)) == 16)
    ts_min = load_csv(f"{ts_dir}/upit3-minuta/po-izvrsenju.csv")
    v.check("P6 GAC obrada bez snimanja: 5/20 skokova preko pune minute, 0/20 u kontroli",
            [(sum(r["cilj"] == c for r in ts_min), sum(r["cilj"] == c and float(r["trajanje_ms"]) > 10000 for r in ts_min))
             for c in ("57", "27")] == [(20, 5), (20, 0)])

    paired_ov = {(r["scenarij"], r["mjera"]): r for r in load_csv("08-revizija/rezultati/trosak-novi-sazetak.csv")}
    v.close("P6 upareni trošak (fdw_pgbench): SQL +5.41%",
            float(paired_ov[("fdw_pgbench", "SQL_posto")]["medijan"]), 5.41, tol=0.05)
    v.close("P6 upareni trošak (fdw_pgbench): pgbench TPS -5.28%",
            float(paired_ov[("fdw_pgbench", "TPS_posto")]["medijan"]), -5.28, tol=0.05)
    v.close("P6 upareni trošak (fdw_pgbench): pgbench p95 +5.48%",
            float(paired_ov[("fdw_pgbench", "p95_posto")]["medijan"]), 5.48, tol=0.05)

    cell2 = load_json("11-dopunska-validacija/cell-2vcpu-v1/rezultati.json")
    vt = cell2["validation_totals"]
    v.check("P6 kontrolni klaster 2 vCPU: 33/33 potpuna traga, 0 grešaka, 0 nepripisanih TCP bajtova",
            vt["reported_traces_total"] == 33 and vt["valid_and_complete"] == 33
            and vt["issue_count_total"] == 0 and vt["unattributed_tcp_bytes_all_distributed_traces"] == 0)
    v.close("P6 kontrolni klaster 2 vCPU: H4 repartition 31.97 MB (94.19% podplan)",
            cell2["exp3_h4_hidden_repartition_eu"]["repartition"]["repartition_subplan_share_median_pct"],
            94.19, tol=0.05)
    v.close("P6 kontrolni klaster 2 vCPU: izolovani trošak +7.47%",
            cell2["exp4_paired_overhead_2vcpu"]["isolated_6_abba_blocks_no_reg_auto_explain"]["block_delta_median_pct"],
            7.47, tol=0.05)

    # Poglavlje 7: kampanja O1 (500 mjerenja) i mikro-panel O2
    o1 = load_json("12-makro-profil-i-prenos/h1-kampanja-500/ishod.json")
    v.check("P7 O1 kampanja: 500 mjerenja (452 potpuna, 48 nepotpunih), 0 gubitaka, 500 v2 tragova",
            o1["ishodi"]["mjerenja"]["N"] == 500
            and o1["ishodi"]["mjerenja"]["potpuni"] == 452
            and o1["ishodi"]["mjerenja"]["nepotpuni"] == 48
            and o1["sirovo_prikupljanje"]["svih_deset_bez_prijavljenog_gubitka"] == 511
            and o1["novi_brojaci"]["v2"]["kanonski_trag_dostupan"] == 500)
    # Jedan zadatak čita par kolociranih shardova. Oba skena ulaze u zbir.
    tasks = load_csv("12-makro-profil-i-prenos/h1-kampanja-500/parovi-shardova.csv")
    by_worker = {}
    for task in tasks:
        rows = int(task["dozvola_rows"]) + int(task["zahtjev_p16_rows"])
        by_worker.setdefault(task["worker_host"], []).append(rows)
    per_pair = [n for counts in by_worker.values() for n in counts]
    v.check("P7 balans: oba čvora po 4.128, prosjek po paru shardova 1.032 i LB 0,25",
            len({t["task_node_id"] for t in tasks}) == len(tasks) == 8
            and len(by_worker) == 2 and all(sorted(c) == [0, 0, 0, 4128] for c in by_worker.values())
            and statistics.mean(per_pair) == 1032 and statistics.mean(per_pair) / max(per_pair) == 0.25,
            str(by_worker))

    o2 = load_json("12-makro-profil-i-prenos/h1-mikro-panel/sazetak.json")
    v.check("P7 O2 mikro-panel: 33 mjerenja, 0 odbačenih, broadcast 166.962 B (2 x 83.481 B)",
            o2["measured"] == 33 and o2["dropped"] == 0 and o2["status"] == "complete"
            and o2["episodes"]["bc_materialized"]["summary"]["F3.dBroadcast"]["median"] == 166962)
    b1_pre = o2["episodes"]["memorija_ha_mix_zapis_p16_m64k"]["runs"]
    b1_pos = o2["episodes"]["memorija_ha_mix_zapis_p16_s1m_h32m"]["runs"]
    # Sva četiri dijela vremena moraju poticati iz istog izvršenja.
    for series, expected in ((b1_pre, [1547, 153, 299, 819, 277]), (b1_pos, [1354, 69, 293, 764, 229])):
        m = sorted((r["metrics"] for r in series), key=lambda r: r["F6.root"])[1]
        parts = [m["F6.root"], m["F6.local.ms"], m["F6.rest:eu.ms"] + m["F6.rest:us.ms"],
                 m["F6.regional:eu.ms"], m["F6.regional:us.ms"]]
        v.check(f"P7 vođeni primjer: vremenski budžet za korijen od {expected[0]} ms",
                len(series) == 3 and [round(x) for x in parts] == expected
                and abs(sum(parts[1:]) - parts[0]) < 0.01, str(parts))
    reg_pre = [r["metrics"]["F6.regional:eu.ms"] + r["metrics"]["F6.regional:us.ms"] for r in b1_pre]
    reg_pos = [r["metrics"]["F6.regional:eu.ms"] + r["metrics"]["F6.regional:us.ms"] for r in b1_pos]
    ost_pre = [r["metrics"]["F6.rest:eu.ms"] + r["metrics"]["F6.rest:us.ms"] for r in b1_pre]
    ost_pos = [r["metrics"]["F6.rest:eu.ms"] + r["metrics"]["F6.rest:us.ms"] for r in b1_pos]
    v.check("P7 O2 vođeni primjer: razdvojeni rasponi t_reg i t_ost prije i poslije",
            max(reg_pos) < min(reg_pre) and max(ost_pos) < min(ost_pre))

    # Poglavlje 8: O4 (S0-S5), O5 (logistika 258), O6 (WAN r=0.997, TPC-H 17/22, transatlantski klaster)
    o4 = load_json("12-makro-profil-i-prenos/h3-makro-panel-s0-s5/state-medians.json")
    v.check("P8 O4 S0-S5: 90 mjerenih izvršenja (111 ukupno)",
            o4["measured_runs"] == 90 and o4["total_runs"] == 111)
    s0_med = o4["summary"]["gac_fanin"]["S0"]["medians"]
    v.close("P8 O4 gac_fanin S0: t_ost 223.6 ms (38.2%)", s0_med["t_ost"], 223.628, tol=0.2)
    v.check("P8 O4 gac_fanin S0: T_c = 562 (EU 281, US 281)",
            s0_med["T_c"] == 562 and s0_med["T_c_eu"] == 281 and s0_med["T_c_us"] == 281)

    # H3, proporcionalni rast. Omjer je B / Rg prije lokalnog filtera na GAC-u.
    o4_runs = load_csv("12-makro-profil-i-prenos/h3-makro-panel-s0-s5/runs-profile.csv")
    for family, expected in (("gac_fanin", 1.8), ("regional_aggregate", -19.1), ("repartition_join", -19.1)):
        ratios = {}
        for state in ("S0", "S4"):
            values = [int(r["B"]) / int(r["Rg"]) for r in o4_runs
                      if r["phase"] == "measured" and r["family"] == family and r["state"] == state]
            if len(values) == 5:
                ratios[state] = statistics.median(values)
        change = 100 * (ratios["S4"] / ratios["S0"] - 1) if len(ratios) == 2 else None
        v.check(f"P8 O4 {family}: promjena B/Rg od S0 do S4 ({expected:+.1f}%)",
                change is not None and round(change, 1) == expected, f"medijani za pet ponavljanja: {ratios}")

    o5_runs = load_csv("12-makro-profil-i-prenos/h3-logistika-faktorski/runs-profile.csv")
    o5_meas = [r for r in o5_runs if r["phase"] == "measured"]
    for state, expected in (("L0", 0), ("L3", 1338)):
        for query in ("q04_detail", "q04_partial"):
            blocks = [int(r["T_w"]) for r in o5_meas if r["state"] == state and r["query_id"] == query]
            v.check(f"P8 {query} {state}: upisi radnih čvorova u sva tri izvršenja",
                    blocks == [expected] * 3, str(blocks))
    o5_c = load_json("12-makro-profil-i-prenos/h3-logistika-faktorski/contrasts.json")
    v.check("P8 O5 logistika: 258 mjerenih (348 ukupno), 70 poređenja prema L0 (67 isti operatori, 48 puni režim)",
            len(o5_meas) == 258 and len(o5_runs) == 348 and len(o5_c) == 70
            and sum(1 for x in o5_c if x["same_ops"]) == 67
            and sum(1 for x in o5_c if x["regime_preserved"]) == 48)

    wan = load_json("12-makro-profil-i-prenos/h3-wan-prenos/summary.json")
    xs = [float(wan[q]["W60"]["Kf"]["med"]) for q in wan]
    ys = [float(wan[q]["contrast"]["delta_t_ost_ms"]) for q in wan]
    mx, my = statistics.mean(xs), statistics.mean(ys)
    r_wan = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(
        sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys)
    )
    v.close("P8 O5 WAN prenos (+60 ms): Pearsonova korelacija K_f vs delta t_ost (r = 0.997)", r_wan, 0.997, tol=0.001)
    v.close("P8 O5 log_q01_partial vs detail (+60 ms): t_ost 250.3 ms prema 10.786.9 ms",
            wan["log_q01_detail"]["W60"]["t_ost"]["med"], 10786.85, tol=0.5)

    tpch = load_json("09-tpch-prenos/summary.json")
    tpch_mreza_rows = load_csv("10-tpch-mreza/izvrsenja.csv")
    v.check("P8 O6 TPC-H: 16 osnovnih pitanja u 09-tpch-prenos (32 tačna traga) i 38 izvršenja u 10-tpch-mreza",
            tpch["questions"] == 16 and tpch["correct"] == 32 and len(tpch_mreza_rows) == 38)

    wan2 = load_json("11-dopunska-validacija/cell-2vcpu-wan-v1/wan-2w/results.json")
    wan3 = load_json("11-dopunska-validacija/cell-2vcpu-wan-v1/wan-3w/results.json")
    v.close("P8 transatlantski klaster (wan-2w): gac_join_fs1000 t_kor 18.02 s",
            wan2["W1_e2_fetch_size"]["states"]["gac_join_fs1000"]["gac_actual_ms"]["median"] / 1000.0, 18.02, tol=0.05)
    v.close("P8 transatlantski klaster (wan-2w): pushdown t_kor 459.3 ms",
            wan2["W1_e2_fetch_size"]["states"]["pushdown"]["gac_actual_ms"]["median"], 459.34, tol=0.5)
    w1_s = wan2["W1_e2_fetch_size"]["states"]
    v.close("P8 transatlantski klaster (wan-2w): porast US reziduala (31 -> 292 dohvata) +26.56 s",
            (w1_s["gac_join_fs500"]["t_ost_us_ms"]["median"] - w1_s["gac_join_fs5000"]["t_ost_us_ms"]["median"]) / 1000.0,
            26.557, tol=0.01)
    v.close("P8 transatlantski klaster (wan-2w): porast EU reziduala (31 -> 292 dohvata) +0.12 s",
            (w1_s["gac_join_fs500"]["t_ost_eu_ms"]["median"] - w1_s["gac_join_fs5000"]["t_ost_eu_ms"]["median"]) / 1000.0,
            0.118, tol=0.01)
    v.close("P8 transatlantski klaster (wan-3w): R^2 = 0.989",
            wan3["A_wan_kf"]["fit_us"]["r2"], 0.9887, tol=0.001)
    v.close("P8 transatlantski klaster (wan-3w): nagib 94.1 ms po dohvatu",
            wan3["A_wan_kf"]["fit_us"]["slope_ms_per_fetch"], 94.09, tol=0.1)

    # Poglavlja 9 i 10: O7 AUROC (Slika 39 i Tabela 22), FCM/KM valjanost i I_{j,m}, prenos O7->O8 i materijalizacija
    auroc = {(r["standardizacija"], r["vrsta"], r["naziv"]): r for r in load_csv("08-revizija/rezultati/h1-zakljucani-test.csv")}
    v.close("P9 O7 AUROC (z-std): 8D omjeri 97.25%",
            float(auroc[("z-standardizacija", "prikaz", "8D omjeri")]["vrijednost"]) * 100.0, 97.25, tol=0.02)
    v.close("P9 O7 AUROC (z-std): 11 logaritmovanih brojača 96.20%",
            float(auroc[("z-standardizacija", "prikaz", "8D log")]["vrijednost"]) * 100.0, 96.20, tol=0.02)
    v.close("P9 O7 AUROC (medijan/IQR): 8D omjeri 87.40%",
            float(auroc[("izvorna (medijan i IQR)", "prikaz", "8D omjeri")]["vrijednost"]) * 100.0, 87.40, tol=0.02)
    v.close("P9 O7 AUROC (medijan/IQR): 11 logaritmovanih brojača 97.43%",
            float(auroc[("izvorna (medijan i IQR)", "prikaz", "8D log")]["vrijednost"]) * 100.0, 97.43, tol=0.02)

    off_p = load_json("11-dopunska-validacija/offline-prijava/rezultati.json")
    v.check("P9 O7 reprodukcija K-means i FCM centara: 46/46 provjera",
            off_p["broj_provjera"] == 46 and all(x["ok"] for x in off_p["provjere_reprodukcije"]))
    val_rows = {(int(r["K"]), r["algoritam"]): r for r in load_csv("11-dopunska-validacija/offline-prijava/valjanost_zakljucani_centri.csv")}
    v.close("P9 O7 K=6 Silhouette: K-means 0.686", float(val_rows[(6, "K-means")]["silhouette"]), 0.6863, tol=0.001)
    v.close("P9 O7 K=6 Silhouette: FCM 0.687", float(val_rows[(6, "FCM (m=2)")]["silhouette"]), 0.6866, tol=0.001)
    v.close("P9 O7 K=6 FPC (FCM): 0.804", float(val_rows[(6, "FCM (m=2)")]["FPC"]), 0.8036, tol=0.001)
    ijm_rows = load_csv("11-dopunska-validacija/offline-prijava/vaznost_I_jm.csv")
    max_drep = max(float(r["I_jm"]) for r in ijm_rows if r["pokazatelj"] == "D_rep/W")
    max_isf = max(float(r["I_jm"]) for r in ijm_rows if r["pokazatelj"] == "ISF_W")
    v.close("P9 O7 maksimalna važnost I_{j,m}: D_rep/W = 3.00", max_drep, 2.995, tol=0.01)
    v.close("P9 O7 maksimalna važnost I_{j,m}: ISF_W = 2.67", max_isf, 2.665, tol=0.01)

    prenos = {(r["skup"], r["podskup"], r["metoda"]): r for r in load_csv("08-revizija/rezultati/h3-prenos.csv")}
    nl_km = prenos[("nova logistika", "sve", "KM tvrdo")]
    v.close("P9 prenos O7->O8 (nova logistika, KM tvrdo): dobitak 3.54%", float(nl_km["dobitak_posto"]), 3.54, tol=0.05)
    v.close("P9 prenos O7->O8 (nova logistika, KM tvrdo): porast MSE +0.244", float(nl_km["rast_MSE"]), 0.2439, tol=0.001)
    v.check("P9 prenos O7->O8 (nova logistika, KM tvrdo): ne prolazi kriterije A i B",
            nl_km["prolazi_A"] == "False" and nl_km["prolazi_B"] == "False")

    mv = load_json("11-dopunska-validacija/live-validacija/e1-materijalizacija/isplativost.json")
    v.check("P10 studija materijalizacije: 4 scenarija, svi identični rezultati, prag isplativosti ~1 osvježavanje",
            len(mv) == 4 and all(x["identical_result"] and 0.95 <= x["N_star_time"] <= 1.05 for x in mv))


def verify_profile_examples(v: Verifier) -> None:
    """Ponovi primjere iz poglavlja 9 bez zavisnosti od radnih bilježnica."""
    root = "06-reprezentacije-v1"
    absolute = ("W", "R_g", "T_w_bytes", "T_w_max_worker_bytes", "T_c_bytes",
                "W_spread_abs", "W_isf_denom_abs", "C", "K_times_S", "R_f", "D_rep_bytes")
    ratios = ("DRF", "Tw_over_W", "Tw_max_over_W", "Tc_over_W", "ISF_W",
              "fdw_visit_cap", "fdw_local_rej", "D_rep_over_W")

    # Za svaki region istog izvršenja grane se numerišu kao u aggregate_state_paths.
    branches = {}
    for row in load_csv(f"{root}/inventar/path_inventory.csv"):
        if row["campaign_id"] in ("corpus", "h1_physical", "formula"):
            branches.setdefault((row["execution_id"], row["region"]), []).append(row)
    repeats = {}
    for rows in branches.values():
        for i, row in enumerate(sorted(rows, key=lambda r: (r["fdw_branch_id"], r["path_id"]))):
            key = (row["campaign_id"], row["state_id"], row["region"], i)
            repeats.setdefault(key, []).append(row)

    paths, features, families = {}, {}, {}
    for key, rows in repeats.items():
        if not all(r[k] for r in rows for k in ratios):
            continue
        p = {k: statistics.median(float(r[k]) for r in rows) for k in absolute + ratios}
        paths[key] = p
        families[key] = rows[0]["semantic_sql_family"]
        features[key] = [p[k] if k in ("ISF_W", "fdw_local_rej") else math.log1p(p[k]) for k in ratios]
    v.check("P9 razvojna arhiva: 1.180 od 1.184 putanje", len(repeats) == 1184 and len(paths) == 1180)

    # Redoslijed čitanja od GAC-a do radnih čvorova. Na slici su medijani u izvornim jedinicama.
    def displayed(group, drf_decimals=0):
        fill, reject, drf, tc, tw, peak, imbalance, exchange = (
            statistics.median(p[k] for p in group) for k in
            ("fdw_visit_cap", "fdw_local_rej", "DRF", "Tc_over_W", "Tw_over_W", "Tw_max_over_W", "ISF_W", "D_rep_over_W")
        )
        return (round(100 * fill, 1), round(100 * reject), round(drf, drf_decimals), round(tc),
                round(tw), round(peak), round(imbalance, 2), round(exchange))

    example = paths["corpus", "shard-001:shard-001-cond-990c6ca8aaae6b9b617b", "eu", 0]
    v.check("P9 EU: osam pokazatelja jedne putanje", displayed([example], drf_decimals=1) == (99.8, 3, 1.8, 64, 66, 34, 0.03, 56))
    frozen = load_json(f"{root}/modeli/model_freeze_v1_1_zscore.json")["models_by_rep"]["P_core_8D"]
    centers = frozen["by_K"]["6"]["fcm"]["centers"]
    scaler = frozen["scaler"]
    groups = [[] for _ in centers]
    for key, x in features.items():
        z = [(a - b) / c for a, b, c in zip(x, scaler["center"], scaler["scale"])]
        # Najbliži centar ima najveću FCM pripadnost.
        k = min(range(len(centers)), key=lambda i: math.dist(z, centers[i]))
        groups[k].append(paths[key])
    expected = (
        (722, 99.2, 0, 1, 49, 0, 0, 0.03, 0),
        (73, 50.0, 75, 1, 0, 0, 0, 1.00, 0),
        (73, 99.0, 77, 1, 46, 0, 0, 0.03, 0),
        (70, 99.5, 3, 3, 44, 121, 66, 0.01, 52),
        (77, 99.5, 0, 4, 31, 50, 27, 0.04, 0),
        (165, 2.0, 0, 1914, 0, 0, 0, 0.04, 0),
    )
    for k, group in enumerate(groups):
        actual = (len(group), *displayed(group))
        v.check(f"P9 FCM: broj putanja i medijani, centar {k}", actual == expected[k], str(actual))

    # Razlika dviju skaliranih koordinata ne zavisi od zajedničkog centra.
    base, a, b = [("h1_physical", f"active_users-{s}", "eu", 0)
                  for s in ("regional-250000", "regional-1000000", "gac_high-250000")]
    raw = {key: [p[k] for k in absolute] for key, p in paths.items()}
    for label, vectors, target in (("omjeri", features, (1.78, 4.52)), ("sirovi brojači", raw, (3.30, 0.83))):
        train = [x for key, x in vectors.items() if families[key] != families[base]]
        scales = []
        for col in zip(*train):
            q1, _, q3 = statistics.quantiles(col, method="inclusive")
            scales.append(q3 - q1 if q3 - q1 >= 1e-12 else statistics.pstdev(col))
        distances = []
        for other in (a, b):
            d = math.sqrt(sum(((x - y) / s) ** 2 for x, y, s in
                              zip(vectors[base], vectors[other], scales) if s >= 1e-12))
            distances.append(round(d, 2))
        v.check(f"P9 EU: udaljenosti za slučajeve A i B, {label}", tuple(distances) == target, str(distances))


def main() -> int:
    v = Verifier()
    verify_manifest(v)
    verify_part1(v)
    verify_h4(v)
    verify_h1(v)
    verify_h2(v)
    verify_h3(v)
    verify_active_submanifests(v)
    verify_active_packages(v)
    verify_profile_examples(v)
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
