"""Ponavljanja u razvojnom skupu i naknadna primjena gotovih modela na druge familije."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
import sys
from math import dist, isclose
from statistics import fmean

from kontrola_prenosa import DATA, LABELS, read, vector

EVIDENCE = DATA.parents[1] / "dokazi"
SOURCE = EVIDENCE / "06-reprezentacije-v1"
K_VALUES = (2, 4, 6)
CAMPAIGNS = {"corpus", "h1_physical", "formula"}
BITS = ("regional_agg_present", "repartition_present", "worker_spill_present", "regional_spill_present")


def labels(row):
    return tuple(int(row[key]) for key in LABELS)


def repetitions(dev):
    """Rekonstrukcija ključa kao u core_utils.aggregate_state_paths, prije medijana."""
    inventory = SOURCE / "inventar"
    runs = {r["execution_id"]: r for r in read(inventory / "execution_inventory.csv")
            if r["campaign_id"] in CAMPAIGNS}
    counts = Counter((r["campaign_id"], r["state_id"]) for r in runs.values())
    assert len(runs) == 1216 and Counter(counts.values()) == {2: 500, 3: 72}
    branches = defaultdict(list)
    for r in read(inventory / "path_inventory.csv"):
        if r["execution_id"] in runs:
            branches[r["execution_id"], r["region"]].append(r)
    observations = defaultdict(dict)
    for group in branches.values():
        for i, r in enumerate(sorted(group, key=lambda b: (b["fdw_branch_id"], b["path_id"]))):
            key = f"{r['campaign_id']}:{r['state_id']}:{r['region']}:b{i}"
            rep = r["repetition_id"]
            assert rep not in observations[key] and all(r[b] in ("true", "false") for b in BITS)
            observations[key][rep] = tuple(int(r[b] == "true") for b in BITS)
    assert len(observations) == 1184 and len(dev) == 1180
    stable = 0
    for r in dev:
        responses = observations[r["state_path_id"]].values()
        assert len(responses) == counts[r["state_path_id"].split(":")[0], r["stanje"]]
        assert tuple(int(2 * sum(col) >= len(col)) for col in zip(*responses, strict=True)) == labels(r)
        stable += len(set(responses)) == 1
    assert stable == 1179
    print("Razvojni skup, izvršenja, epizode, putanje i putanje s istim oznakama:",
          len(runs), len(counts), len(dev), stable)


def loss(row, model, k, method):
    sc = model["scaler"]
    x = vector(row, float(row["T_c"]))
    z = [(a - b) / s for a, b, s in zip(x, sc["center"], sc["scale"], strict=True)]
    fit = model["by_K"][str(k)][method]
    distances = [dist(z, c)**2 for c in fit["centers"]]
    # Prve četiri kolone sadrže učestalosti mehanizama među članovima grupe.
    q = [values[:len(BITS)] for values in fit["Q_bundle"]]
    assert len(q) == len(distances) == k
    if method == "km":
        pred = q[distances.index(min(distances))]
    else:
        assert fit["m"] == 2
        weights = ([int(d < 1e-24) for d in distances] if min(distances) < 1e-24
                   else [1 / d for d in distances])
        pred = [sum(w * v for w, v in zip(weights, col, strict=True)) / sum(weights)
                for col in zip(*q)]
    return fmean((a - b)**2 for a, b in zip(pred, labels(row), strict=True))


def group_key(family, mode):
    # Vidi provjeru SQL predložaka u run_final_offline_audit.py.
    if mode != "izvorne oznake" and family == "logistika:L2:LQ1_skew":
        return "logistika:L2:LQ1"
    if mode == "srodni predlošci":
        if family.startswith("events:L1:E_rep_agg_"):
            return "events:L1:E_rep_agg"
        if family == "logistika:L2:LQ6":
            return "logistika:L2:LQ5"
    return family


def intervals(deltas):
    """Provjera osjetljivosti krajnjih tačaka na broj uzoraka, bez novog učenja."""
    import core_utils as core
    for n in (core.BOOTSTRAP_N, 200_000):
        result = core.block_bootstrap_ci(deltas, n_boot=n)
        print(f"  {n} uzoraka, 95% interval [{result['ci_lo']:+.6f}, {result['ci_hi']:+.6f}]")


def check(with_intervals=False):
    rows = read(DATA / "putanje.csv")
    assert len(rows) == len({r["state_path_id"] for r in rows})
    dev = [r for r in rows if r["skup"] == "razvojni"]
    repetitions(dev)
    families = {r["sql_familija"] for r in dev}
    mixed = [r for r in dev if sum(labels(r)) >= 2]
    assert (len(families), len(mixed), len({r["sql_familija"] for r in mixed})) == (20, 201, 11)
    other = [r for r in rows if r["skup"] != "razvojni" and sum(labels(r)) >= 2]
    test = [r for r in other if r["sql_familija"] not in families]
    assert len(other) == 235 and len(test) == 217
    assert {r["skup"] for r in other if r["sql_familija"] in families} == {"parametarski test"}
    print("H2, izvan razvoja, mješovite putanje po skupu:", dict(Counter(r["skup"] for r in test)))
    reference = read(EVIDENCE / "08-revizija/rezultati/h3-prenos.csv")
    for manifest in ("MODEL_FREEZE.sha256", "MODEL_FREEZE_V1_1.sha256"):
        digest, name = (SOURCE / "modeli" / manifest).read_text().split()
        raw = (SOURCE / "modeli" / name).read_bytes()
        assert sha256(raw).hexdigest() == digest
        frozen = json.loads(raw)
        assert tuple(frozen["core_targets"]) == BITS
        model = frozen["models_by_rep"]["P_core_8D"]
        assert model["n_train_state_paths"] == len(dev) and model["n_train_families"] == len(families)
        scale = model["scaler"]["mode"]
        if scale == "zscore":
            # Zasebna kontrola primjene modela na svim putanjama, prije izdvajanja mješovitih.
            for method, title in (("km", "KM tvrdo"), ("fcm", "FCM meko")):
                per_set = defaultdict(lambda: defaultdict(list))
                for r in rows:
                    if r["skup"] != "razvojni":
                        per_set[r["skup"]][r["sql_familija"]].append(loss(r, model, 6, method))
                expected = {r["skup"]: float(r["MSE"]) for r in reference
                            if r["podskup"] == "sve" and r["metoda"] == title}
                assert per_set.keys() == expected.keys()
                for key, groups in per_set.items():
                    assert isclose(fmean(map(fmean, groups.values())), expected[key], abs_tol=1e-10)
        # Jednaka težina za svako K, zatim prosjek po putanjama unutar svake familije.
        scores = [(r, [fmean(loss(r, model, k, m) for k in K_VALUES) for m in ("km", "fcm")])
                  for r in test]
        for mode, n in (("izvorne oznake", 18), ("isti upit", 17), ("srodni predlošci", 14)):
            groups = defaultdict(list)
            for r, values in scores:
                groups[group_key(r["sql_familija"], mode)].append(values)
            assert len(groups) == n
            means = {key: tuple(map(fmean, zip(*group, strict=True))) for key, group in groups.items()}
            km, fcm = map(fmean, zip(*means.values(), strict=True))
            deltas = {key: b - a for key, (a, b) in sorted(means.items())}
            print(f"{scale}, {mode} ({n}): KM {km:.6f}, FCM {fcm:.6f}, razlika {fcm - km:+.6f}")
            if with_intervals:
                intervals(deltas)
            if mode == "isti upit":
                assert 0.25 < fcm < km
                assert round(fcm - km, 3) == {"median_iqr": -0.034, "zscore": -0.029}[scale]
                if with_intervals:
                    for key, delta in deltas.items():
                        print(f"  {key} ({len(groups[key])}): {delta:+.6f}")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Pokrenite bez opcije -O da bi se provjere izvršile.")
    sys.path.insert(0, str(DATA.parents[1] / "benchmarks/reprezentacije-v1/cjevovod"))
    check(with_intervals=True)
