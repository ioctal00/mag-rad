#!/usr/bin/env python3
"""Naknadne provjere H1, H2 i RQ4 na fiksnoj razvojnoj arhivi. Bez pristupa klasteru."""
import argparse
import csv
import os
import sys
from collections import defaultdict
from pathlib import Path

for var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ[var] = "1"

import numpy as np
import mjerenja
import prenos
import razdvajanje

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PIPE = ROOT / "benchmarks/reprezentacije-v1/cjevovod"
sys.path.insert(0, str(PIPE))
import core_utils as core
from run_h1_offline import build_state_path_pairs

K_VALUES = (2, 4, 6)
SCALES = ("median_iqr", "zscore")
FEATURES = ("DRF", "Tw", "Tw_max", "Tc", "ISF", "posjete", "filter", "Drep")
REPS = {"omjeri": "P_core_8D", "log": "B2_match_8D", "sirovi": "B1_match_8D",
        "vrijeme": "B0_time_fdw"}


def read(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def save(out, name, rows):
    with (out / name).open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: f"{v:.9f}" if isinstance(v, float) else v for k, v in row.items()})


def load_data():
    executions, paths, manifest = core.load_inventory()
    dev = [r for r in core.aggregate_state_paths(executions, paths)
           if r["campaign_id"] in core.D1_DEV_CAMPAIGNS]
    records = [r for r in dev if core.extract_feature_vector(r, "P_core_8D") is not None]
    # Parovi se odaberu jednom po ispravljenom postupku iz dokazi/08-revizija/h1.py.
    # Filtriranje u nastavku može ih samo ukloniti, nikad zamijeniti drugim parovima.
    pairs = build_state_path_pairs(dev, manifest, set(core.D1_DEV_CAMPAIGNS),
                                   executions=executions)
    ix = {r["state_path_id"]: i for i, r in enumerate(records)}
    assert len(ix) == len(records) == 1180
    excluded = [r for r in dev if r["state_path_id"] not in ix]
    assert len(excluded) == 4
    assert all(r["W"] == r["R_g"] == r["C"] == 0 for r in excluded)
    assert all(r["K_fetch"] > 0 and r["K_times_S"] > 0 for r in dev)
    assert all(min(r["W"], r["R_g"], r["C"]) > 0 for r in records)
    p = defaultdict(lambda: defaultdict(list))
    for pair in pairs:
        a, b = (ix.get(pair[key]["state_path_id"]) for key in ("a", "b"))
        if pair["cat"] in ("P2", "P3") and a is not None and b is not None:
            family = pair["family"]
            assert all(records[i]["semantic_sql_family"] == family for i in (a, b))
            p[family][pair["cat"]].append((a, b))

    # Ista numeracija FDW grana kao u aggregate_state_paths. Dovoljan je
    # jedan nedostajući plan u ponavljanjima da cijela putanja bude označena.
    raw = read(HERE / "planovi.csv")
    coverage = {(r["trace_sha256"], r["path_id"]): r for r in raw}
    seen = set()
    by_region = defaultdict(list)
    for r in paths:
        if r["campaign_id"] in core.D1_DEV_CAMPAIGNS:
            by_region[r["execution_id"], r["region"]].append(r)
    missing = np.zeros(len(records), dtype=bool)
    for group in by_region.values():
        order = sorted(group, key=lambda r: (r["fdw_branch_id"], r["path_id"]))
        for i, r in enumerate(order):
            n = int(r["local_coord_tasks"] or 0)
            if not n:
                continue
            key = (r["trace_sha256"], r["path_id"])
            seen.add(key)
            assert n == int(coverage[key]["zadaci"])
            pos = ix[f"{r['campaign_id']}:{r['state_id']}:{r['region']}:b{i}"]
            if int(coverage[key]["zasebni_planovi"]) < n:
                missing[pos] = True
                assert float(r["T_c_bytes"]) > 0
    assert set(coverage) == seen and len(seen) == len(raw)
    y = np.array([r["core_bits"] for r in records], dtype=float)
    families = np.array([r["semantic_sql_family"] for r in records])
    x = {key: np.array([core.extract_feature_vector(r, name) for r in records])
         for key, name in REPS.items()}
    assert all(np.isfinite(matrix).all() for matrix in x.values())
    assert not any(int(r["zasebni_planovi"]) for r in raw)
    assert (missing.sum(), y[:, 1].sum(), y[~missing, 1].sum()) == (86, 74, 0)
    assert (y[missing].sum(axis=1) >= 2).all()
    in_pairs = {i for group in p.values() if group["P2"] and group["P3"]
                for cat in ("P2", "P3") for pair in group[cat] for i in pair}
    assert len(in_pairs) == 661 and missing[sorted(in_pairs)].sum() == 86
    assert np.array_equal(x["omjeri"][:, [7, 1, 3]] > 0, y[:, 1:])
    return families, x, y, missing, p


def auroc(families, x, pairs, train, test, scale):
    # U svakoj familiji računaju se dva skupa udaljenosti na istoj skali.
    scores, counts = {}, {}
    for fam in sorted(pairs):
        keep = [[(a, b) for a, b in pairs[fam][cat] if test[a] and test[b]]
                for cat in ("P2", "P3")]
        if not all(keep):
            continue
        counts[fam] = len({i for group in keep for pair in group for i in pair})
        row = {}
        for name, values in x.items():
            scaler = core.FrozenScaler(scale).fit(values[train & (families != fam)])
            z = scaler.transform(values)
            distances = [[np.linalg.norm(z[a] - z[b]) for a, b in group] for group in keep]
            row[name] = core.exact_auroc(*distances)
        for name in ("log", "vrijeme", "sirovi"):
            row["omjeri-" + name] = row["omjeri"] - row[name]
        scores[fam] = row
    return scores, counts


def fit_predict(z, y, query, k, seeds=core.SEEDS):
    km, _ = core.fit_kmeans(z, k, seeds=seeds)
    fc, _ = core.fit_fcm(z, k, m=2.0, seeds=seeds)
    qkm, _ = core.fit_prototype_profiles(z, y, km, method_family="km")
    qfc, _ = core.fit_prototype_profiles(z, y, fc, method_family="fcm")
    u = core.fcm_membership(query, fc)
    weights = core.fcm_membership(z, fc) ** 2
    weighted = (weights.T @ y) / weights.sum(axis=0)[:, None]
    return {"KM": qkm[core.hard_assign(query, km)], "FCM": u @ qfc,
            "FCM_u2": u @ weighted, "KM_meko": core.fcm_membership(query, km) @ qkm}


def mixed_scores(families, x, y, train, test, scale, seeds=core.SEEDS, also_all=False):
    mixed = (y.sum(axis=1) >= 2) & test
    scores, counts = {}, {}
    for fam in np.unique(families[test if also_all else mixed]):
        tr = train & (families != fam)
        held = test & (families == fam)
        sel = mixed[held]
        scaler = core.FrozenScaler(scale).fit(x[tr])
        z = scaler.transform(x[tr])
        query = scaler.transform(x[held])
        by_method = defaultdict(list)
        for k in K_VALUES:
            for method, pred in fit_predict(z, y[tr], query, k, seeds).items():
                # Prosjek gubitaka, ne greška prosječne procjene.
                err = ((pred - y[held]) ** 2).mean(axis=1)
                if sel.any():
                    by_method[method].append(err[sel].mean())
                    by_method[f"{method}_K{k}"].append(err[sel].mean())
                if also_all and k == 6:
                    by_method[method + "_sve_K6"].append(err.mean())
        row = {key: float(np.mean(vals)) for key, vals in by_method.items()}
        if sel.any():
            for method in ("FCM", "KM_meko", "FCM_u2"):
                row[method + "-KM"] = row[method] - row["KM"]
            row["FCM_u2-FCM"] = row["FCM_u2"] - row["FCM"]
        scores[fam], counts[fam] = row, int(sel.sum())
    return scores, counts


def summarize(case, scale, rows, counts, summary, details, reference=None):
    for metric in sorted(set().union(*(row.keys() for row in rows.values()))):
        block = {f: row[metric] for f, row in sorted(rows.items()) if metric in row}
        values = [(metric, block)]
        if reference is not None and metric in ("FCM", "KM", "FCM_sve_K6", "KM_sve_K6"):
            values.append(("promjena_" + metric, {f: v - reference[f][metric]
                                                   for f, v in block.items()}))
        for name, group in values:
            ci = core.block_bootstrap_ci(group)
            summary.append(dict(uzorak=case, skala=scale, mjera=name,
                                putanje=sum(counts[f] for f in group),
                                familije=len(group), prosjek=ci["mean"],
                                donja=ci["ci_lo"], gornja=ci["ci_hi"]))
            for f, value in group.items():
                details.append(dict(uzorak=case, skala=scale, mjera=name, familija=f,
                                    putanje=counts[f], vrijednost=value))


def rules(families, x, y):
    rows = []
    mixed = y.sum(axis=1) >= 2
    for threshold in (2, 3, 5, 8, 10):
        pred = np.column_stack((x[:, 0] > np.log1p(threshold), x[:, [7, 1, 3]] > 0))
        errors = pred[mixed, 0].astype(int) - y[mixed, 0]
        mse = np.mean((pred - y) ** 2, axis=1)
        ci = core.block_bootstrap_ci({f: mse[mixed & (families == f)].mean()
                                      for f in np.unique(families[mixed])})
        rows.append(dict(prag=threshold, propusti=int((errors < 0).sum()),
                         pogresne_prijave=int((errors > 0).sum()), po_putanji=mse[mixed].mean(),
                         po_familiji=ci["mean"], donja=ci["ci_lo"], gornja=ci["ci_hi"]))
    return rows


def main():
    if not __debug__:
        raise SystemExit("Pokrenite bez opcije -O da bi se provjere izvršile.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("izlaz", type=Path, help="Novi direktorij za izlazne CSV datoteke")
    args = parser.parse_args()
    out = args.izlaz
    out.mkdir(parents=True, exist_ok=False)
    save(out, "trosak.csv", mjerenja.parovi(read))
    save(out, "veze.csv", mjerenja.mreza(read))
    save(out, "fragmenti.csv", mjerenja.fragmenti(read))
    f, x, y, missing, pairs = load_data()
    save(out, "prenos.csv", prenos.prenos(core, read, f, x["omjeri"], y))
    all_paths, complete = np.ones(len(f), dtype=bool), ~missing
    mixed = y.sum(axis=1) >= 2
    save(out, "pragovi.csv", rules(f, x["omjeri"], y))
    assert (mixed.sum(), (complete & mixed).sum()) == (201, 115)
    # Četvrta provjera ostavlja sve putanje. Pri uklanjanju iznosa T_c
    # uklanja se i odgovarajući operand u oba prikaza izvornih brojača.
    without = {name: np.delete(matrix, 3 if name == "omjeri" else 4, axis=1)
               if name != "vrijeme" else matrix for name, matrix in x.items()}
    cases = [("sve", all_paths, all_paths, x), ("potpune", complete, complete, x),
             ("samo_test_potpune", all_paths, complete, x),
             ("bez_Tc", all_paths, all_paths, without)]
    s1, d1, s2, d2 = [], [], [], []
    for scale in SCALES:
        for case, train, test, features in cases:
            by, n = auroc(f, features, pairs, train, test, scale)
            assert (sum(n.values()), len(n)) == ((661, 15) if test.all() else (551, 13))
            summarize(case, scale, by, n, s1, d1)
    save(out, "h1.csv", s1)
    save(out, "h1_familije.csv", d1)
    controls = []
    for scale in SCALES:
        for name, keep in (("sve", all_paths), ("potpune", complete)):
            controls.extend(razdvajanje.evaluate(core, f, x, y, pairs, keep, name, scale))
    save(out, "h1_mehanizmi.csv", controls)
    print("H1 i pragovi završeni.", flush=True)
    for scale in SCALES:
        for case, train, test, features in cases:
            by, n = mixed_scores(f, features["omjeri"], y, train, test, scale)
            summarize(case, scale, by, n, s2, d2)
            print(case, scale, core.block_bootstrap_ci({k: v["FCM-KM"] for k, v in by.items()}),
                  flush=True)
    save(out, "h2.csv", s2)
    save(out, "h2_familije.csv", d2)

    # Za RQ4 svi ciljevi ostaju isti. Prati se i model sa šest centara
    # na svim putanjama, uključujući familije bez mješovitih slučajeva.
    abl, detail = [], []
    skip = {"sve": (), **{k: (j,) for j, k in enumerate(FEATURES)},
            "oba_Tw": (1, 2), "upisi_i_razmjena": (1, 2, 3, 7)}
    for scale in SCALES:
        for name, omitted in skip.items():
            a = np.delete(x["omjeri"], omitted, axis=1)
            by, n = mixed_scores(f, a, y, all_paths, all_paths, scale, also_all=True)
            if not omitted:
                ref = by
            for metrics, counts in (
                (("KM", "FCM"), n),
                (("KM_sve_K6", "FCM_sve_K6"), {g: int((f == g).sum()) for g in by})
            ):
                scores = {g: {m: row[m] for m in metrics} for g, row in by.items() if metrics[0] in row}
                summarize(name, scale, scores, counts, abl, detail, ref)
            print("RQ4", scale, name, flush=True)
    save(out, "izostavljanje.csv", abl)
    save(out, "izostavljanje_familije.csv", detail)

    seeds, details = [], []
    for scale in SCALES:
        for seed in core.SEEDS:
            by, n = mixed_scores(f, x["omjeri"], y, all_paths, all_paths, scale, seeds=(seed,))
            summarize(seed, scale, by, n, seeds, details)
    save(out, "inicijalizacije.csv", seeds)
    print("Završene pojedinačne inicijalizacije.", flush=True)


if __name__ == "__main__":
    main()
