"""Reproduce the external transfer scores from paired capture-path measurements."""

import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median


def evaluate(rows, score):
    groups = defaultdict(list)
    for r in rows:
        groups[r["state_id"], r["region"]].append(r)
    assert len(groups) == 36
    h1 = []
    h2 = []
    for (state, region), pair in sorted(groups.items()):
        assert sorted(r["repetition"] for r in pair) == [1, 2]
        assert all(r["quality"] == "complete" for r in pair)
        assert all(r["oracle_sha256"] == pair[0]["oracle_sha256"] for r in pair)
        q = state[:3]
        matched = len({r["match"] for r in pair}) == 1

        def med(k, f):
            a = [r[k][f] for r in pair]
            return median(a) if matched and all(v is not None for v in a) else None

        row = dict(
            id=state + "-" + region,
            h1={k: med("h1", k) for k in pair[0]["h1"]},
            h2={k: med("h2", k) for k in pair[0]["h2"]},
        )
        scored = score(row)
        if int(q[1:]) <= 6:
            truth = pair[0]["truth"]
            expected = (
                "gac_aggregation"
                if state.endswith("detail")
                else "regional_preaggregation"
            )
            assert truth == expected and all(r["truth"] == truth for r in pair)
            h1.append(
                dict(
                    question=q,
                    state=state,
                    region=region,
                    truth=truth,
                    **row["h1"],
                    **{"class_" + k: v for k, v in scored["h1"].items()},
                )
            )
        if state.endswith("detail"):
            labels = {
                k: (
                    pair[0]["facts"][k]
                    if all(r["facts"][k] == pair[0]["facts"][k] for r in pair)
                    else None
                )
                for k in pair[0]["facts"]
            }
            h2.append(
                dict(
                    question=q,
                    region=region,
                    matched=matched,
                    features=row["h2"],
                    facts=labels,
                    prediction=scored["h2"],
                    missing={
                        k: [r["reasons"][k] for r in pair]
                        for k, v in row["h2"].items()
                        if v is None
                    },
                )
            )
    h1counts = {}
    for k in ("DRF", "W", "R", "W_R", "duration_ms"):
        c = Counter()
        for r in h1:
            p = r["class_" + k]
            c[
                p
                if p in ["unavailable", "unresolved"]
                else "correct"
                if p == r["truth"]
                else "wrong"
            ] += 1
        h1counts[k] = dict(c)

    def assess(rows):
        byq = defaultdict(list)
        byfact = defaultdict(lambda: defaultdict(list))
        for r in rows:
            byq[r["question"]].append(r)
        result = {}
        models = ["fcm", "dominant_fcm", "kmeans", "baseline"]
        for q, paths in sorted(byq.items()):
            preds = [r for r in paths if r["prediction"]]
            complete = [r for r in preds if None not in r["facts"].values()]
            mse = (
                {
                    m: mean(
                        mean(
                            (r["prediction"]["probabilities"][m][fact] - v) ** 2
                            for fact, v in r["facts"].items()
                        )
                        for r in complete
                    )
                    for m in models
                }
                if complete
                else {}
            )
            mae = (
                {
                    m: mean(r["prediction"]["coordinate_mae"][m] for r in preds)
                    for m in models[:-1]
                }
                if preds
                else {}
            )
            result[q] = dict(
                paths=len(paths),
                complete=len(complete),
                projected=len(preds),
                mse=mse,
                mae=mae,
            )
            for r in preds:
                for f, v in r["facts"].items():
                    if v is not None:
                        for m in models:
                            byfact[f, m][q].append(
                                (r["prediction"]["probabilities"][m][f] - v) ** 2
                            )

        def macro(metric):
            eligible = [v[metric] for v in result.values() if v[metric]]
            return (
                {m: mean(v[m] for v in eligible) for m in eligible[0]}
                if eligible
                else {}
            )

        facts = {
            f: {
                "known_projectable": sum(
                    r["prediction"] is not None and r["facts"][f] is not None
                    for r in rows
                ),
                "positive_projectable": sum(
                    r["prediction"] is not None and r["facts"][f] == 1 for r in rows
                ),
                "positive_all": sum(r["facts"][f] == 1 for r in rows),
                "known_all": sum(r["facts"][f] is not None for r in rows),
                "mse": {
                    m: mean(mean(vals) for vals in byfact[f, m].values())
                    for m in models
                    if byfact[f, m]
                },
            }
            for f in (rows[0]["facts"] if rows else [])
        }
        return dict(
            planned=len(rows),
            projection=sum(v["projected"] for v in result.values()),
            eligible=sum(v["complete"] for v in result.values()),
            eligible_questions=sum(bool(v["mse"]) for v in result.values()),
            mse=macro("mse"),
            mae=macro("mae"),
            per_question=result,
            by_fact=facts,
        )

    return (
        h1,
        h2,
        dict(
            h1=h1counts,
            h2=assess(h2),
            complex=assess([r for r in h2 if int(r["question"][1:]) >= 7]),
            coexistence=assess(
                [r for r in h2 if sum(v == 1 for v in r["facts"].values()) >= 2]
            ),
        ),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", type=Path)
    ap.add_argument("out", type=Path)
    a = ap.parse_args()
    protocol = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(protocol))
    from score import score

    rows = [json.loads(line) for line in a.paths.read_text().splitlines()]
    h1, h2, summary = evaluate(rows, score)
    a.out.mkdir(exist_ok=True, parents=True)
    with (a.out / "h1.csv").open("w") as f:
        w = csv.DictWriter(f, fieldnames=list(h1[0]))
        w.writeheader()
        w.writerows(h1)
    for name, data in [("h2.json", h2), ("summary.json", summary)]:
        (a.out / name).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
