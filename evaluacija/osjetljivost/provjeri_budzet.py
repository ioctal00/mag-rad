"""Provjera vremenskog budžeta za snimljene planove iz poglavlja 6–8.

U arhivi postoje intervali ExecutorRun na koordinatorima, ali na GAC-u samo
trajanja operatora. Zato se lokalno provjeravaju zavisnosti u ovim planovima.
Ovo nije opšti postupak za prepoznavanje svih vrsta ugniježđenih SQL poziva.
"""
import argparse
import csv
import gzip
import hashlib
import json
import re
from collections import Counter, defaultdict
from math import isclose
from pathlib import Path
from typing import NamedTuple
from zipfile import ZipFile

from provjeri_satove import INDEX, ROOT, branch_statements, read_capture, summary, walk

HERE = Path(__file__).resolve().parent
H3 = HERE.parent / "h3-odgovori"
O1 = "02-makro-profil-h1/kampanja-500/"
PANELS = {
    "S": ("03-odziv-i-prenos-h3/makro-panel-s0-s5/main", "h3-makro-panel-s0-s5"),
    "L": ("07-nova-mjerenja/h3-logistika", "h3-logistika-faktorski"),
    "W": ("03-odziv-i-prenos-h3/wan-prenos-logistika-tpch", "h3-wan-prenos"),
}


def rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        yield from csv.DictReader(stream)


def check(condition, message):
    if not condition:
        raise ValueError(message)


class ParameterSubplan(ValueError):
    """Parametar udaljene naredbe može pokrenuti drugi plan pri otvaranju kursora."""


class BranchTime(NamedTuple):
    dispatch: dict
    statements: int
    spans: list
    scan_ms: float
    wait_ms: float


def graph_plan(graph):
    return {tuple(n["attributes"]["plan_path"]): n["attributes"]["properties"]
            for n in graph["nodes"] if n["kind"] == "gac_operator"}


def duration(node):
    return node["Actual Total Time"] * node["Actual Loops"]


def local_times(plan):
    """Vrati trajanja grana i vrijeme izvan njih samo za provjerene oblike plana."""
    scans = {p: n for p, n in plan.items() if n["Node Type"] == "Foreign Scan"}
    check(scans and () in plan, "Nedostaje plan ili FDW grana")
    for path, node in plan.items():
        check(node["Async Capable"] is False and node["Parallel Aware"] is False
              and node["Node Type"] not in {"Gather", "Gather Merge"}
              and not node.get("Workers Launched"), "Asinhroni ili paralelni plan")
        check(not path or path[:-1] in plan, "Nepovezan plan")
        check(not path or path[:-1] not in scans, "Podplan ispod Foreign Scan")
    for node in scans.values():
        check(node["Actual Loops"] > 0 and node["Remote SQL"], "Neizvršena grana")
        check(not node.get("Filter") and not re.search(r"SubPlan|InitPlan", str(node["Output"])),
              "Lokalni izraz na operatoru Foreign Scan traži zasebnu provjeru")

    # Parametar može pokrenuti InitPlan u drugom dijelu stabla (TPC-H Q22).
    # U jedinom parametrizovanom obrascu O1 prvi operator vrati red, a zatim
    # Aggregate poziva SubPlan s ključem iz tog reda (fdw_13_z, oba smjera).
    params = {p for p, n in scans.items() if re.search(r"\$\d+", n["Remote SQL"])}
    if params:
        if any(n.get("Parent Relationship") == "InitPlan" for n in plan.values()):
            raise ParameterSubplan("Parametar uz InitPlan")
        check(set(plan) == {(), (0,), (1,)} and set(scans) == {(0,), (1,)}
              and params == {(1,)} and plan[()]["Node Type"] == "Aggregate"
              and scans[(0,)]["Parent Relationship"] == "Outer"
              and scans[(1,)]["Parent Relationship"] == "SubPlan"
              and scans[(1,)]["Subplan Name"] == "SubPlan 1"
              and "SubPlan 1" in str(plan[()]["Output"]), "Nepoznata zavisnost grana")
    times = {p: duration(n) for p, n in scans.items()}
    outside = duration(plan[()]) - sum(times.values())
    check(outside >= 0, "Zbir vremena grana premašuje trajanje korijena")
    return times, outside


def intervals(parts, fetches):
    """Monotoni sat jednog koordinatora. Pauze između dohvata ne ulaze u zbir."""
    check(parts and all(p["complete"] and not p["dropped_segment_count"]
                        and p["clock"] == "clock_monotonic" for p in parts),
          "Nepotpuni regionalni segmenti")
    check(len({(p["clock_boot_id"], p["clock_namespace"]) for p in parts}) == 1,
          "Različiti satovi unutar iste grane")
    runs = [s for p in parts for s in p["segments"] if s["kind"] == "run"]
    check(len(runs) == fetches > 0 and all(s["status"] == "completed" for s in runs),
          "Dohvati i završeni segmenti ne odgovaraju jedni drugima")
    spans = sorted((s["start_monotonic_ns"], s["end_monotonic_ns"]) for s in runs)
    check(all(a <= b for a, b in spans) and all(a[1] <= b[0] for a, b in zip(spans, spans[1:])),
          "Neispravni intervali na grani")
    return spans


def active_ms(spans):
    return sum(end - start for start, end in spans) / 1e6


def graph_times(graph):
    """Pridruži segmente operatorima preko veza u rekonstruisanom tragu."""
    times, outside = local_times(graph_plan(graph))
    by_id = {node["id"]: node["attributes"] for node in graph["nodes"]}
    children = defaultdict(list)
    for edge in graph["edges"]:
        if edge["relation"] == "dispatches_to":
            children[edge["source"]].append(by_id[edge["target"]]["executor_timing"])
    branches = []
    for node in graph["nodes"]:
        if node["kind"] != "fdw_dispatch":
            continue
        a = node["attributes"]
        parts = children[node["id"]]
        spans = intervals(parts, a["fdw_fetch_batch_count"])
        scan = times.pop(tuple(a["gac_plan_path"]))
        wait = scan - active_ms(spans)
        check(wait >= 0, "Negativno FDW čekanje")
        branches.append(BranchTime(a, len(parts), spans, scan, wait))
    check(not times, "Nedostaje veza prema operatoru Foreign Scan")
    return branches, outside


def check_o1(archive):
    clocks = {r["id"]: r for r in rows(HERE / "satovi.csv")}
    counts = Counter()
    for row in rows(INDEX):
        if row["vrsta"] != "mjerenje":
            continue
        name = row["id"]
        data = read_capture(archive.read(O1 + row["arhiva"]), row)
        plan = dict(walk(data["gac_plan"]["Plan"]))
        times, outside = local_times(plan)
        counts["operatori"] += len(times)
        counts["izvršenja"] += 1
        counts["s parametrima"] += any("$1" in plan[p]["Remote SQL"] for p in times)
        by_branch = defaultdict(list)
        for branch, invocation in branch_statements(data):
            by_branch[branch].append(invocation["executor_timing"])
        counts["regionalne naredbe"] += len(data["regional_plans"])
        observed = data["gac_network_observation"]["fdw_branches"]
        branches = {b["branch_id"]: b for b in observed}
        check(len(times) == len(branches) == len(observed), name)
        regional = 0
        for path, ms in times.items():
            node = plan[path]
            b = branches.pop(node["Citracer Branch ID"])
            check(b["async_capable"] is False and b["async_handoff_count"] == 0, name)
            spans = intervals(by_branch.pop(b["branch_id"]), b["fetch_batch_count"])
            active = active_ms(spans)
            check(ms >= active, name)
            regional += active
        check(not by_branch, name)
        clock = summary(data)
        ref = clocks.pop(name)
        check(all(str(v) == ref[k] for k, v in clock.items()), name)
        counts["segmenti"] += clock["segmenti"]
        counts["prelazi"] += clock["isti_sat"] + clock["razliciti_satovi"]
        if name == "m12_povrati_p1_160_16_64":
            # Redoslijed i preciznost oznaka na Slici 32b.
            values = outside, sum(times.values()) - regional, regional, duration(plan[()])
            check(tuple(round(x, 1) for x in values) == (1.7, 25.7, 125.3, 152.7), name)
    check(not clocks and counts == {"operatori": 693, "izvršenja": 500, "s parametrima": 16,
                                    "regionalne naredbe": 1265, "segmenti": 14853, "prelazi": 197}, counts)
    print("O1", dict(counts))


def check_h3(archive):
    profiles = {(panel, r["seq"]): r for panel, (_, folder) in PANELS.items()
                for r in rows(INDEX.parent.parent / folder / "runs-profile.csv") if r["phase"] == "measured"}
    pairs = {(r["stanje"][0], seq) for r in rows(H3 / "stanja.csv")
             for side in ("seq_D", "seq_P") for seq in r[side].split()}
    check(len(profiles) == 378 and len(pairs) == 264 and pairs <= profiles.keys(), "Obuhvat H3")
    for row in rows(H3 / "tragovi.csv"):
        panel, seq = row["panel"], row["seq"]
        folder = PANELS[panel][0]
        path = f"{folder}/captures/{seq.zfill(2 if panel == 'W' else 3)}/trace-document.json.gz"
        raw = gzip.decompress(archive.read(path))
        check(hashlib.sha256(raw).hexdigest() == row["trace_json_sha256"], path)
        doc = json.loads(raw)
        check(doc["document_id"] == row["dokument"], path)
        branches, outside = graph_times(doc["operator_execution_graph"])
        ref = profiles.pop((panel, seq))
        regional = sum(active_ms(b.spans) for b in branches)
        wait = sum(b.wait_ms for b in branches)
        check(ref["time_valid"] == "true" and float(ref["max_overlap_ms"]) == 0, path)
        for field, value in (("t_lok", outside), ("t_reg", regional), ("t_ost", wait)):
            check(isclose(float(ref[field]), value, abs_tol=1e-5), f"{path} {field}")
    check(not profiles, "Nedostaju tragovi za H3")
    print("H3. Sva tri vremena odgovaraju profilima u 378 izvršenja, uključujući 264 iz Tabele 12.")


def check_q22(archive):
    controls = (("09-tpch-prenos/runs.csv", "tpch-sf1-prenos"),
                ("10-tpch-mreza/izvrsenja.csv", "tpch-sf1-mreza-dugi"))
    for source, folder in controls:
        cases = [r for r in rows(ROOT / "dokazi" / source) if r["q"] == "22" and r["accepted"] == "True"]
        check(len(cases) == 2, source)
        for r in cases:
            path = f"05-tpch-sf1/{folder}/runs/{r['step']}/{r['label']}/trace.json"
            raw = archive.read(path)
            check(hashlib.sha256(raw).hexdigest() == r["trace_sha256"], path)
            plan = graph_plan(json.loads(raw)["operator_execution_graph"])
            total = sum(duration(n) for n in plan.values() if n["Node Type"] == "Foreign Scan")
            check(duration(plan[()]) > total, path)
            try:
                local_times(plan)
            except ParameterSubplan:
                continue
            else:
                raise ValueError(f"Q22 je pogrešno prihvaćen za sabiranje u {path}")
    print("Q22. U sva četiri snimka otkrivena je zavisnost iako je zbir manji od vremena korijena.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path, help="Objedinjena arhiva tragova od 23. decembra")
    with ZipFile(parser.parse_args().zip) as archive:
        check_q22(archive)
        check_o1(archive)
        check_h3(archive)
