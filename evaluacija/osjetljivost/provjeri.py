#!/usr/bin/env python3
"""Brza provjera dopunskih analiza, bez ponovnog učenja i bez vanjskih paketa."""
import argparse
import csv
import hashlib
import json
from collections import Counter, defaultdict
from math import isclose
from pathlib import Path
from statistics import mean, median

from kontrola_prenosa import check as check_transfer
from obuhvat import check as check_coverage
from sirina_kljuca import check as check_width

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "podaci"
EVIDENCE = HERE.parents[1] / "dokazi/08-revizija/rezultati"
RESULTS = HERE / "rezultati"


def read(file):
    with file.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def same(a, b, where):
    if not isclose(float(a), float(b), abs_tol=2e-9, rel_tol=0):
        raise ValueError(f"{where}: {a} umjesto {b}")


def verify_files(candidate):
    checked = set()
    for line in (HERE / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ", 1)
        path = HERE / name
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Sadržaj se razlikuje od manifesta: {name}")
        if path.parent == RESULTS:
            checked.add(path.name)
    assert checked == {file.name for file in RESULTS.glob("*.csv")}
    if candidate is None:
        return
    assert candidate.resolve() != RESULTS, "Navedite direktorij novog obračuna"
    assert {p.name for p in candidate.glob("*.csv")} == checked
    for name in sorted(checked):
        old, new = read(RESULTS / name), read(candidate / name)
        assert len(old) == len(new), name
        for i, (a, b) in enumerate(zip(old, new), 2):
            assert a.keys() == b.keys(), name
            for k, v in a.items():
                if b[k] != v:
                    same(b[k], v, f"{name}, red {i}, {k}")
    print(f"Ponovljeni obračun odgovara referentnim tabelama ({len(checked)} CSV).")


def summaries(table):
    by_family = defaultdict(dict)
    for row in read(RESULTS / (table + "_familije.csv")):
        key = (row["uzorak"], row["skala"], row["mjera"])
        assert row["familija"] not in by_family[key]
        by_family[key][row["familija"]] = (float(row["vrijednost"]), int(row["putanje"]))
    totals = {}
    for row in read(RESULTS / (table + ".csv")):
        key = (row["uzorak"], row["skala"], row["mjera"])
        assert key not in totals
        data = by_family[key]
        assert len(data) == int(row["familije"])
        values, counts = zip(*data.values())
        assert sum(counts) == int(row["putanje"])
        same(mean(values), row["prosjek"], key)
        assert float(row["donja"]) <= float(row["prosjek"]) <= float(row["gornja"])
        totals[key] = row
    assert totals.keys() == by_family.keys()
    return totals, by_family


def check_mechanisms(h1):
    groups = defaultdict(list)
    for r in read(RESULTS / "h1_mehanizmi.csv"):
        key = r["uzorak"], r["skala"], r["mehanizam"]
        groups[key].append(r)
    methods = ("omjeri", "log", "DRF", "tri_znaka")
    print("H1 po mehanizmu: skala, razlika, familije, parovi, AUROC (%) za", *methods)
    for scale in ("median_iqr", "zscore"):
        for case in ("sve", "potpune"):
            main = groups[case, scale, "sve"]
            for method in ("omjeri", "log", "vrijeme", "sirovi"):
                same(mean(float(r[method]) for r in main), h1[case, scale, method]["prosjek"], method)
            # Ako se promijeni samo agregacija, skupovi pozitivnih brojača su isti.
            for r in groups[case, scale, "agregacija"]:
                same(r["tri_znaka"], 0.5, r["familija"])
            for label in ("razmjena", "upis_radni", "upis_koordinator"):
                for r in groups.get((case, scale, label), []):
                    same(r["tri_znaka"], 1.0, r["familija"])
        for label, n, pairs in (("sve", 15, 1681), ("agregacija", 4, 109),
                                ("razmjena", 4, 72), ("upis_radni", 6, 107),
                                ("upis_koordinator", 8, 103)):
            rows = groups["sve", scale, label]
            assert len(rows) == len({r["familija"] for r in rows}) == n
            assert sum(int(r["razliciti"]) for r in rows) == pairs
            scores = {m: mean(float(r[m]) for r in rows) for m in methods}
            print(scale, label, n, pairs, *(f"{100 * scores[m]:.2f}" for m in methods))
            if label == "agregacija":
                assert all(float(r["omjeri"]) > float(r["log"]) for r in rows)
            elif label in ("upis_radni", "upis_koordinator"):
                assert scores["log"] > scores["omjeri"]
            elif label == "razmjena":
                assert (scores["omjeri"] > scores["log"]) == (scale == "zscore")
            # Posljednja dva prikaza daju iste ocjene pri oba skaliranja.
            if scale == "zscore":
                reference = groups["sve", "median_iqr", label]
                for m in ("DRF", "tri_znaka"):
                    same(scores[m], mean(float(r[m]) for r in reference), (label, m))
        assert ("potpune", scale, "razmjena") not in groups


def check_tables():
    h1, _ = summaries("h1")
    check_mechanisms(h1)
    h2, detail = summaries("h2")
    omission, _ = summaries("izostavljanje")
    for r in read(EVIDENCE / "h1-auroc.csv"):
        if r["varijanta"] != "ispravljeno":
            continue
        scale = {"medijan/IQR": "median_iqr", "z-standardizacija": "zscore"}[r["standardizacija"]]
        for kind, cols in [(r["prikaz"], ("AUROC", "donja", "gornja")),
                           ("omjeri-" + r["prikaz"], ("omjeri_minus_prikaz", "razlika_donja", "razlika_gornja"))]:
            if kind != "omjeri-omjeri":
                row = h1["sve", scale, kind]
                for k, q in zip(("prosjek", "donja", "gornja"), cols):
                    same(row[k], r[q], (scale, kind, k))
    methods = {"KM tvrdo": "KM", "FCM meko": "FCM", "KM meko": "KM_meko"}
    n = 0
    for row in read(DATA / "h2_zakljucani_test.csv"):
        if row["K"] in ("2", "4", "6") and row["metoda"] in methods and row["mse_mjesovite"]:
            key = ("sve", "zscore", methods[row["metoda"]] + "_K" + row["K"])
            same(detail[key][row["sql_familija"]][0], row["mse_mjesovite"], key)
            n += 1
    assert n == 99
    for scale in ("median_iqr", "zscore"):
        for case in ("sve", "bez_Tc", "potpune", "samo_test_potpune"):
            filtered = "potpune" in case
            for data, metric, counts in ((h1, "omjeri-log", (551, 13) if filtered else (661, 15)),
                                         (h2, "FCM-KM", (115, 9) if filtered else (201, 11))):
                row = data[case, scale, metric]
                assert (int(row["putanje"]), int(row["familije"])) == counts
                a, b = metric.split("-")
                same(float(data[case, scale, a]["prosjek"]) - float(data[case, scale, b]["prosjek"]),
                     row["prosjek"], (case, metric))
        for method in ("KM", "FCM"):
            same(omission["Tc", scale, method]["prosjek"], h2["bez_Tc", scale, method]["prosjek"], method)
        seeds = [r for r in read(RESULTS / "inicijalizacije.csv")
                 if r["mjera"] == "FCM-KM" and r["skala"] == scale]
        assert sorted(int(r["uzorak"]) for r in seeds) == list(range(101, 111))
    transfer = read(RESULTS / "prenos.csv")
    assert len(transfer) == 4
    same(mean(float(r["razvojna"]) for r in transfer), omission["sve", "zscore", "FCM_sve_K6"]["prosjek"], "K=6")
    same(sum(float(r["udio_porasta"]) for r in transfer), 1, "Udio porasta")
    for r in transfer:
        same((float(r["logistika"]) - float(r["razvojna"])) / 4, r["porast"], r["mehanizam"])


def check_leading_query():
    """Oba ponavljanja vodećeg upita, po jedna „prije” i „poslije” izvedba."""
    evidence = EVIDENCE.parents[1]
    inventory = evidence / "06-reprezentacije-v1/inventar"
    index = read(evidence / "01-tehnicka-validacija/accounting-diff-closed-loop-v1/trace-index.csv")
    states = {row["trace_sha256"]: row["state_role"] for row in index
              if row["case_id"] == "regional-pushdown"}
    assert Counter(states.values()) == {"before": 2, "after": 2}
    runs = [r for r in read(inventory / "execution_inventory.csv") if r["trace_sha256"] in states]
    assert len(runs) == 4 and len({r["result_sha256"] for r in runs}) == 1
    branches = defaultdict(list)
    for p in read(inventory / "path_inventory.csv"):
        if p["trace_sha256"] in states:
            branches[p["trace_sha256"]].append(p)
    assert set(branches) == set(states)
    for r in runs:
        key = r["trace_sha256"]
        before = states[key] == "before"
        assert (int(r["gac_temp_bytes"]) > 0) == before
        paths = branches[key]
        totals = tuple(sum(int(p[k]) for p in paths) for k in ("K_fetch", "W", "R_g"))
        assert totals == ((644, 641806, 641806) if before else (2, 573006, 22))
        assert len(paths) == (4 if before else 2)
        for p in paths:
            flags = tuple(p[k] == "true" for k in ("regional_agg_present", "repartition_present",
                                                  "worker_spill_present", "regional_spill_present"))
            assert flags == (not before, False, not before, before)


def check_episodes():
    """Provjeriti obuhvat i obje razine usrednjavanja bez ponovnog učenja."""
    groups = defaultdict(dict)
    for row in read(HERE / "epizode.csv"):
        group = groups[row["prikaz"], row["skala"]]
        assert row["familija"] not in group
        group[row["familija"]] = row
        for method in ("KM", "FCM"):
            same(row[method], mean(float(row[f"{method}_K{k}"]) for k in (2, 4, 6)), method)
        same(row["FCM-KM"], float(row["FCM"]) - float(row["KM"]), row["familija"])
    variants = {"zbir+GAC", "prosjek+GAC", "zbir", "zbir+GAC potpuni",
                "zamjena_Tc_bez_zadataka", "zamjena_Tc_sa_zadacima"}
    assert set(groups) == {(v, s) for v in variants for s in ("median_iqr", "zscore")}
    for (variant, scale), rows in groups.items():
        assert len(rows) == 15
        assert sum(int(r["mjesovite"]) for r in rows.values()) == (207 if variant == "zbir+GAC potpuni" else 255)
        if variant == "zbir+GAC":
            scores = tuple(round(mean(float(r[k]) for r in rows.values()), 4) for k in ("KM", "FCM", "FCM-KM"))
            assert scores == {"median_iqr": (0.1920, 0.1767, -0.0154),
                              "zscore": (0.1184, 0.1260, 0.0077)}[scale]


def check_plans():
    graphs = read(HERE / "planovi.csv")
    assert len({r["trace_sha256"] for r in graphs}) == 102
    source = HERE.parents[1] / "benchmarks/reprezentacije-v1/inventar/path_inventory.csv"
    cases = {(r["trace_sha256"], r["path_id"]): r for r in read(source)
             if r["campaign_id"] in {"corpus", "formula", "h1_physical"}
             and int(r["local_coord_tasks"] or 0)}
    assert set(cases) == {(r["trace_sha256"], r["path_id"]) for r in graphs}
    assert len(graphs) == len(cases) == 184
    for r in graphs:
        orig = cases[r["trace_sha256"], r["path_id"]]
        assert int(r["zadaci"]) == int(orig["local_coord_tasks"]) == 1
        assert int(r["zasebni_planovi"]) == 0 and r["obuhvat"] == "partial"
        assert float(r["primljeno_od_zadatka"].split()[0]) > 0
        assert r["pid_zadatka"] in {"razlicit", "nema_zapisa"}
        assert int(r["vanjski_blokovi"]) + int(r["priprema_blokovi"]) == int(r["blokovi"]) > 0
        for blocks, size in (("vanjski_blokovi", "T_c_outer_bytes"),
                             ("priprema_blokovi", "T_c_internal_bytes"), ("blokovi", "T_c_bytes")):
            assert int(r[blocks]) * 8192 == float(orig[size])
    assert sum(r["pid_zadatka"] == "razlicit" for r in graphs) == 36
    assert sum(int(r["vanjski_blokovi"]) == 0 for r in graphs) == 8


def check_paths():
    dev = [r for r in read(DATA / "putanje.csv") if r["skup"] == "razvojni"]
    labels = ["regionalna_agregacija", "repartition", "upis_workera", "upis_koordinatora"]
    for r in dev:
        assert [int(r[k]) for k in labels[1:]] == [float(r[k]) > 0 for k in ("D_rep", "T_w", "T_c")]
    mixed = [r for r in dev if sum(int(r[k]) for k in labels) >= 2]
    assert (len(dev), len(mixed)) == (1180, 201)
    for row in read(RESULTS / "pragovi.csv"):
        errors = defaultdict(list)
        for r in mixed:
            predicted = float(r["W"]) > float(row["prag"]) * float(r["R_g"])
            errors[r["sql_familija"]].append(int(predicted) - int(r[labels[0]]))
        all_errors = [e for values in errors.values() for e in values]
        assert len(errors) == 11
        assert all_errors.count(-1) == int(row["propusti"])
        assert all_errors.count(1) == int(row["pogresne_prijave"])
        same(mean(e*e for e in all_errors)/4, row["po_putanji"], "MSE putanja")
        same(mean(mean(e*e for e in v) for v in errors.values())/4, row["po_familiji"], "MSE familija")


def check_controls():
    evidence = HERE.parents[1] / "dokazi"
    panel = evidence / "01-tehnicka-validacija/diff-localization-v1/live-baseline-v1"
    pairs = json.loads((panel / "pair-results.json").read_text(encoding="utf8"))
    totals = [p["accuracy"]["worker_total"] for p in pairs]
    assert len(totals) == 48 and all(r["reference_coverage"] == {"comparable": 2} for r in totals)
    assert sum(r["known_changes"] for r in totals) == sum(r["exact_changes"] for r in totals) == 60
    assert sum(r["known_unchanged"] for r in totals) == 36

    probes = evidence / "11-dopunska-validacija"
    edges = read(probes / "validacija-tacnosti-probe/l3.csv")
    assert {(r["max_events"], r["matched"], r["complete"]) for r in edges
            if r["label"].startswith("L3-edge")} == {("31", "16", "False"), ("32", "32", "True")}
    rows = read(probes / "trosak-snimanja-v1/dopunski-parovi/upit4-isti-raspored/po-izvrsenju.csv")
    blocks = defaultdict(dict)
    for row in rows:
        block = blocks[row["blok"]]
        assert row["nacin"] not in block and int(row["mjesto"]) == len(block) + 1
        block[row["nacin"]] = float(row["trajanje_s"])
    orders = Counter(tuple(b) for b in blocks.values())
    assert len(orders) == 6 and set(orders.values()) == {2}
    assert all(set(b) == {"sa", "obicno", "raspored"} for b in blocks.values())
    differences = [b["sa"] - b["raspored"] for b in blocks.values()]
    assert sum(d > 0 for d in differences) == 11
    same(median(differences), 1.477, "snimanje u odnosu na brojanje redova")
    # Server bilježi sve upise na uređaj, ne samo privremene blokove operatora.
    disk = {(r["blok"], r["nacin"]): float(r["coord-1_upis_MB"]) for r in rows}
    extra = [disk[k, "raspored"] - disk[k, "obicno"] for k in blocks]
    assert len(extra) == 12 and min(extra) > 0
    assert round(median(extra)) == 355


def check_materialization():
    """Poredi odvojena mjerenja po upitu i kašnjenju, bez zagrijavanja."""
    live = HERE.parents[1] / "dokazi/11-dopunska-validacija/live-validacija"
    conditions = defaultdict(lambda: defaultdict(list))
    seen = set()
    for r in read(live / "e1-materijalizacija/izvrsenja.csv"):
        if r["warmup"] == "True":
            continue
        assert r["status"] == "complete" and r["valid"] == r["complete"] == "True"
        assert r["run_id"] not in seen
        seen.add(r["run_id"])
        conditions[r["q"], r["wan_ms"]][r["arm"]].append(r)
    assert conditions.keys() == {(q, w) for q in ("q1_fanin", "q2_preagg") for w in ("0", "60")}
    for key, arms in conditions.items():
        assert set(arms) == {"direct", "read", "refresh"}
        assert all(len(v) == 5 and {int(r["rep"]) for r in v} == set(range(1, 6)) for v in arms.values())
        answers = {r["result_sha256"] for r in arms["direct"] + arms["read"]}
        assert len(answers) == 1 and len(answers.pop()) == 64
        for field in ("W_rows", "B_fdw_bytes"):
            value, = {float(r[field]) for r in arms["direct"] + arms["refresh"]}
            assert value > 0
        # Čitanje nema FDW granu. Prazna ćelija za B nije izmjereni TCP brojač.
        assert all(r["B_fdw_bytes"] == "" and float(r["W_rows"]) == 0 for r in arms["read"])
        times = {a: [float(r["duration_ms"]) for r in rows] for a, rows in arms.items()}
        if key == ("q1_fanin", "60"):
            assert round(median(times["read"])) == 52
            for arm in ("direct", "refresh"):
                assert round(median(times[arm]) / 1000, 1) == 24.6
        upper = max(times["refresh"]) + 2 * max(times["read"])
        lower = 2 * min(times["direct"])
        assert upper < lower
        print("Osvježavanje i dva čitanja, dva direktna izvršenja (ms)", *key, round(upper), round(lower))


def check_inflow():
    """Svi kandidati za H4. Zasebno prebroj parove iznad granice malog priliva."""
    evidence = HERE.parents[1] / "dokazi"
    inventory = evidence / "06-reprezentacije-v1/inventar"
    audit = read(evidence / "02-h4-kompaktan-izlaz/h4-existing-evidence-v1/results/selection-audit.csv")
    states = defaultdict(list)
    paths = defaultdict(list)
    for r in read(inventory / "execution_inventory.csv"):
        if r["campaign_id"] == "corpus":
            states[r["state_id"]].append(r)
    for p in read(inventory / "path_inventory.csv"):
        if p["campaign_id"] == "corpus":
            paths[p["execution_id"]].append(p)
    used, counts = set(), Counter()
    for pair in audit:
        small = pair["included"] == "True"
        join = pair["kind"] == "join"
        answers, flows, sizes = set(), set(), set()
        for side in ("before", "after"):
            runs = states[pair[side]]
            assert len(runs) == 2 and {r["repetition_id"] for r in runs} == {"1", "2"}
            for r in runs:
                assert r["trace_valid"] == r["trace_complete"] == r["attribution_complete"] == "true"
                key = r["execution_id"]
                assert key not in used and len(r["result_sha256"]) == 64
                used.add(key)
                answers.add(r["result_sha256"])
                branches = sorted(paths[key], key=lambda p: p["region"])
                assert 0 < len(branches) == len({p["region"] for p in branches}) == int(r["path_count"])
                assert all(p["fdw_status"] == "observed" for p in branches)
                flows.add(tuple((p["region"], int(p["R_g"]), int(p["K_fetch"])) for p in branches))
                sizes.add(tuple(int(p["B"]) for p in branches))
                assert sum(int(p["B"]) for p in branches) == int(r["fdw_total_bytes"])
                assert (int(r["fdw_total_bytes"]) <= 64 * 1024) == small
                exchange = join and side == "before"
                for p in branches:
                    assert p["exchange_status"] == ("observed" if exchange else "not_applicable")
                    assert p["repartition_present"] == ("true" if exchange else "false")
                    assert (int(p["D_rep_bytes"]) > 0) == exchange
        assert len(answers) == len(flows) == 1
        counts[small, join, len(sizes) == 1] += 1
    assert len(used) == 204
    assert counts == {(True, True, True): 5, (True, False, True): 13,
                      (False, True, True): 24, (False, True, False): 2, (False, False, True): 7}
    moved = [r for r in read(DATA / "h4_parovi.csv") if r["tip"] == "raspored shardova"
             and float(r["max_prema_prosjeku_poslije"]) < float(r["max_prema_prosjeku_prije"])]
    assert len(moved) == 12
    assert sum(float(r["trajanje_ms_poslije"]) > float(r["trajanje_ms_prije"]) for r in moved) == 10
    print("H4. Isti broj redova i dohvata po regionu u 51 paru, isti bajtovi u 49.")


def check_measurements():
    clocks = read(HERE / "satovi.csv")
    source = HERE.parents[1] / "dokazi/12-makro-profil-i-prenos/h1-kampanja-500/izvrsenja.csv"
    assert [(r["red"], r["id"]) for r in clocks] == [
        (r["red"], r["id"]) for r in read(source) if r["vrsta"] == "mjerenje"]
    assert len(clocks) == 500 and sum(int(r["segmenti"]) for r in clocks) == 14853
    assert round(median(float(r["maks_ms"]) for r in clocks), 2) == 0.42
    assert sum(int(r["isti_sat"]) for r in clocks) == 81
    assert sum(int(r["razliciti_satovi"]) for r in clocks) == 116
    margins = []
    for row in clocks:
        margin = row["min_razmak_umanjen_za_nesigurnost_ms"]
        if int(row["isti_sat"]) + int(row["razliciti_satovi"]):
            assert float(margin) > 0
            margins.append(float(margin))
        else:
            assert not margin
        # Dvije grane, po jedan prelaz, iako se parametrizovana naredba izvrši 32 puta.
        if row["id"].startswith("fdw_13_z_"):
            assert (int(row["isti_sat"]), int(row["razliciti_satovi"])) == (0, 1)
    assert len(margins) == 121 and isclose(min(margins), 1.0202, abs_tol=1e-9)
    h3 = HERE.parent / "h3-odgovori"
    states = read(h3 / "stanja.csv")
    traces = {(r["panel"], r["seq"]): r for r in read(h3 / "tragovi.csv")}
    # Jedan par čine dvije izvedbe u istom stanju, sa svim ponavljanjima.
    used = set()
    for row in states:
        panel = row["stanje"][0]
        n = 5 if panel == "S" else 3
        answers = set()
        for variant in ("D", "P"):
            ids = row["seq_" + variant].split()
            assert len(ids) == n == int(row["ponavljanja"])
            for seq in ids:
                assert (panel, seq) not in used
                used.add((panel, seq))
                item = traces[panel, seq]
                assert item["potpun"] == "da" and item["stanje"] == row["stanje"]
                assert item["upit"] == row["sql_" + variant]
                answers.add(item["result_sha256"])
        assert len(answers) == 1 and len(answers.pop()) == 64
        for metric in ("Kf", "t_ost"):
            assert float(row[metric + "_P_max"]) < float(row[metric + "_D_min"])
    assert len(used) == 264 and len({traces[k]["run_id"] for k in used}) == 264
    # Razdvojeni rasponi trajanja stroži su uslov od poretka medijana.
    faster = sum(float(r["client_ms_P_max"]) < float(r["client_ms_D_min"]) for r in states)
    slower = sum(float(r["client_ms_P_min"]) > float(r["client_ms_D_max"]) for r in states)
    medians = sum(float(r["client_ms_P"]) < float(r["client_ms_D"]) for r in states)
    assert (len(states), faster, slower, medians) == (40, 33, 1, 36)
    for r in read(RESULTS / "fragmenti.csv"):
        assert int(r["ukupno_B"]) == sum(int(r[k]) for k in ("lokalno_B", "drugi_radni_B", "koordinator_B"))
    net = read(RESULTS / "veze.csv")
    assert len(net) == 36
    assert sum(int(r["potpun_trag"]) for r in net) == 34
    for r in net:
        q = r["izvrsenje"][-3:]
        assert int(r["grane_B"]) - int(r["prijem_B"]) == {"q22": 229804, "q17": -733056}.get(q, 0)
        same(100 * (int(r["prijem_B"]) / int(r["gornja_procjena_B"]) - 1),
             r["razlika_posto"], r["izvrsenje"])
    local = read(HERE / "fdw-lokalno.csv")
    assert [(row["upit"], int(row["ponavljanje"]), int(row["veza"])) for row in local] == [
        (query, trial, link) for query, n in (("Q22", 3), ("Q17", 2))
        for trial in range(1, n + 1) for link in range(1, 4)
    ]
    for row in local:
        parts = [int(row[f"grana_{i}_B"]) for i in range(1, 4)]
        assert min(parts) > 0 and sum(parts) == int(row["prijem_B"])
    joint = [r for r in read(RESULTS / "trosak.csv") if r["serija"] == "zajedno"]
    assert [(r["uslov"], r["upit"], int(r["parovi"])) for r in joint] == [("A", "3", 28), ("B", "4", 32)]


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Pokrenite bez opcije -O da bi se provjere izvršile.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("novi_obracun", type=Path, nargs="?", help="Direktorij koji je napravio ponovi.py")
    verify_files(parser.parse_args().novi_obracun)
    check_plans()
    check_paths()
    check_leading_query()
    check_episodes()
    check_coverage()
    check_tables()
    check_controls()
    check_inflow()
    check_materialization()
    check_measurements()
    check_transfer()
    check_width()
    print("OK. Planovi koordinatora, satovi, H1, H2, RQ4, prenos, pragovi, mreža, fragmenti i trošak.")
