"""Sensitivity analysis adding only newly recovered SQL templates to the original 16."""

from collections import Counter, defaultdict
import csv
import importlib.util
import statistics

import numpy as np
from scope import D, ORIGINAL, shared as c
from analyze import extract, TARGETS, predict


def rows(path):
    with path.open() as f:
        return list(csv.DictReader(f))


def save(path, vals, empty_fields):
    with path.open("w", newline="") as f:
        w = csv.DictWriter(
            f, fieldnames=list(vals[0]) if vals else empty_fields, lineterminator="\n"
        )
        w.writeheader()
        w.writerows(vals)


def score():
    target = c.ROOT / "dokazi/10-tpch-mreza"
    prior = c.ROOT / "dokazi/09-tpch-prenos"
    spec = importlib.util.spec_from_file_location(
        "previous_tpch_verifier", prior / "provjeri.py"
    )
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
    measurements = []
    for step in c.read(D / "schedule.json"):
        if step["q"] not in (3, 17, 21):
            continue
        out = c.read(D / "runs" / step["id"] / "outcome.json")
        if out.get("trace_sha256"):
            measurements.extend(extract(out))
    save(
        target / "spore-putanje.csv",
        measurements,
        ["question", "rep", "run_id", "identity", "exclusion", *TARGETS],
    )
    groups = defaultdict(list)
    for row in measurements:
        groups[row["question"], row["identity"]].append(row)
    samples = defaultdict(list)
    pairs = []
    for (q, identity), ps in sorted(groups.items()):
        reasons = {r for p in ps for r in p["exclusion"].split("|") if r}
        if Counter(p["rep"] for p in ps) != {1: 1, 2: 1}:
            reasons.add("unpaired_or_ambiguous")
        signs = {tuple(int(bool(p[t])) for t in TARGETS) for p in ps}
        if len(signs) != 1:
            reasons.add("labels_changed")
        if not reasons:
            raw = np.median([old.profile(p) for p in ps], axis=0)
            samples[q].append((raw, next(iter(signs))))
        pairs.append(
            dict(
                question=q,
                identity=identity,
                rows=len(ps),
                accepted=not reasons,
                reason="|".join(sorted(reasons)),
                signatures="|".join("".join(map(str, y)) for y in sorted(signs)),
            )
        )
    save(
        target / "spori-parovi.csv",
        pairs,
        ["question", "identity", "rows", "accepted", "reason", "signatures"],
    )
    models = c.read(ORIGINAL / "modeli.json")
    scores = old.score(models, samples)
    # Same sealed scaler and centers, checked through the original inference implementation.
    for q, ps in samples.items():
        xx = np.array([p[0] for p in ps])
        xx[:, [0, 1, 2, 3, 5, 7]] = np.log1p(xx[:, [0, 1, 2, 3, 5, 7]])
        yy = np.array([p[1] for p in ps])
        for m in models:
            v = ((predict(xx, m) - yy) ** 2).mean(axis=0)
            np.testing.assert_allclose(
                [v.mean(), *v], scores[q, m["uzorak"], m["seed"]], atol=2e-12, rtol=0
            )
    full = defaultdict(list)
    detail = []
    for v in rows(prior / "mse.csv"):
        full[int(v["question"]), v["model"]].append(float(v["MSE"]))
    original_questions = {q for q, _ in full}
    assert not original_questions.intersection(samples)
    for (q, model, seed), v in sorted(scores.items()):
        full[q, model].append(v[0])
        detail.append(
            dict(
                question=q,
                model=model,
                seed=seed,
                paths=len(samples[q]),
                MSE=v[0],
                **dict(zip(TARGETS, v[1:])),
            )
        )
    save(
        target / "spori-mse.csv",
        detail,
        ["question", "model", "seed", "paths", "MSE", *TARGETS],
    )
    estimates = []
    for name, qs in [
        ("izvorni", original_questions),
        ("dodana", set(samples)),
        ("prosireni", original_questions | set(samples)),
    ]:
        if not qs:
            continue
        a, b = [
            np.array([statistics.mean(full[q, model]) for q in sorted(qs)])
            for model in ("prirodni", "balansirani")
        ]
        d = b - a
        ix = np.random.default_rng(2026).integers(0, len(qs), size=(2000, len(qs)))
        lo, hi = np.percentile(d[ix].mean(1), [2.5, 97.5])
        estimates.append(
            dict(
                panel=name,
                questions=len(qs),
                templates=",".join(f"Q{q:02}" for q in sorted(qs)),
                natural=a.mean(),
                balanced=b.mean(),
                difference=d.mean(),
                lower=lo,
                upper=hi,
            )
        )
    save(
        target / "dopunski-prenos.csv",
        estimates,
        [
            "panel",
            "questions",
            "templates",
            "natural",
            "balanced",
            "difference",
            "lower",
            "upper",
        ],
    )


if __name__ == "__main__":
    score()
