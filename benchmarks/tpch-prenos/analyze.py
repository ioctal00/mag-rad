"""Score paired, stable paths with the models sealed before the first TPC-H capture."""

from collections import Counter, defaultdict
import csv
import numpy as np
import pandas as pd
import json
import sys
from common import D, FED, ROOT, read, sha, write

sys.path.insert(0, str(ROOT / "benchmarks/reprezentacije-v1/inventar"))
sys.path.insert(0, str(ROOT / "benchmarks/reprezentacije-v1/cjevovod"))
import build_inventory as bi
import core_utils as core

PRIOR = {1, 3, 5, 6, 10, 12, 14}
TARGETS = list(core.CORE_TARGETS)
RATIOS = [
    "DRF",
    "Tw_over_W",
    "Tw_max_over_W",
    "Tc_over_W",
    "ISF_W",
    "fdw_visit_cap",
    "fdw_local_rej",
    "D_rep_over_W",
]


def predict(x, model):
    c = np.array(model["center"])
    s = np.array(model["scale"])
    z = np.divide(x - c, s, out=np.zeros_like(x, dtype=float), where=s > 0)
    return core.fcm_membership(z, np.array(model["centers"])) @ np.array(model["Q"])


def validate_models():
    sys.path.insert(0, str(ROOT / "dokazi/08-revizija"))
    from h3 import features

    df = pd.read_csv(ROOT / "evaluacija/podaci/putanje.csv")
    test = df[df.skup == "nova logistika"]
    xt = features(test)
    y = test[
        ["regionalna_agregacija", "repartition", "upis_workera", "upis_koordinatora"]
    ].to_numpy()
    known = pd.read_csv(
        ROOT / "dokazi/08-revizija/rezultati/h3-balansiranje-familije.csv"
    )
    for m in read(D / "modeli.json"):
        out = (
            pd.Series(((predict(xt, m) - y) ** 2).mean(axis=1), index=test.sql_familija)
            .groupby(level=0)
            .mean()
        )
        expected = (
            known[
                (known.metoda == "KM meko")
                & (known.sjeme == m["seed"])
                & (known.uzorak == m["uzorak"])
            ]
            .set_index("sql_familija")
            .MSE
        )
        np.testing.assert_allclose(
            out.sort_index(), expected.sort_index(), atol=1e-12, rtol=0
        )


def extract(outcome):
    run = D / "runs" / outcome["step"] / outcome["label"]
    path = run / "trace.json"
    q = outcome["q"]
    if not path.exists():
        return []
    assert sha(path) == outcome["trace_sha256"]
    doc = read(path)
    g = bi.TraceGraph(doc["operator_execution_graph"])
    e = dict(
        source_kind="json",
        source_path=str(path),
        campaign_id="tpch_sf1",
        dataset_group="global",
        schema_name=FED,
        state_id=f"Q{q:02}",
        repetition_id=str(outcome["rep"]),
        logical_question_id=f"Q{q:02}",
        sql_family=f"Q{q:02}",
        template_or_variant="standard",
        declared_scale=1,
        declared_wan_ms=0,
        declared_fetch_size=10000,
        declared_topology="r3w2",
    )
    res = bi.extract_one_trace(e)
    if "error" in res:
        raise ValueError(res["error"])
    output = []
    for p in res["paths"]:
        attrs = g.attrs(p["path_id"])
        plan = attrs.get("gac_plan_path")
        remote_sql = attrs.get("normalized_remote_sql_hash")
        ident = (
            json.dumps([p["region"], plan, remote_sql], separators=(",", ":"))
            if plan is not None and remote_sql
            else ""
        )
        reasons = []
        if not outcome["accepted"]:
            reasons.append("unverified_run")
        if p["path_attribution_status"] != "proven":
            reasons.append("attribution_" + p["path_attribution_status"])
        if p["branches_in_same_region"] > 1 and p["repartition_present"]:
            reasons.append("shared_regional_exchange")
        if not p["task_closure_ok"]:
            reasons.append("worker_tasks_unresolved")
        if p["p_core_8d_status"] != "observed":
            reasons.append("profile_" + p["p_core_8d_status"])
        if p["path_kind"] != "fdw_regional_path" or not ident:
            reasons.append("branch_identity_missing")
        output.append(
            dict(
                question=q,
                rep=outcome["rep"],
                run_id=outcome["run_id"],
                identity=ident,
                region=p["region"],
                fdw_branch=p["fdw_branch_id"],
                path_id=p["path_id"],
                exclusion="|".join(reasons),
                attribution=p["path_attribution_status"],
                profile=p["p_core_8d_status"],
                missing=p.get("missing_fields"),
                drained=p["C_drained"],
                workers=p["workers_observed"],
                closure=p["task_closure_ok"],
                branches_in_region=p["branches_in_same_region"],
                block_size_sources=p["block_size_sources"],
                **{
                    k: p[k]
                    for k in [
                        "W",
                        "R_g",
                        "C",
                        "R_f",
                        "K_fetch",
                        "S_fetch",
                        "K_times_S",
                        "W_spread_abs",
                        "W_isf_denom_abs",
                        "D_rep_bytes",
                        "T_w_bytes",
                        "T_w_max_worker_bytes",
                        "T_c_bytes",
                        *RATIOS,
                        *TARGETS,
                    ]
                },
            )
        )
    return output


def save_csv(path, rows, fields=()):
    with path.open("w") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else fields)
        writer.writeheader()
        writer.writerows(rows)


def analyze():
    validate_models()
    out = D / "results"
    out.mkdir(exist_ok=True)
    outcomes = [
        read(D / "runs" / r["id"] / "outcome.json") for r in read(D / "schedule.json")
    ]
    gold = read(D / "LOCK.json")
    for file, h in gold["files"].items():
        assert sha(ROOT / file) == h
    records = []
    for o in outcomes:
        if o["phase"] == "main" and o.get("run_id"):
            records.extend(extract(o))
    save_csv(out / "paths.csv", records)
    by_key = defaultdict(list)
    for p in records:
        by_key[p["question"], p["identity"]].append(p)
    pairs = []
    sample = []
    ys = []
    qs = []
    for (q, identity), rows in sorted(by_key.items()):
        reasons = sorted(set(x for p in rows for x in p["exclusion"].split("|") if x))
        reps = Counter(p["rep"] for p in rows)
        if reps != {1: 1, 2: 1}:
            reasons.append("unpaired_or_ambiguous")
        signs = {tuple(int(bool(p[t])) for t in TARGETS) for p in rows}
        if len(signs) != 1:
            reasons.append("labels_changed")
        if not reasons:
            med = {k: float(np.median([float(p[k]) for p in rows])) for k in RATIOS}
            feat = core.extract_feature_vector(med, "P_core_8D")
            assert feat is not None and np.isfinite(feat).all()
            sample.append(feat)
            ys.append(next(iter(signs)))
            qs.append(q)
        pairs.append(
            dict(
                question=q,
                identity=identity,
                rows=len(rows),
                accepted=not reasons,
                reason="|".join(reasons),
                signatures="|".join("".join(map(str, s)) for s in sorted(signs)),
            )
        )
    save_csv(out / "pairs.csv", pairs)
    details = []
    if sample:
        for model in read(D / "modeli.json"):
            sq = (predict(np.asarray(sample), model) - np.asarray(ys)) ** 2
            for q in sorted(set(qs)):
                m = sq[np.array(qs) == q].mean(axis=0)
                details.append(
                    dict(
                        question=q,
                        model=model["uzorak"],
                        seed=model["seed"],
                        paths=qs.count(q),
                        MSE=float(m.mean()),
                        **dict(zip(TARGETS, m)),
                    )
                )
    save_csv(
        out / "mse.csv",
        details,
        ["question", "model", "seed", "paths", "MSE", *TARGETS],
    )
    scores = []
    if details:
        frame = pd.DataFrame(details)
        for subset, f in [
            ("all", frame),
            ("prior_motif", frame[frame.question.isin(PRIOR)]),
            ("other_motif", frame[~frame.question.isin(PRIOR)]),
        ]:
            if f.empty:
                continue
            av = f.groupby(["question", "model"]).mean(numeric_only=True)
            for metric in ["MSE", *TARGETS]:
                wide = av[metric].unstack()
                delta = wide.balansirani - wide.prirodni
                ci = core.block_bootstrap_ci(delta.to_dict())
                scores.append(
                    dict(
                        subset=subset,
                        metric=metric,
                        n=len(wide),
                        natural=wide.prirodni.mean(),
                        balanced=wide.balansirani.mean(),
                        difference=ci["mean"],
                        lower=ci["ci_lo"],
                        upper=ci["ci_hi"],
                    )
                )
    save_csv(
        out / "effects.csv",
        scores,
        [
            "subset",
            "metric",
            "n",
            "natural",
            "balanced",
            "difference",
            "lower",
            "upper",
        ],
    )
    byquery = []
    for q in range(1, 23):
        group = [r for r in outcomes if r["phase"] == "main" and r["q"] == q]
        paths = [r for r in records if r["question"] == q]
        byquery.append(
            dict(
                question=q,
                planned=len(group),
                attempts=sum(bool(r.get("run_id")) for r in group),
                completed=sum(r["status"] == "complete" for r in group),
                correct=sum(r["result_semantic_ok"] for r in group),
                quality=sum(r["accepted"] for r in group),
                raw_paths=len(paths),
                pairs=qs.count(q),
                sql_s="|".join(
                    str(round(r["duration_ms"] / 1000, 2))
                    if r.get("duration_ms") is not None
                    else ""
                    for r in group
                ),
            )
        )
    save_csv(out / "coverage.csv", byquery)
    save_csv(
        out / "runs.csv",
        [
            {
                k: r.get(k)
                for k in [
                    "step",
                    "phase",
                    "q",
                    "rep",
                    "run_id",
                    "label",
                    "status",
                    "sql_status",
                    "error",
                    "source_step",
                    "duration_ms",
                    "result_semantic_ok",
                    "returned_rows",
                    "result_sha256",
                    "reference_sha256",
                    "valid",
                    "complete",
                    "capture_quality",
                    "accepted",
                    "regional_roots",
                    "archive_bytes",
                    "archive_sha256",
                    "trace_sha256",
                ]
            }
            for r in outcomes
        ],
    )
    previous = pd.read_csv(ROOT / "evaluacija/podaci/putanje.csv")
    names = [
        "regionalna_agregacija",
        "repartition",
        "upis_workera",
        "upis_koordinatora",
    ]
    previous["signature"] = previous[names].astype(str).agg("".join, axis=1)
    tpch = defaultdict(list)
    for q, y in zip(qs, ys):
        tpch["".join(map(str, y))].append(q)
    regimes = []
    for i in range(16):
        sig = format(i, "04b")
        old = previous[previous.signature == sig]
        regimes.append(
            dict(
                signature=sig,
                development=int((old.skup == "razvojni").sum()),
                logistics=int((old.skup == "nova logistika").sum()),
                tpch_pairs=len(tpch[sig]),
                tpch_questions=len(set(tpch[sig])),
                questions=",".join(f"Q{q:02}" for q in sorted(set(tpch[sig]))),
            )
        )
    save_csv(out / "physical-coverage.csv", regimes)
    summary = dict(
        pilot=sum(r["phase"] == "pilot" for r in outcomes),
        planned=len(outcomes) - 3,
        runs=sum(r["attempts"] for r in byquery),
        correct=sum(r["correct"] for r in byquery),
        quality=sum(r["quality"] for r in byquery),
        paths=len(records),
        pairs=len(qs),
        questions=len(set(qs)),
        signatures=dict(Counter("".join(map(str, y)) for y in ys)),
        scores=scores,
    )
    write(out / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False)[:1100])


if __name__ == "__main__":
    if "--validate" in sys.argv:
        validate_models()
        print("80 family-level matches with archived logistics", flush=True)
    else:
        analyze()
