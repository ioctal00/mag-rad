"""Ponoviti poređenje kratkih upita prema EU i razmaka između dohvata za Q01."""
import argparse
import gzip
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from statistics import median
from zipfile import ZipFile

from provjeri_budzet import graph_times, rows

HERE = Path(__file__).resolve().parent


def branches(raw):
    doc = json.loads(raw)
    assert doc["validation"]["valid"] and doc["validation"]["complete"]
    per_branch, local = graph_times(doc["operator_execution_graph"])
    result = {b.dispatch["region"]: b for b in per_branch}
    assert len(per_branch) == 2 and set(result) == {"eu", "us"}
    return result, local


def small_batches(archive):
    source = HERE.parents[1] / "dokazi/12-makro-profil-i-prenos/h1-kampanja-500/izvrsenja.csv"
    samples = defaultdict(list)
    observed = {(r["id"], r["region"]): r for r in rows(source.with_name("fdw-kasnjenje-reziduali.csv"))}
    for row in rows(source):
        if row["profil"] not in {"fdw-osnova", "fdw-kasnjenje", "fdw-obnova"}:
            continue
        if row["vrsta"] != "mjerenje" or not row["id"].startswith("fdw_13_z_us_eu_"):
            continue
        path = Path(row["arhiva"]).parent / "trace.json"
        raw = archive.read("02-makro-profil-h1/kampanja-500/" + str(path))
        data, local = branches(raw)
        eu, count, steps, _, wait = data["eu"]
        us, n_us, _, _, wait_us = data["us"]
        assert n_us == 1 and us["fdw_fetched_rows"] == 32
        assert count == len(steps) == eu["fdw_fetched_rows"] == 32
        assert "$1" in eu["remote_sql"]
        reference = observed[row["id"], "eu"]
        assert hashlib.sha256(raw).hexdigest() == reference["trace_sha256"]
        # Na obje grane koristimo ista mjerenja ExecutorRun iz Definicije 5.
        samples[row["profil"]].append((wait, wait_us, local))
    assert len(samples) == 3 and all(len(v) == 3 for v in samples.values())
    stats = {}
    for name in ("fdw-osnova", "fdw-kasnjenje", "fdw-obnova"):
        stats[name] = [median(x) for x in zip(*samples[name])]
        print(name, "EU, US i vrijeme izvan Foreign Scan (ms):", *[round(x, 2) for x in stats[name]])
    initial, delayed = stats["fdw-osnova"], stats["fdw-kasnjenje"]
    assert (round(initial[0]), round(delayed[0])) == (31, 566)
    assert (round(initial[2]), round(delayed[2])) == (17, 276)
    assert round(initial[1]) == round(delayed[1]) == 3


def consecutive_fetches(archive):
    # Za svaku granu svi intervali potiču iz jednog izvršenja na istom koordinatoru.
    delays = defaultdict(list)
    totals = defaultdict(list)
    for row in rows(HERE.parent / "h3-odgovori/tragovi.csv"):
        if row["panel"] != "W" or row["upit"] != "log_q01_detail":
            continue
        path = f"03-odziv-i-prenos-h3/wan-prenos-logistika-tpch/captures/{int(row['seq']):02d}/trace-document.json.gz"
        raw = gzip.decompress(archive.read(path))
        assert hashlib.sha256(raw).hexdigest() == row["trace_json_sha256"]
        data, _ = branches(raw)
        one = []
        for _, count, intervals, _, _ in data.values():
            assert count == 1 and len(intervals) == 63
            one.extend((b[0] - a[1]) / 1e6 for a, b in zip(intervals, intervals[1:]))
        delays[row["stanje"]].extend(one)
        totals[row["stanje"]].append(sum(one))
    for name in ("W0", "W60"):
        values = delays[name]
        assert len(values) == 372 and min(values) >= 0 and len(totals[name]) == 3
        print(name, "razmaci u ms (min, medijan, max):", min(values), median(values), max(values))
    change = (median(totals["W60"]) - median(totals["W0"])) / 1000
    print("Porast medijana zbira razmaka u sekundama:", change)
    assert round(median(delays["W0"])) == 1
    assert (round(min(delays["W60"])), round(max(delays["W60"]))) == (85, 90)
    assert round(change, 2) == 10.41


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Pokrenite bez opcije -O.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arhiva", type=Path, help="ZIP sa cjelinama 02 i 03")
    with ZipFile(parser.parse_args().arhiva) as archive:
        small_batches(archive)
        consecutive_fetches(archive)
