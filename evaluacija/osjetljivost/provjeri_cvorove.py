"""Provjera mjesta upisa i raspodjele redova iz ZIP-a s cjelinom 08."""
import argparse
import csv
import gzip
import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "citracer/src"))
from citracer.analysis.accounting import build_execution_account
from citracer.comparison.account_diff import build_account_diff

INVENTORY = ROOT / "dokazi/06-reprezentacije-v1/inventar"
LIVE = ROOT / "dokazi/01-tehnicka-validacija/diff-localization-v1/live-baseline-v1"
LOW = {"S0": set(), "S1": {1}, "S2": {2}, "S12": {1, 2}}
HOT = {"hot-shards-concentrated", "hot-shards-dispersed"}


def document(archive, row):
    raw = archive.read("08-inventar/" + row["source_relpath"])
    if row["source_relpath"].endswith(".gz"):
        raw = gzip.decompress(raw)
    assert hashlib.sha256(raw).hexdigest() == row["trace_sha256"]
    doc = json.loads(raw)
    assert doc["validation"]["complete"] and doc["validation"]["valid"]
    assert doc["execution_state"]["result_evidence"]["verification_strength"] == "strong"
    return doc


def read_workers(doc):
    """Samo korijeni planova zadataka, bez računanja njihovih potomaka."""
    graph = doc["operator_execution_graph"]
    nodes = {n["id"]: n["attributes"] for n in graph["nodes"]}
    roots = {n["id"] for n in graph["nodes"] if n["kind"] == "worker_operator"
             and not n["attributes"]["plan_path"]}
    edges = [e for e in graph["edges"] if e["relation"] == "actual_worker_plan"]
    assert len(edges) == len(roots) == len({e["source"] for e in edges}) == 32
    assert roots == {e["target"] for e in edges}
    return {e["target"]: nodes[e["source"]]["worker_host"] for e in edges}, nodes


def read_blocks(doc, setting):
    workers, nodes = read_workers(doc)
    backend = doc["execution_state"]["context"]["target_backend_settings"]
    assert backend["coverage"]["status"] == "complete"
    settings = backend["workers"]
    by_host = defaultdict(set)
    for worker in settings:
        values = worker["effective_settings"]
        assert int(values["block_size"]["value"]) == 8192
        by_host[worker["worker_host"]].add(int(values["work_mem"]["value"]))
    assert by_host == {f"eu-worker-{i}": {64 if i in LOW[setting] else 32768} for i in (1, 2)}
    assert Counter(workers.values()) == {host: 16 for host in by_host}
    blocks = Counter()
    for root, host in workers.items():
        blocks[host] += nodes[root]["properties"]["Temp Written Blocks"]
    assert set(blocks) == set(by_host)
    assert {h for h, n in blocks.items() if n} == {f"eu-worker-{i}" for i in LOW[setting]}
    return blocks


def check_diffs(accounts, blocks):
    """Isti parovi kao u sačuvanom ogledu. Ponavljanja se ne ukrštaju."""
    pairs = json.loads((LIVE / "pair-results.json").read_text(encoding="utf8"))
    totals = Counter()
    assert len(pairs) == len({r["pair_id"] for r in pairs}) == 48
    for pair in pairs:
        a, b = pair["before_capture_id"], pair["after_capture_id"]
        diff = build_account_diff(accounts[a], accounts[b])
        observed = diff["ledgers"]["distribution"]["measurements"]
        counts = Counter()
        for host, start in blocks[a].items():
            path = f"scope_rollups.workers.entities.worker:eu:{host}.dimensions.temp_bytes"
            row, = [r for r in observed if r["path"] == path]
            end = blocks[b][host]
            assert row["unit"] == "bytes" and row["comparison_status"] == "comparable"
            assert row["before_coverage_status"] == row["after_coverage_status"] == "complete"
            assert (row["before"], row["after"]) == (8192 * start, 8192 * end)
            if start != end:
                assert row["status"] == "changed" and row["absolute_delta"] == 8192 * (end - start)
            else:
                assert row["status"] == "unchanged"
            counts["exact_changes" if start != end else "known_unchanged"] += 1
        old = pair["accuracy"]["worker_total"]
        assert all(counts[key] == old[key] for key in ("exact_changes", "known_unchanged"))
        totals.update(counts)
    assert totals == {"exact_changes": 60, "known_unchanged": 36}
    print("Poređenja po radnom čvoru iz 48 parova:", dict(totals))


def row_counts(doc):
    """U upitu o 40 organizacija svaki zadatak agregira jedan bazni sken."""
    workers, nodes = read_workers(doc)
    graph = doc["operator_execution_graph"]
    children = defaultdict(list)
    for edge in graph["edges"]:
        if edge["relation"] == "plan_child":
            children[edge["source"]].append(edge["target"])
    counts = Counter()
    for root, host in workers.items():
        assert nodes[root]["properties"]["Node Type"] == "Aggregate"
        child, = children[root]
        if nodes[child]["properties"]["Node Type"] == "Sort":
            child, = children[child]
        props = nodes[child]["properties"]
        assert props["Node Type"] in {"Index Scan", "Seq Scan", "Bitmap Heap Scan"}
        assert props["Actual Loops"] == 1 and int(props["Actual Rows"]) == props["Actual Rows"]
        counts[host] += int(props["Actual Rows"])
    return counts


def check_gac(doc, row):
    """Prisustvo spilla utvrdi na operatoru, a količinu očitaj samo na korijenu."""
    graph = doc["operator_execution_graph"]
    operators = [n["attributes"] for n in graph["nodes"] if n["kind"] == "gac_operator"]
    root, = [n["properties"] for n in operators if not n["plan_path"]]
    settings = doc["execution_state"]["context"]["target_backend_settings"]
    assert len(settings["regional"]) == 2
    for target in [settings["gac"], *settings["regional"]]:
        assert int(target["effective_settings"]["block_size"]["value"]) == 8192
    assert int(settings["gac"]["effective_settings"]["work_mem"]["value"]) == int(row["gac_work_mem_kb"])
    writes = root["Temp Written Blocks"] * 8192
    assert writes == int(row["gac_temp_bytes"])
    # Izvedbe s agregacijom na GAC-u. Nijedan drugi sloj ne ulazi u oznaku.
    agg, = [n["properties"] for n in operators if n["properties"]["Node Type"] == "Aggregate"]
    spill = agg["Disk Usage"] > 0 or agg["HashAgg Batches"] > 1
    for n in operators:
        if n["properties"]["Node Type"] == "Sort":
            spill |= n["properties"]["Sort Space Type"] == "Disk"
    assert row["gac_spill_present"] == ("true" if spill else "false")
    assert spill == (writes > 0) == (row["template_or_variant"] == "gac_low")
    coords = [n["attributes"] for n in graph["nodes"] if n["kind"] == "regional_operator"
              and not n["attributes"]["plan_path"]]
    assert len(coords) == 2
    largest = max([writes] + [n["properties"]["Temp Written Blocks"] * 8192 for n in coords])
    assert all(n["properties"]["Temp Written Blocks"] > 0 for n in coords)
    if row["state_id"] == "active_users-gac_high-4000000":
        assert all(n["properties"]["Temp Written Blocks"] == 6832 for n in coords)
    return largest, writes


def main(archive):
    accounts, blocks, queries, hot = {}, {}, defaultdict(set), defaultdict(set)
    trials = Counter()
    gac = defaultdict(list)
    results = defaultdict(set)
    with (INVENTORY / "execution_inventory.csv").open(encoding="utf8", newline="") as f:
        for row in csv.DictReader(f):
            campaign, family = row["campaign_id"], row["sql_family"]
            arm = row["template_or_variant"]
            if not (campaign == "diff_loc" or (campaign == "topology" and family in HOT)
                    or (campaign == "h1_physical" and arm in {"gac_high", "gac_low"})):
                continue
            doc = document(archive, row)
            state = doc["execution_state"]
            result = state["result_evidence"]
            q = state["query_identity"]
            sql = q["normalized_sql_hash"]
            answer = result["result_sha256"]
            assert sql and len(answer) == 64
            # Inventar za diff_loc nema otisak odgovora. Za sva tri ogleda
            # čita se iz samog traga i provjerava unutar odgovarajuće serije.
            if campaign != "diff_loc":
                assert answer == row["result_sha256"]
            if campaign == "h1_physical":
                volume = int(row["data_scale"])
                results[family, volume].add((sql, answer))
                gac[family, volume, arm].append(check_gac(doc, row))
            elif campaign == "diff_loc":
                key = f'live:measured:b{row["repetition_id"]}:{family}:{arm}'
                assert key not in accounts
                queries[family].add((sql, answer, row["fdw_total_rows"], row["fdw_total_bytes"]))
                blocks[key] = read_blocks(doc, arm)
                accounts[key] = build_execution_account(doc)
            else:
                cell = row["topology_id"]
                trials[cell, family, row["repetition_id"]] += 1
                counts = row_counts(doc)
                net, = [n["attributes"] for n in doc["operator_execution_graph"]["nodes"]
                        if n["kind"] == "fdw_network_observation"]
                assert net["bytes_received"]["availability"] == "observed"
                assert net["bytes_received"]["value"] == int(row["fdw_total_bytes"])
                assert net["fetch_batch_count"] == 1 and int(row["fdw_total_rows"]) == 40
                hot[cell, family].add((sql, answer, int(row["fdw_total_bytes"]),
                                       sum(counts.values()), max(counts.values())))
    assert len(accounts) == 40 and len(queries) == 2 and all(len(s) == 1 for s in queries.values())
    cells = {"r3w2s32": (1457, 130000, 65000), "r3w6s32": (1457, 130000, 22750),
             "r4w2s32": (1417, 98430, 49494)}
    assert trials == {(c, f, r): 1 for c in cells for f in HOT for r in ("1", "2")}
    check_diffs(accounts, blocks)
    for cell, expected in cells.items():
        a, = hot[cell, "hot-shards-concentrated"]
        b, = hot[cell, "hot-shards-dispersed"]
        assert a[:-1] == b[:-1] and a[-1] == a[-2]
        assert b[2:] == expected
        print(cell, "B, bazni redovi i maksimum prije i poslije raspodjele:", *a[2:], b[-1])
    assert hot["r3w2s32", "hot-shards-concentrated"] == hot["r3w6s32", "hot-shards-concentrated"]
    families = {f for f, _, _ in gac}
    assert len(families) == 4 and len(gac) == 24 and all(len(v) == 3 for v in gac.values())
    assert len(results) == 12 and all(len(s) == 1 for s in results.values())
    for family in sorted(families):
        small = gac[family, 250000, "gac_low"]
        large = gac[family, 4000000, "gac_high"]
        assert all(n == top > 0 for top, n in small) and all(n == 0 for _, n in large)
        assert max(top for top, _ in small) < min(top for top, _ in large)
        lower, upper = (median(t for t, _ in runs) for runs in (small, large))
        if family == "active_users":
            assert (lower, upper) == (26288128, 55967744)
        print(family, "medijan najvećeg upisa pri malom i velikom obimu (B):", lower, upper)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Pokrenite bez opcije -O.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arhiva", type=Path)
    with ZipFile(parser.parse_args().arhiva) as archive:
        main(archive)
