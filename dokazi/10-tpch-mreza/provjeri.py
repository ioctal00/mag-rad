"""Verify manifests, run bindings, calibration and reproduce the exported rate tables."""

import argparse
from collections import defaultdict
import hashlib
import importlib.util
from pathlib import Path
import tempfile

import numpy as np

from obracun import compute, load, read_csv

HERE = Path(__file__).resolve().parent


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify_transfer(prior, runs):
    """Rebuild the optional extension from paired paths and the original sealed models."""
    assert (
        digest(prior / "SHA256SUMS")
        == load(HERE / "obnova.json")["original_evidence_sha256"]
    )
    source = importlib.util.spec_from_file_location(
        "original_verifier", prior / "provjeri.py"
    )
    old = importlib.util.module_from_spec(source)
    source.loader.exec_module(old)
    for line in (prior / "SHA256SUMS").read_text().splitlines():
        expected, name = line.split("  ", 1)
        assert digest(prior / name) == expected, name

    groups = defaultdict(list)
    by_id = {r["run_id"]: r for r in runs}
    for path in read_csv(HERE / "spore-putanje.csv"):
        q = int(path["question"])
        assert q in (3, 17, 21) and int(by_id[path["run_id"]]["q"]) == q
        groups[q, path["identity"]].append(path)
    samples = defaultdict(list)
    accepted = set()
    for (q, identity), paths in groups.items():
        if not identity or len(paths) != 2 or {p["rep"] for p in paths} != {"1", "2"}:
            continue
        if any(
            by_id[p["run_id"]]["accepted"] != "True"
            or p["attribution"] != "proven"
            or p["closure"] != "True"
            or (int(p["branches_in_region"]) > 1 and p["repartition_present"] == "True")
            or p["profile"] != "observed"
            for p in paths
        ):
            continue
        signatures = {tuple(int(p[t] == "True") for t in old.TARGETS) for p in paths}
        if len(signatures) == 1:
            samples[q].append(
                (np.median([old.profile(p) for p in paths], axis=0), signatures.pop())
            )
            accepted.add((q, identity))
    assert accepted == {
        (int(r["question"]), r["identity"])
        for r in read_csv(HERE / "spori-parovi.csv")
        if r["accepted"] == "True"
    }
    scores = old.score(load(prior / "modeli.json"), samples)
    detail = read_csv(HERE / "spori-mse.csv")
    assert len(scores) == len(detail)
    means = defaultdict(list)
    for r in detail:
        q, model, seed = int(r["question"]), r["model"], int(r["seed"])
        actual = scores[q, model, seed]
        np.testing.assert_allclose(
            actual, [float(r[k]) for k in ("MSE", *old.TARGETS)], atol=2e-12, rtol=0
        )
        means[q, model].append(actual[0])
    for r in read_csv(prior / "mse.csv"):
        q = int(r["question"])
        assert q not in samples
        means[q, r["model"]].append(float(r["MSE"]))
    for r in read_csv(HERE / "dopunski-prenos.csv"):
        qs = sorted(
            {
                q
                for q, _ in means
                if r["panel"] == "prosireni"
                or (q in samples) == (r["panel"] == "dodana")
            }
        )
        assert int(r["questions"]) == len(qs) and r["templates"] == ",".join(
            f"Q{q:02}" for q in qs
        )
        a, b = [
            np.array([np.mean(means[q, m]) for q in qs])
            for m in ("prirodni", "balansirani")
        ]
        diff = b - a
        ix = np.random.default_rng(2026).integers(len(qs), size=(2000, len(qs)))
        lo, hi = np.percentile(diff[ix].mean(axis=1), [2.5, 97.5])
        np.testing.assert_allclose(
            [a.mean(), b.mean(), diff.mean(), lo, hi],
            [
                float(r[k])
                for k in ("natural", "balanced", "difference", "lower", "upper")
            ],
            atol=2e-12,
            rtol=0,
        )
    print(
        f"Dopunski prenos potvrđen. Broj dodatnih pitanja je {len(samples)}, a broj novih parova putanja je {len(accepted)}."
    )


def verify(archives=None, prior=None):
    for line in (HERE / "SHA256SUMS").read_text().splitlines():
        value, name = line.split("  ", 1)
        assert digest(HERE / name) == value, name
    runs = read_csv(HERE / "izvrsenja.csv")
    plan = load(HERE / "raspored.json")
    assert len(plan) == len(runs) == 38
    assert [r["step"] for r in runs] == [s["id"] for s in plan]
    ids = set()
    for r, s in zip(runs, plan):
        assert int(r["q"]) == s["q"] and r["sql_sha256"] == s["sha256"]
        assert (
            int(r["timeout"]) == s["timeout"] == (600 if s["q"] in (3, 17, 21) else 120)
        )
        assert s["q"] not in (2, 16, 20)
        if not r["run_id"]:
            continue
        assert r["run_id"] not in ids
        ids.add(r["run_id"])
        if r["start"]:
            assert (
                abs(
                    (float(r["end"]) - float(r["start"])) * 1000
                    - float(r["duration_ms"])
                )
                < 1
            )
            assert float(r["idle_end"]) < float(r["start"])
        if r["sql_equivalent"] == "True":
            assert (
                r["sql_status"] == "complete"
                and r["returned_rows"] == r["reference_rows"]
                and r["reference_sha256"] == r["result_sha256"]
            )
        if r["accepted"] == "True":
            assert r["sql_equivalent"] == "True"
            assert (
                r["capture_quality"] == "complete"
                and r["queue_loss"] == "0"
                and r["node_health"] == "10"
            )
        if archives:
            p = archives / r["step"] / r["label"]
            assert digest(p / "capture.tar.gz") == r["archive_sha256"]
            if r["trace_sha256"]:
                assert digest(p / "trace.json") == r["trace_sha256"]
    restore = load(HERE / "obnova.json")
    ch = restore["checkpoints"]
    assert len(ids) == ch["restored"]["unique_controller_runs"]
    assert ch["restored"]["matching_configuration"] and set(
        ch["restored"]["target_connections"].values()
    ) == {"ready"}
    assert restore["controller"]["original"] == restore["controller"]["restored"]
    assert ch["config-start"]["manifest_sha256"] == ch["config-end"]["manifest_sha256"]
    counters = load(HERE / "brojaci.json")
    ctrl = load(HERE / "pozitivna-kontrola.json")
    assert len(ctrl["checks"]) == 24 and len(counters) == len(restore["rules"]) == 10
    for n, v in counters.items():
        assert v["original"] == restore["rules"][n]["restored_rules_sha256"]
        assert (
            digest(HERE / "uzorci" / (n + ".jsonl.gz"))
            == restore["rules"][n]["samples_sha256"]
        )
    for record in ctrl["checks"]:
        a, b = record["source"], record["destination"]
        for node, peer, dir, key in [
            (a, b, "tx", "tx_bytes"),
            (b, a, "rx", "rx_bytes"),
        ]:
            i = counters[node]["counters"].index(dir + "_" + peer.replace("-", "_"))
            delta = ctrl["after"][node][4][i] - ctrl["before"][node][4][i]
            assert delta == record[key] and delta > 0
    bulk = load(HERE / "kontrolni-prenos.json")
    value = "".join(
        hashlib.md5(str(i).encode(), usedforsecurity=False).hexdigest()
        for i in range(1, 32769)
    ).encode()
    assert len(bulk["results"]) == 3
    for r in bulk["results"]:
        assert hashlib.sha256(value + b"\n").hexdigest() == r["stdout_sha256"]
        assert len(value) == r["sql_field_bytes"] == 1048576
        for node, peer, dir, key in [
            (r["sender"], r["receiver"], "tx", "sender_bytes"),
            (r["receiver"], r["sender"], "rx", "recipient_bytes"),
        ]:
            i = counters[node]["counters"].index(dir + "_" + peer.replace("-", "_"))
            delta = bulk["after"][node][4][i] - bulk["before"][node][4][i]
            assert delta == r[key] and delta >= len(value)
    join = load(HERE / "regionalno-spajanje.json")
    assert join["design"]["registered_unix"] < min(r["start"] for r in join["repeats"])
    assert len(join["repeats"]) == join["design"]["repetitions"] == 2
    for r in join["repeats"]:
        assert r["result"] == join["oracle"] and 0 < r["end"] - r["start"] <= 61
        for links, begin, end in (
            ("idle_directions", "idle_before", "before"),
            ("directions", "before", "after"),
        ):
            assert len(r[links]) == 2
            for pair in r[links]:
                a, b = pair["source"], pair["destination"]
                for node, peer, key in ((a, b, "tx"), (b, a, "rx")):
                    i = counters[node]["counters"].index(
                        key + "_" + peer.replace("-", "_")
                    )
                    assert pair[key] == r[end][node][4][i] - r[begin][node][4][i]
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp)
        compute(HERE, p)
        for f in p.iterdir():
            assert digest(f) == digest(HERE / f.name), f.name
    layer = read_csv(HERE / "slojevi.csv")
    peer = read_csv(HERE / "veze.csv")
    summed = defaultdict(int)
    for v in peer:
        for field in ("tx_bytes_min", "tx_bytes_max", "rx_bytes_min", "rx_bytes_max"):
            summed[v["step"], v["window"], v["direction"], field] += int(v[field])
    for v in layer:
        if v["mode"] == "direction":
            for fld in ("tx_bytes_min", "tx_bytes_max", "rx_bytes_min", "rx_bytes_max"):
                assert int(v[fld]) == summed[v["step"], v["window"], v["group"], fld]
    expected_windows = {
        (r["step"], w) for r in runs if r["start"] for w in ("sql", "idle")
    }
    edges = defaultdict(set)
    for v in peer:
        edges[v["step"], v["window"]].add((v["source"], v["destination"]))
    assert set(edges) == expected_windows and len(peer) == 90 * len(expected_windows)
    assert all(len(v) == 90 for v in edges.values())
    if prior:
        verify_transfer(prior, runs)
    print(
        f"{len(ids)} mjerenih izvršenja, {sum(r['accepted'] == 'True' for r in runs)} potpunih tačnih tragova, {len(peer)} redova po smjeru i prozoru. Potvrđene su kontrolne sume, pozitivne probe, mrežni obračun i obnova."
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archives", type=Path)
    p.add_argument(
        "--prenos",
        type=Path,
        help="Putanja do izvornog paketa 09-tpch-prenos za dodatnu provjeru modela.",
    )
    args = p.parse_args()
    verify(args.archives, args.prenos)
