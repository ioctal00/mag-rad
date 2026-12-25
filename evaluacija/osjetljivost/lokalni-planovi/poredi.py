#!/usr/bin/env python3
"""Ponovi H1 i H2 s dva obračuna istih novih izvršenja."""
import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import ponovi as test
import numpy as np

core = test.core
RAW = ("W", "W_spread_abs", "W_isf_denom_abs", "R_g", "C", "R_f",
       "K_fetch", "S_fetch", "T_w_bytes", "T_w_max_worker_bytes", "D_rep_bytes")
REPRESENTATIONS = ("omjeri", "log", "sirovi")
SCENARIOS = {
    # Prva vrijednost bira ostale operande, druga obuhvat upisa koordinatora.
    "bez_zadataka": ("ponavljanje", "bez"),
    "sa_zadacima": ("ponavljanje", "svi"),
    "samo_Tc_bez": ("arhiva", "bez"),
    "samo_Tc_sa": ("arhiva", "svi"),
}
CONTRASTS = {
    "ucinak_zadataka": ("sa_zadacima", "bez_zadataka"),
    "ucinak_samo_Tc": ("samo_Tc_sa", "samo_Tc_bez"),
}


def ratio(numerator, denominator):
    # Ista preciznost kao u build_inventory.write_csv, prije medijana.
    return round(numerator / denominator, 6)


def changed_branch(original, measured, source, scope):
    # Nikad ne dodajemo nove blokove na stare. U oba obračuna svi članovi
    # zbira T_c potiču iz istog ponovljenog izvršenja.
    blocks = int(measured["vanjski"]) + int(measured["priprema"])
    if scope == "svi":
        blocks = int(measured["ukupno"])
    assert blocks > 0
    numbers = measured if source == "ponavljanje" else original
    values = {key: float(numbers[key]) for key in RAW}
    w = values["W"]
    c = values["C"]
    values["T_c_bytes"] = 8192 * blocks
    values["K_times_S"] = values["K_fetch"] * values["S_fetch"]
    values.update(
        DRF=ratio(w, values["R_g"]),
        Tw_over_W=ratio(values["T_w_bytes"], w),
        Tw_max_over_W=ratio(values["T_w_max_worker_bytes"], w),
        Tc_over_W=ratio(values["T_c_bytes"], w),
        ISF_W=ratio(values["W_spread_abs"], values["W_isf_denom_abs"]),
        fdw_visit_cap=ratio(c, values["K_times_S"]),
        fdw_local_rej=ratio(values["R_f"], c),
        D_rep_over_W=ratio(values["D_rep_bytes"], w),
    )
    return {**original, **{key: str(value) for key, value in values.items()}}


def matrices(executions, paths):
    records = [r for r in core.aggregate_state_paths(executions, paths)
               if r["campaign_id"] in core.D1_DEV_CAMPAIGNS
               and core.extract_feature_vector(r, "P_core_8D") is not None]
    data = {name: np.array([core.extract_feature_vector(r, test.REPS[name]) for r in records])
            for name in REPRESENTATIONS}
    return [r["state_path_id"] for r in records], data


def variants(original, affected, source):
    executions, paths, _ = core.load_inventory()
    run_hash = {r["oznaka"]: r["izvor_sha256"] for r in test.read(source / "izvrsenja.csv")}
    branches = test.read(source / "grane.csv")
    replacements = {(run_hash[r["oznaka"]], r["izvorna_grana"]): r for r in branches}
    expected = {(r["trace_sha256"], r["path_id"]) for r in test.read(HERE.parent / "planovi.csv")}
    assert len(replacements) == len(branches) == 184 and replacements.keys() == expected
    keys, base = matrices(executions, paths)
    for name in REPRESENTATIONS:
        np.testing.assert_array_equal(base[name], original[name])
    ids = set()
    selected = []
    for i, p in enumerate(paths):
        new = replacements.get((p["trace_sha256"], p["path_id"]))
        if new is None:
            continue
        assert p["region"] == new["region"] and int(p["branches_in_same_region"]) == 1
        # Ako se promijene oznake mehanizama, izvorni parovi više nisu
        # ista poređenja. To se mora riješiti prije ponavljanja ocjene.
        assert all(p[key] == new[key] for key in core.CORE_TARGETS), (p["path_id"], new["oznaka"])
        ids.add(f"{p['campaign_id']}:{p['state_id']}:{p['region']}:b0")
        selected.append((i, new))
    assert len(selected) == 184
    assert ids == set(np.asarray(keys)[affected]) and len(ids) == 86
    result = {"arhiva": original}
    for case, (operands, coverage) in SCENARIOS.items():
        current = paths.copy()
        for index, new in selected:
            current[index] = changed_branch(paths[index], new, operands, coverage)
        order, features = matrices(executions, current)
        assert order == keys
        for name in REPRESENTATIONS:
            assert np.isfinite(features[name]).all()
            np.testing.assert_array_equal(features[name][~affected], original[name][~affected])
        # Vrijeme i FDW priliv se ne vrednuju na lokalnom klasteru.
        # Zajednička funkcija auroc prima i tu neizmijenjenu arhivsku osnovicu.
        result[case] = dict(features, vrijeme=original["vrijeme"])
    for first, second in CONTRASTS.values():
        for name in REPRESENTATIONS:
            col = 3 if name == "omjeri" else 4
            a, b = result[first][name], result[second][name]
            np.testing.assert_array_equal(np.delete(a, col, axis=1), np.delete(b, col, axis=1))
            assert np.all(a[:, col] >= b[:, col])
    for name in REPRESENTATIONS:
        col = 3 if name == "omjeri" else 4
        np.testing.assert_array_equal(
            np.delete(result["samo_Tc_sa"][name], col, axis=1),
            np.delete(original[name], col, axis=1))
    return result


def summarize(h, scale, scores, counts, summary, details):
    metrics = ("omjeri", "log", "omjeri-log", "sirovi") if h == "H1" else ("FCM", "KM", "FCM-KM")
    # Razlike se formiraju unutar SQL familije, prije usrednjavanja.
    for case, (first, second) in CONTRASTS.items():
        scores[case] = {
            f: {m: scores[first][f][m] - scores[second][f][m] for m in metrics}
            for f in counts}
    for case, rows in scores.items():
        assert set(rows) == set(counts)
        for metric in metrics:
            group = {f: rows[f][metric] for f in sorted(rows)}
            ci = core.block_bootstrap_ci(group)
            key = dict(provjera=h, skala=scale, obracun=case, mjera=metric)
            summary.append(dict(**key, putanje=sum(counts.values()), familije=len(group),
                                prosjek=ci["mean"], donja=ci["ci_lo"], gornja=ci["ci_hi"]))
            details.extend(dict(**key, familija=f, putanje=counts[f], vrijednost=value)
                           for f, value in group.items())


def calculate(out):
    f, x, y, missing, pairs = test.load_data()
    cases = variants(x, missing, HERE)
    keep = np.ones(len(f), dtype=bool)
    summary, details = [], []
    for scale in test.SCALES:
        h1, h2 = {}, {}
        for case, features in cases.items():
            h1[case], n1 = test.auroc(f, features, pairs, keep, keep, scale)
            h2[case], n2 = test.mixed_scores(f, features["omjeri"], y, keep, keep, scale)
            assert (len(n1), sum(n1.values()), len(n2), sum(n2.values())) == (15, 661, 11, 201)
            print(scale, case, flush=True)
        summarize("H1", scale, h1, n1, summary, details)
        summarize("H2", scale, h2, n2, summary, details)
    test.save(out, "ocjene.csv", summary)
    test.save(out, "familije.csv", details)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Pokrenite bez opcije -O.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("izlaz", type=Path, help="Novi direktorij za ocjene.csv i familije.csv")
    args = parser.parse_args()
    args.izlaz.mkdir(exist_ok=False, parents=True)
    calculate(args.izlaz)
