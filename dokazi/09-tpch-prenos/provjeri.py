"""Reproduce the family-level predictions and paired effect from retained operands."""

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path
import statistics
import numpy as np

HERE = Path(__file__).resolve().parent
TARGETS = (
    "regional_agg_present",
    "repartition_present",
    "worker_spill_present",
    "regional_spill_present",
)
PRIOR = {1, 3, 5, 6, 10, 12, 14}


def read_csv(name):
    with (HERE / name).open() as f:
        return list(csv.DictReader(f))


def digest(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read_json(name):
    return json.loads((HERE / name).read_text())


def verify_population():
    population = read_json("population.json")
    reference = population["eu-analytics-1"]
    placements = read_json("placements.json")
    assert len(reference) == 8 and len(placements) == 3
    for table, (n, lo, hi, row_hash_sum) in reference.items():
        parts = sorted(
            (population[node][table] for node in placements), key=lambda p: p[1]
        )
        assert sum(p[0] for p in parts) == n and sum(int(p[3]) for p in parts) == int(
            row_hash_sum
        )
        assert parts[0][1] == lo and parts[-1][2] == hi
        assert all(a[2] < b[1] for a, b in zip(parts, parts[1:]))
        assert all(
            p[table]["shards"] == p[table]["placements"] == 16
            and p[table]["worker_groups"] == 2
            for p in placements.values()
        )
    assert (
        sum(row[0] for row in reference.values())
        == read_json("provenance.json")["population_rows"]
    )


def ratio(a, b):
    return a / b if b != 0 else 0.0


def profile(p):
    w, rg, tw, twmax, tc, spread, den, c, k, s, rf, d = (
        float(p[k])
        for k in (
            "W",
            "R_g",
            "T_w_bytes",
            "T_w_max_worker_bytes",
            "T_c_bytes",
            "W_spread_abs",
            "W_isf_denom_abs",
            "C",
            "K_fetch",
            "S_fetch",
            "R_f",
            "D_rep_bytes",
        )
    )
    assert w > 0 and rg > 0 and c > 0 and k * s > 0
    raw = [
        w / rg,
        tw / w,
        twmax / w,
        tc / w,
        ratio(spread, den),
        c / (k * s),
        rf / c,
        d / w,
    ]
    named = [
        float(p[k])
        for k in (
            "DRF",
            "Tw_over_W",
            "Tw_max_over_W",
            "Tc_over_W",
            "ISF_W",
            "fdw_visit_cap",
            "fdw_local_rej",
            "D_rep_over_W",
        )
    ]
    np.testing.assert_allclose(raw, named, atol=1e-13, rtol=1e-13)
    return raw


def score(models, samples):
    scores = {}
    for m in models:
        center = np.array(m["center"])
        scale = np.array(m["scale"])
        centroids = np.array(m["centers"])
        for q, pairs in samples.items():
            sq = []
            for raw, signature in pairs:
                x = np.array(raw)
                idx = [0, 1, 2, 3, 5, 7]
                x[idx] = np.log1p(x[idx])
                z = np.divide(x - center, scale, out=np.zeros_like(x), where=scale > 0)
                d2 = ((z - centroids) ** 2).sum(axis=1)
                w = (d2 < 1e-24).astype(float) if min(d2) < 1e-24 else 1 / d2
                pred = (w / w.sum()) @ np.array(m["Q"])
                sq.append((pred - np.array(signature)) ** 2)
            v = np.mean(sq, axis=0)
            scores[q, m["uzorak"], m["seed"]] = [float(v.mean()), *v]
    return scores


def verify(raw_dir=None):
    for line in (HERE / "SHA256SUMS").read_text().splitlines():
        h, rel = line.split("  ", 1)
        assert digest(HERE / rel) == h, rel
    verify_population()
    runs = read_csv("runs.csv")
    main = {r["run_id"]: r for r in runs if r["phase"] == "main" and r["run_id"]}
    schedule = json.loads((HERE / "schedule.json").read_text())
    oracles = {(r["phase"], r["question"]): r for r in read_json("oracle.json")}
    audits = {r["run_id"]: r for r in read_csv("archive-audit.csv")}
    assert len(oracles) == 25 and set(audits) == {
        r["run_id"] for r in runs if r["run_id"]
    }
    checkpoints = read_json("postflight.json")["checkpoints"]
    assert checkpoints["restored"]["unique_controller_runs"] == len(audits)
    assert (
        checkpoints["config-start"]["manifest_sha256"]
        == checkpoints["config-end"]["manifest_sha256"]
    )
    assert (
        len(main) == sum(bool(r["run_id"]) for r in runs if r["phase"] == "main")
        and sum(r["phase"] == "main" for r in runs) == 44
        and len(runs) == 47
        and [r["step"] for r in runs] == [r["id"] for r in schedule]
    )
    for r, step in zip(runs, schedule):
        oracle = oracles[r["phase"], int(r["q"])]
        assert step["oracle_sha256"] == oracle["sql_sha256"]
        if r["run_id"]:
            audit = audits[r["run_id"]]
            assert (
                audit["archive_sha256"] == r["archive_sha256"]
                and audit["sql_sha256"] == step["sha256"]
            )
        if r["accepted"] == "True":
            assert (
                r["result_sha256"] == r["reference_sha256"] == oracle["result_sha256"]
                and int(r["returned_rows"]) == oracle["result_row_count"]
                and r["valid"] == r["complete"] == "True"
                and r["capture_quality"] == "complete"
            )
        if raw_dir and r["run_id"]:
            p = raw_dir / r["step"] / r["label"]
            assert digest(p / "capture.tar.gz") == r["archive_sha256"]
            if r["trace_sha256"]:
                assert digest(p / "trace.json") == r["trace_sha256"]
    groups = defaultdict(list)
    for p in read_csv("paths.csv"):
        groups[int(p["question"]), p["identity"]].append(p)
    samples = defaultdict(list)
    accepted = set()
    for (q, identity), ps in groups.items():
        if not identity or len(ps) != 2 or {p["rep"] for p in ps} != {"1", "2"}:
            continue
        if any(
            main[p["run_id"]]["accepted"] != "True"
            or p["attribution"] != "proven"
            or p["closure"] != "True"
            or (int(p["branches_in_region"]) > 1 and p["repartition_present"] == "True")
            or p["profile"] != "observed"
            for p in ps
        ):
            continue
        sig = {tuple(int(p[k] == "True") for k in TARGETS) for p in ps}
        if len(sig) != 1:
            continue
        raw = np.median([profile(p) for p in ps], axis=0)
        samples[q].append((raw, next(iter(sig))))
        accepted.add((q, identity))
    assert accepted == {
        (int(r["question"]), r["identity"])
        for r in read_csv("pairs.csv")
        if r["accepted"] == "True"
    }
    signatures = Counter(
        "".join(map(str, label)) for pairs in samples.values() for _, label in pairs
    )
    for r in read_csv("physical-coverage.csv"):
        assert signatures[r["signature"]] == int(r["tpch_pairs"])
    models = json.loads((HERE / "modeli.json").read_text())
    scores = score(models, samples)
    rows = read_csv("mse.csv")
    assert len(scores) == len(rows)
    metrics = ("MSE", *TARGETS)
    for r in rows:
        k = (int(r["question"]), r["model"], int(r["seed"]))
        np.testing.assert_allclose(
            scores[k], [float(r[m]) for m in metrics], atol=2e-12, rtol=0
        )
    for r in read_csv("effects.csv"):
        qs = sorted(
            q
            for q in samples
            if r["subset"] == "all" or (q in PRIOR) == (r["subset"] == "prior_motif")
        )
        index = metrics.index(r["metric"])
        a, b = (
            np.array(
                [
                    statistics.mean(
                        v[index]
                        for (question, model, seed), v in scores.items()
                        if question == q and model == arm
                    )
                    for q in qs
                ]
            )
            for arm in ("prirodni", "balansirani")
        )
        d = b - a
        idx = np.random.default_rng(2026).integers(0, len(d), size=(2000, len(d)))
        low, high = np.percentile(d[idx].mean(axis=1), [2.5, 97.5])
        np.testing.assert_allclose(
            [a.mean(), b.mean(), d.mean(), low, high],
            [
                float(r[k])
                for k in ("natural", "balanced", "difference", "lower", "upper")
            ],
            atol=2e-12,
            rtol=0,
        )
    summary = json.loads((HERE / "summary.json").read_text())
    assert summary["pairs"] == sum(map(len, samples.values())) and summary[
        "questions"
    ] == len(samples)
    print(
        f"Provjereno {len(runs)} planiranih stavki i {sum(bool(r['run_id']) for r in runs)} poslanih zahtjeva, {summary['pairs']} parova, {len(samples)} SQL pitanja i {len(scores)} ocjena po modelu, izvlačenju i pitanju."
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--archives", type=Path)
    verify(ap.parse_args().archives)
