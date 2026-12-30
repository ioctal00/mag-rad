"""Mjesto sabiranja, ključ raspodjele i memorija uz isti rezultat upita.

Iz sačuvanih pojedinačnih očitanja obnavlja uparene kontrole iz §9.4.
Osnovna provjera koristi standardnu biblioteku i sačuvane modele.
Opcija --ucenje zasebno provjerava uticaj dopune 86 razvojnih putanja.
"""
import argparse
import csv
import json
from collections import defaultdict
from math import dist, isclose, log1p
from pathlib import Path
from statistics import mean, median

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "podaci"
LABELS = ["regionalna_agregacija", "repartition", "upis_workera", "upis_koordinatora"]


def read(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def group_runs(runs, paths):
    """Jedna putanja po stanju i regionu. U oba obračuna ostaju ista tri izvršenja."""
    grouped = defaultdict(dict)
    for r in runs:
        state, i = r["oznaka"].rsplit("__r", 1)
        repeats = grouped[state, r["region"]]
        assert i not in repeats
        repeats[i] = r
    assert len(runs) == 612 and len(paths) == len(grouped) == 204
    assert set(grouped) == {(p["stanje"], p["region"]) for p in paths}
    totals = {}
    for p in paths:
        key = p["stanje"], p["region"]
        rows = grouped[key]
        assert set(rows) == {"1", "2", "3"}
        rows = rows.values()
        assert len({(r["rezultat"], r["tipovi"], r["redovi"]) for r in rows}) == 1
        for name in ("W", "R_g", "K_f", "D_rep", "B", "T_w"):
            assert median(int(r[name]) for r in rows) == float(p[name]), (key, name)
        assert all(int(r["agregacija"]) == int(p[LABELS[0]]) for r in rows)
        base = [int(r["vanjski"]) + int(r["priprema"]) for r in rows]
        assert median(base) * 8192 == float(p["T_c"]), key
        # Prvo saberi korijene unutar izvršenja, a tek onda uzmi medijan.
        totals[key] = median(b + int(r["zadaci"]) for b, r in zip(base, rows)) * 8192
        for value, label in zip((float(p["D_rep"]), float(p["T_w"]), totals[key]), LABELS[1:]):
            assert (value > 0) == bool(int(p[label])), (key, label)
    return totals


def paired_control(runs):
    """Dva upita, dva budžeta, tri ponavljanja, po četiri izvedbe i tri regiona."""
    cases = defaultdict(dict)
    answers = defaultdict(set)
    for row in runs:
        if not row["oznaka"].startswith("L2b_"):
            continue
        state, i = row["oznaka"].rsplit("__r", 1)
        _, query, placement, aggregation, coord, workers = state.split("_")
        assert coord == "64M"
        cases[query, workers, i][placement, aggregation, row["region"]] = row
        answers[query].add((row["rezultat"], row["tipovi"], int(row["redovi"])))
    assert len(cases) == 12 and set(answers) == {"LQ5", "LQ6"}
    for query, count in (("LQ5", 5249), ("LQ6", 2639)):
        one, = answers[query]
        assert one[2] == count
    results = defaultdict(set)
    for (query, memory, i), c in cases.items():
        assert len(c) == 12 and memory in {"64K", "64M"} and i in {"1", "2", "3"}
        if memory == "64K":
            # Poređenje pri istom upitu, regionu, rasporedu i mjestu agregacije.
            for key, low in c.items():
                high = cases[query, "64M", i][key]
                assert all(low[k] == high[k] for k in low if k not in {"oznaka", "T_w"})
                assert int(high["T_w"]) == 0
                spill = key[0] == "rep" or (query, key[1]) == ("LQ5", "partial")
                assert (int(low["T_w"]) > 0) == spill
        for region in ("eu", "us", "apac"):
            for agg in ("detail", "partial"):
                a, b = c["rep", agg, region], c["col", agg, region]
                assert int(a["D_rep"]) > 0 and int(b["D_rep"]) == 0
                assert all(a[k] == b[k] for k in ("W", "R_g", "B", "K_f"))
            for placement in ("rep", "col"):
                a, b = c[placement, "detail", region], c[placement, "partial", region]
                assert a["W"] == b["W"] and a["D_rep"] == b["D_rep"]
                assert all(int(a[k]) > int(b[k]) for k in ("R_g", "B", "K_f"))
                assert (a["agregacija"], b["agregacija"]) == ("0", "1")
        for placement in ("rep", "col"):
            for agg in ("detail", "partial"):
                rows = [c[placement, agg, region] for region in ("eu", "us", "apac")]
                results[query, placement, agg].add(tuple(
                    sum(int(r[k]) for r in rows) for k in ("R_g", "K_f", "D_rep")))
    for q, detail, partial, files in (("LQ5", 69, 18, 7180746), ("LQ6", 81, 9, 6253260)):
        for placement in ("col", "rep"):
            for agg, n in (("detail", detail), ("partial", partial)):
                (rows, fetches, d), = results[q, placement, agg]
                assert fetches == n and d == (0 if placement == "col" else files)
                if q == "LQ6":
                    assert rows == (78594 if agg == "detail" else 7917)
    return {k: next(iter(v)) for k, v in results.items()}


def vector(p, tc):
    w, g, tw, peak, skew, c, cap, filtered, d = (
        float(p[k]) for k in ("W", "R_g", "T_w", "T_w_max", "ISF_W", "C", "KfSf", "R_f", "D_rep"))
    return (log1p(w / g), log1p(tw / w), log1p(peak / w), log1p(tc / w),
            skew, log1p(c / cap), filtered / c, log1p(d / w))


def worker_memory_control(paths, groups):
    """Ista izvedba sa 64 MiB i 64 KiB na radnim čvorovima, po jednom regionu."""
    # Indeksi grupa mogu biti različiti pri novom učenju. Dvije dodjele
    # upoređujemo samo unutar jednog modela.
    states = {(p["stanje"], p["region"]): (p, label)
              for p, label in zip(paths, groups, strict=True) if p["stanje"].startswith("L2b_")}
    assert len(states) == 48
    changes = defaultdict(int)
    initial = set()
    for (state, region), (high, a) in states.items():
        if not state.endswith("_64M_64M"):
            continue
        initial.add(a)
        low, b = states[state.removesuffix("_64M") + "_64K", region]
        x, y = (vector(p, float(p["T_c"])) for p in (high, low))
        # Samo ukupni i vršni upisi radnih čvorova mogu se razlikovati.
        assert x[1:3] == (0, 0) and x[:1] + x[3:] == y[:1] + y[3:]
        assert float(high["T_c"]) == float(low["T_c"]) == 0
        spill = low["upis_workera"] == "1"
        assert (y[1] > 0) == spill and (y[2] > 0) == spill
        assert (a != b) == spill
        changes[state.split("_")[1], spill] += 1
    assert len(initial) == 1
    assert changes == {("LQ6", True): 6, ("LQ6", False): 6,
                       ("LQ5", True): 9, ("LQ5", False): 3}


def estimate(model, p, tc):
    x = vector(p, tc)
    scale = model["standardizacija"]["omjeri_8D"]
    z = [(a - b) / s for a, b, s in zip(x, scale["sredina"], scale["devijacija"], strict=True)]
    distances = [dist(z, center) for center in model["fcm_K6"]["centri"]]
    weights = [1 / d**2 for d in distances] if min(distances) else [int(d == 0) for d in distances]
    u = [a / sum(weights) for a in weights]
    freq = model["zakljucane_Q_za_provjeru"]["fcm_K6"]
    score = [sum(a * b for a, b in zip(u, col, strict=True)) for col in zip(*freq)]
    assert score[1] <= score[3]
    err = mean((a - int(p[k]))**2 for a, k in zip(score, LABELS, strict=True))
    assert u.count(max(u)) == 1
    if p["region"] == "eu":
        expected = {"L2b_LQ6_rep_detail_64M_64M": 0.24, "L2b_LQ6_col_detail_64M_64M": 0.39}
        if p["stanje"] in expected:
            assert round(max(u), 2) == expected[p["stanje"]]
    return u.index(max(u)), err


def retrain(new, totals):
    """Ponovi razvojnu unakrsnu provjeru i prenos. Logistika ne ulazi u učenje."""
    import sys
    import numpy as np

    sys.path.insert(0, str(HERE / "lokalni-planovi"))
    import poredi
    from prenos import macro

    core = poredi.core
    fam, inputs, y, missing, _ = poredi.test.load_data()
    cases = poredi.variants(inputs, missing, poredi.HERE)
    target = np.array([[int(p[k]) for k in LABELS] for p in new])
    target_families = np.array([p["sql_familija"] for p in new])
    baseline = macro((target - y.mean(0))**2, target_families).mean()

    def fit(x, labels):
        scale = core.FrozenScaler("zscore").fit(x)
        z = scale.transform(x)
        centers, _ = core.fit_fcm(z, k=6, m=2.0)
        q, _ = core.fit_prototype_profiles(z, labels, centers, method_family="fcm")
        assert np.all(q[:, 1] <= q[:, 3])
        return scale, centers, q

    print("učenje,logistika,razvojna_greška,osnovica,greška,smanjenje,porast")
    for name in ("arhiva", "bez_zadataka", "sa_zadacima"):
        x = cases[name]["omjeri"]
        held_out = np.zeros_like(y, dtype=float)
        for family in np.unique(fam):
            test = fam == family
            scale, centers, q = fit(x[~test], y[~test])
            held_out[test] = core.fcm_membership(scale.transform(x[test]), centers) @ q
        dev = macro((held_out - y)**2, fam).mean()
        scale, centers, q = fit(x, y)
        for scope in ("uži", "puni"):
            features = np.array([vector(p, float(p["T_c"]) if scope == "uži"
                                        else totals[p["stanje"], p["region"]]) for p in new])
            memberships = core.fcm_membership(scale.transform(features), centers)
            worker_memory_control(new, memberships.argmax(axis=1))
            err = macro((memberships @ q - target)**2, target_families).mean()
            reduction, increase = 1 - err / baseline, err - dev
            assert reduction < 0.40 and increase > 0.08
            measures = (dev, baseline, err, reduction, increase)
            print(name, scope, *(f"{v:.9f}" for v in measures), sep=",")


def check(training=False):
    runs = read(HERE / "prenos-grane.csv")
    paths = read(DATA / "putanje.csv")
    model = json.loads((DATA / "fiksirani_model.json").read_text(encoding="utf-8"))
    assert model["redoslijed_osobina"] == LABELS
    dev = [p for p in paths if p["skup"] == "razvojni" and p["repartition"] == "1"]
    assert len(dev) == 74 and all(p["upis_koordinatora"] == "1" for p in dev)
    for row in model["zakljucane_Q_za_provjeru"]["fcm_K6"]:
        assert row[1] <= row[3]
    new = [p for p in paths if p["skup"] == "nova logistika"]
    additional = [p for p in paths if p["skup"].startswith("novi skup:")]
    totals = group_runs(runs, new + additional)
    pairs = paired_control(runs)
    assert len(new) == 144
    assert sum(int(r["planova"]) for r in runs if r["oznaka"].startswith("L2")) == 621
    rep = [p for p in new if p["repartition"] == "1"]
    assert len(rep) == 30 and all(totals[p["stanje"], p["region"]] == 0 for p in rep)
    other = [p for p in additional if p["skup"] == "novi skup: nove kombinacije"]
    assert len(other) == 36 and all(p["repartition"] == "1" and p["upis_koordinatora"] == "0" for p in other)
    changed = 0
    errors = [defaultdict(list), defaultdict(list)]
    dominant = []
    for p in new:
        old = float(p["T_c"])
        full = totals[p["stanje"], p["region"]]
        changed += old != full
        for group, tc in zip(errors, (old, full)):
            label, err = estimate(model, p, tc)
            group[p["sql_familija"]].append(err)
        if p["stanje"].startswith("L2b_"):
            assert old == full
        dominant.append(label)
    assert changed == 9
    worker_memory_control(new, dominant)
    assert all(len(e) == 8 for e in errors)
    mse = [mean(mean(v) for v in e.values()) for e in errors]
    for actual, expected in zip(mse, (0.221564, 0.221658)):
        assert isclose(actual, expected, abs_tol=0.0000005)
    if training:
        retrain(new, totals)
    else:
        scores = read(HERE / "prenos-ucenje.csv")
        assert [(r["učenje"], r["logistika"]) for r in scores] == [
            (tr, test) for tr in ("arhiva", "bez_zadataka", "sa_zadacima") for test in ("uži", "puni")]
        for row in scores:
            err, dev, base, reduction, increase = (
                float(row[key]) for key in ("greška", "razvojna_greška", "osnovica", "smanjenje", "porast"))
            assert isclose(err - dev, increase, abs_tol=2e-9)
            assert isclose(1 - err / base, reduction, abs_tol=5e-9)
            assert reduction < 0.40 and increase > 0.08
        for row, err in zip(scores[:2], mse):
            assert isclose(float(row["greška"]), err, abs_tol=1e-9)
        assert round(float(scores[-1]["greška"]), 3) == 0.224
    return pairs, mse


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Pokrenite bez opcije -O.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ucenje", action="store_true", help="Ponovi učenje FCM-a i ispiši CSV.")
    args = parser.parse_args()
    pairs, mse = check(args.ucenje)
    if not args.ucenje:
        print("Upit, raspodjela, sabiranje, redovi na izlazu regiona, broj dohvata, datoteke u B")
        for key, measures in sorted(pairs.items()):
            print(*key, *measures, sep=",")
        print("FCM, MSE na logističkoj shemi bez lokalnih zadataka i s njima", *mse)
