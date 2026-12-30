#!/usr/bin/env python3
"""Poveži ponavljanja s izvornim granama i provjeri obračun i rezultate bez klastera."""
import argparse
import csv
import hashlib
import json
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
INV = HERE.parents[2] / "benchmarks/reprezentacije-v1/inventar"
RESULTS = HERE.parent / "rezultati"
MECHANISMS = ("regional_agg_present", "repartition_present",
              "worker_spill_present", "regional_spill_present")


def read(file):
    with file.open(encoding="utf8", newline="") as stream:
        return list(csv.DictReader(stream))


def check(condition, item):
    if not condition:
        raise ValueError(f"Provjeriti {item}")


def close(left, right, where):
    check(math.isclose(float(left), float(right), rel_tol=0, abs_tol=2e-9), where)


def index(rows, *keys):
    result = {tuple(r[k] for k in keys): r for r in rows}
    check(len(result) == len(rows), keys)
    return result


def verify_measurements(folder):
    old = index(read(INV / "execution_inventory.csv"), "trace_sha256")
    previous = index(read(HERE.parent / "planovi.csv"), "trace_sha256", "path_id")
    original = index([p for p in read(INV / "path_inventory.csv")
                      if (p["trace_sha256"], p["path_id"]) in previous], "trace_sha256", "path_id")
    runs = read(folder / "izvrsenja.csv")
    queries = json.loads((folder / "upiti.json").read_text(encoding="utf8"))
    profiles = index(read(folder / "ulazi/profili.csv"), "profil", "DATAGEN_REGION")
    for (name, region), profile in profiles.items():
        yaml = HERE.parents[2] / "datasets/profiles/corpus" / (name.removesuffix("-v1") + ".yml")
        check(hashlib.sha256(yaml.read_bytes()).hexdigest() == profile["profil_sha256"], name)
    by_label = index(runs, "oznaka")
    check(len(runs) == len({k[0] for k in previous}) == 102, "broj ponavljanja")
    check(set(by_label) == {(f"t{i:03}",) for i in range(1, 103)}, "oznake snimaka")
    check(len(index(runs, "novi_gz_sha256")) == len(index(runs, "izvor_sha256")), "tragove")
    check(len(queries) == 19 and queries.keys() == {r["sql_sha256"] for r in runs}, "upite")
    semantics = Counter(queries[r["sql_sha256"]]["semantika"] for r in runs)
    check(semantics == {"ordered": 82, "unordered_multiset": 20}, "način poređenja rezultata")
    branches = read(folder / "grane.csv")
    by_region = index(branches, "oznaka", "region")
    check(len(branches) == len(previous) == 184 and original.keys() == previous.keys(), "grane")
    counts = Counter(r["oznaka"] for r in branches)
    for r in runs:
        execution = old[r["izvor_sha256"],]
        query = queries[r["sql_sha256"]]
        check(hashlib.sha256(query["sql"].encode()).hexdigest() == r["sql_sha256"], r["oznaka"])
        check(counts[r["oznaka"]] == int(r["grane"]) == int(execution["path_count"]), r["oznaka"])
        check(r["rezultat_sha256"] == execution["result_sha256"] and
              int(r["redovi"]) == int(execution["gac_output_rows"]), r["oznaka"])
        check(int(execution["wan_delay_ms"]) == 0, r["oznaka"])

    tasks = read(folder / "zadaci.csv")
    index(tasks, "oznaka", "plan")
    index(tasks, "oznaka", "region", "pid", "naredba")
    index(tasks, "oznaka", "region", "particija")
    grouped = defaultdict(list)
    for task in tasks:
        key = task["oznaka"], task["region"]
        branch = by_region[key]
        check(task["global_pid"] == branch["global_pid"] and
              int(task["pid"]) != int(branch["pid"]) and int(task["blokovi"]) >= 0, key)
        grouped[key].append(task)
    check(grouped.keys() == by_region.keys(), "povezivanje lokalnih planova")

    seen = set()
    paths = defaultdict(list)
    for key, b in by_region.items():
        run = by_label[b["oznaka"],]
        link = run["izvor_sha256"], b["izvorna_grana"]
        seen.add(link)
        source = original[link]
        check(b["region"] == source["region"], link)
        if source["campaign_id"] == "corpus":
            profile = profiles[run["profil"], b["region"]]
            check(profile["work_mem_kib"] == b["work_mem_kib"], link)
        else:
            scale = old[link[0],]["data_scale"]
            check(run["profil"] == f"h1-events-{scale}" and b["work_mem_kib"] == "64", link)
        check(all(b[m] == source[m] for m in MECHANISMS), link)
        amounts = {k: int(b[k]) for k in ("vanjski", "priprema", "zavrsni", "spajanja")}
        local, = (t for t in grouped[key] if not t["particija"])
        merges = [t for t in grouped[key] if t["particija"]]
        check(all(0 <= int(t["particija"]) < int(b["particije"]) for t in merges), key)
        check(int(local["blokovi"]) == amounts["zavrsni"], key)
        check(sum(int(t["blokovi"]) for t in merges) == amounts["spajanja"], key)
        check(min(amounts.values()) >= 0 and sum(amounts.values()) == int(b["ukupno"]), key)
        check(amounts["vanjski"] + amounts["priprema"] > 0, key)
        check(b["regional_spill_present"] == "true", key)
        check((int(b["particije"]) > 0) == (b["repartition_present"] == "true")
              == (float(b["D_rep_bytes"]) > 0), key)
        check((b["worker_spill_present"] == "true") == (float(b["T_w_bytes"]) > 0), key)
        check(int(b["S_fetch"]) == 1000 and min(float(b[c]) for c in ("K_fetch", "W", "R_g", "C")) > 0,
              key)
        path = source["campaign_id"], source["state_id"], b["region"]
        paths[path].append(b)
    check(seen == previous.keys() and len(paths) == 86, "obuhvat putanja")
    check(sum(all(b["repartition_present"] == "true" for b in group)
              for group in paths.values()) == 74, "razmjenu")
    combined = index(read(folder / "putanje.csv"), "kampanja", "stanje", "region")
    check(combined.keys() == paths.keys(), "identitet putanja")
    check(len({key[:2] for key in combined}) == 48, "ispitana stanja")
    check(len({p["familija"] for p in combined.values()}) == 6, "SQL familije")
    check(Counter(p["razmjena"] for p in combined.values()) == {"true": 74, "false": 12},
          "obuhvat putanja s razmjenom i bez nje")
    for path, rows in paths.items():
        record = combined[path]
        check(sorted(b["oznaka"] for b in rows) == record["snimci"].split(), path)
        check(len(rows) == (2 if record["razmjena"] == "true" else 3), path)
        original_blocks = []
        partial = []
        for b in rows:
            run = by_label[b["oznaka"],]
            link = run["izvor_sha256"], b["izvorna_grana"]
            check(record["profil"] == run["profil"], path)
            check(record["familija"] == original[link]["semantic_sql_family"], path)
            check(record["razmjena"] == b["repartition_present"], path)
            original_blocks.append(int(previous[link]["blokovi"]))
            task_total = sum(int(t["blokovi"]) for t in grouped[b["oznaka"], b["region"]])
            partial.append(int(b["ukupno"]) - task_total)
        full = statistics.median(int(b["ukupno"]) for b in rows)
        close(statistics.median(original_blocks), record["arhiva"], path)
        close(statistics.median(partial), record["bez_zadataka"], path)
        close(full, record["sa_zadacima"], path)
        close(full - statistics.median(partial), record["razlika"], path)
    print(f"{len(runs)} izvršenja, {len(branches)} grane, {len(paths)} putanja, "
          f"{len(tasks)} lokalnih planova. Sva četiri obilježja su sačuvana.")


def verify_scores(folder):
    reference = {}
    for name in ("H1", "H2"):
        for r in read(RESULTS / (name.lower() + ".csv")):
            if r["uzorak"] == "sve":
                reference[name, r["skala"], r["mjera"]] = r
    detail = read(folder / "familije.csv")
    index(detail, "provjera", "skala", "obracun", "mjera", "familija")
    groups = defaultdict(dict)
    for r in detail:
        key = r["provjera"], r["skala"], r["obracun"], r["mjera"]
        groups[key][r["familija"]] = r
    scores = index(read(folder / "ocjene.csv"), "provjera", "skala", "obracun", "mjera")
    check(len(scores) == 98 and scores.keys() == groups.keys(), "ocjene")
    comparisons = {"ucinak_zadataka": ("sa_zadacima", "bez_zadataka"),
                   "ucinak_samo_Tc": ("samo_Tc_sa", "samo_Tc_bez")}
    for key, s in scores.items():
        name, scale, case, metric = key
        families = groups[key]
        n = sum(int(r["putanje"]) for r in families.values())
        check((n, len(families)) == {"H1": (661, 15), "H2": (201, 11)}[name], key)
        check((n, len(families)) == (int(s["putanje"]), int(s["familije"])), key)
        close(statistics.mean(float(r["vrijednost"]) for r in families.values()), s["prosjek"], key)
        if case == "arhiva":
            for field in ("prosjek", "donja", "gornja"):
                close(reference[name, scale, metric][field], s[field], key)
        for family, r in families.items():
            if case in comparisons:
                a, b = (groups[name, scale, c, metric][family] for c in comparisons[case])
                close(float(a["vrijednost"]) - float(b["vrijednost"]), r["vrijednost"], key)
            if metric in ("omjeri-log", "FCM-KM"):
                a, b = (groups[name, scale, case, m][family] for m in metric.split("-"))
                close(float(a["vrijednost"]) - float(b["vrijednost"]), r["vrijednost"], key)
    print("Provjerene su ocjene i uparene razlike po SQL familijama.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("izlaz", type=Path, nargs="?", help="Novi obračun za poređenje")
    args = parser.parse_args()
    for line in (HERE / "SHA256SUMS").read_text().splitlines():
        sha, file = line.split(maxsplit=1)
        check(hashlib.sha256((HERE / file).read_bytes()).hexdigest() == sha, file)
    verify_measurements(HERE)
    verify_scores(HERE)
    if args.izlaz is not None:
        for name in ("ocjene.csv", "familije.csv"):
            for a, b in zip(read(HERE / name), read(args.izlaz / name), strict=True):
                check(a.keys() == b.keys(), name)
                for col in a:
                    if a[col] != b[col]:
                        check(col in ("vrijednost", "prosjek", "donja", "gornja"), (name, col))
                        close(a[col], b[col], (name, col))
        print("Ponovljeno učenje odgovara sačuvanim ocjenama.")


if __name__ == "__main__":
    main()
