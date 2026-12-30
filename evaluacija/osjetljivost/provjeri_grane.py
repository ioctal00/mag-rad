"""H1 uz po jednu FDW granu prema istom regionu u obje izvedbe."""
import argparse
import csv
import gzip
import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from zipfile import ZipFile

from ponovi import HERE, REPS, SCALES, auroc, core, load_data, np, read


JOIN_FAMILY = "events:corpus:user_segment_topk"


def remote_reads(archive, paths, expected):
    """Provjera stvarnih udaljenih naredbi u svim ponavljanjima familije vodećeg upita."""
    with archive.open("08-inventar/INDEKS.csv") as stream:
        rows = csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8"))
        index = {row["trace_json_sha256"]: row["putanja"] for row in rows}
    groups = defaultdict(lambda: defaultdict(list))
    for p in paths:
        if p["campaign_id"] in core.D1_DEV_CAMPAIGNS and p["semantic_sql_family"] == JOIN_FAMILY:
            groups[p["trace_sha256"]][p["region"]].append(p)

    seen = Counter()
    for digest, regions in groups.items():
        filename = index[digest]
        data = archive.read(filename)
        if filename.endswith(".gz"):
            data = gzip.decompress(data)
        assert hashlib.sha256(data).hexdigest() == digest
        nodes = json.loads(data)["operator_execution_graph"]["nodes"]
        dispatch = {n["id"]: n["attributes"] for n in nodes if n["kind"] == "fdw_dispatch"}
        for region, group in regions.items():
            ordered = sorted(group, key=lambda p: (p["fdw_branch_id"], p["path_id"]))
            for ordinal, p in enumerate(ordered):
                attrs = dispatch[p["path_id"]]
                assert attrs["region"] == region and attrs["fdw_branch_id"] == p["fdw_branch_id"]
                path = f"{p['campaign_id']}:{p['state_id']}:{region}:b{ordinal}"
                assert len(group) == int(p["branches_in_same_region"])
                tables = set(re.findall(r"public\.(\w+)", attrs["remote_sql"]))
                if len(group) == 2:
                    assert tables == {("events", "users")[ordinal]}, path
                else:
                    assert len(group) == 1 and tables in (
                        {"events", "users"}, {"mr_joined_events_colocated"},
                        {"mr_joined_events_repartition"},
                    ), path
                seen[path] += 1
    assert seen == expected
    print(f"Udaljeni SQL provjeren u {len(groups)} tragova za {len(seen)} putanje.")


def check(archive_path):
    families, values, _, _, pairs = load_data()
    executions, paths, _ = core.load_inventory()
    states = [r for r in core.aggregate_state_paths(executions, paths)
              if r["campaign_id"] in core.D1_DEV_CAMPAIGNS
              and core.extract_feature_vector(r, REPS["omjeri"]) is not None]
    # Indeksi parova iz load_data moraju odgovarati istim putanjama.
    np.testing.assert_array_equal(families, [r["semantic_sql_family"] for r in states])
    np.testing.assert_array_equal(values["omjeri"], [
        core.extract_feature_vector(r, REPS["omjeri"]) for r in states
    ])
    counts = np.array([r["branches_in_same_region"] for r in states])
    used = set()
    shapes = Counter()
    for family, block in pairs.items():
        if not (block["P2"] and block["P3"]):
            continue
        for a, b in block["P2"] + block["P3"]:
            assert families[a] == families[b] == family
            for key in ("region", "branch_ordinal"):
                assert states[a][key] == states[b][key]
            shapes[tuple(sorted((counts[a], counts[b])))] += 1
            used.update((a, b))
    assert shapes == {(1, 1): 3611, (1, 2): 161, (2, 2): 48}
    assert {families[i] for i in used if counts[i] > 1} == {JOIN_FAMILY}
    for (a, b), n in sorted(shapes.items()):
        print(f"Grane prema istom regionu {a} i {b} | broj parova {n}")

    # Skale se ponovo određuju na preostalih 19 familija. Mijenja se samo skup
    # ocijenjenih parova. Izostavljeni parovi ne zamjenjuju se novim parovima.
    all_paths = np.ones(len(states), dtype=bool)
    reference = {(r["skala"], r["mjera"]): float(r["prosjek"])
                 for r in read(HERE / "rezultati/h1.csv") if r["uzorak"] == "sve"}
    for scale in SCALES:
        rankings = []
        for mask, size in ((all_paths, 661), (counts == 1, 633)):
            scores, sizes = auroc(families, values, pairs, all_paths, mask, scale)
            assert len(scores) == 15 and sum(sizes.values()) == size
            means = {key: np.mean([s[key] for s in scores.values()]) for key in REPS}
            if mask.all():
                for key, value in means.items():
                    assert abs(value - reference[scale, key]) < 2e-9
            order = sorted(means, key=means.get, reverse=True)
            rankings.append(order)
            print(scale, size, " ".join(f"{k}={means[k]:.4%}" for k in order))
        assert rankings[0] == rankings[1]
    if archive_path:
        expected = {states[i]["state_path_id"]: states[i]["n_reps"]
                    for i in used if families[i] == JOIN_FAMILY}
        with ZipFile(archive_path) as archive:
            remote_reads(archive, paths, expected)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Pokrenite bez opcije -O.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", nargs="?", help="Osnovna ZIP arhiva za provjeru udaljenog SQL-a")
    check(parser.parse_args().zip)
