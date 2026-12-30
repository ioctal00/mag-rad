"""Dopunske provjere iz razvojnih epizoda. Za H1 se porede putanje, za H2 cijeli upiti."""
import argparse
from collections import Counter, defaultdict
from math import log1p
from pathlib import Path
from statistics import median

from ponovi import HERE, ROOT, SCALES, auroc, core, load_data, mixed_scores, np, read, save


def unlogged_ratios(records, paths):
    """Zadržati iste parove i skaliranje. Izostaviti logaritam na šest koordinata."""
    families, matrices, _, _, pairs = load_data()
    states = [p for p in core.aggregate_state_paths(records, paths)
              if p["campaign_id"] in core.D1_DEV_CAMPAIGNS
              and core.extract_feature_vector(p, "P_core_8D") is not None]
    fields = ("DRF", "Tw_over_W", "Tw_max_over_W", "Tc_over_W", "ISF_W",
              "fdw_visit_cap", "fdw_local_rej", "D_rep_over_W")
    values = np.array([[p[k] for k in fields] for p in states])
    log_cols = [0, 1, 2, 3, 5, 7]
    transformed = values.copy()
    transformed[:, log_cols] = np.log1p(values[:, log_cols])
    np.testing.assert_allclose(transformed, matrices["omjeri"], rtol=1e-12)
    matrices["bez_log"] = values
    all_paths = np.ones(len(states), dtype=bool)
    for scale, expected in (("median_iqr", (81.8, 33.0)), ("zscore", (93.5, 46.8))):
        scores, counts = auroc(families, matrices, pairs, all_paths, all_paths, scale)
        assert len(counts) == 15 and sum(counts.values()) == 661
        means = tuple(round(100 * np.mean([s[k] for s in scores.values()]), 1)
                      for k in ("bez_log", "sirovi"))
        assert means == expected, (scale, means)
        wins = sum(s["bez_log"] > s["sirovi"] for s in scores.values())
        assert wins == {"median_iqr": 15, "zscore": 14}[scale]
        print(scale, "AUROC (%) bez logaritma, omjeri i brojači:", *means, "prednost u familija:", wins)


def compare_branches(records, paths):
    """Svako ponavljanje ima tri izvedbe s istim odgovorom na isti upit."""
    runs = [r for r in records if r["campaign_id"] == "h1_physical"]
    paths = [r for r in paths if r["campaign_id"] == "h1_physical"]
    states = core.aggregate_state_paths(runs, paths)
    index = [r for r in read(ROOT / "dokazi/03-h1-pokazatelji/h1-physical-transfer-v2/TRACE_INDEX.csv")
             if r["run"] == "main-attempt-02" and r["warmup"] == "False"]
    by_hash = {r["trace_sha256"]: r for r in index}
    assert len(index) == len(by_hash) == len(runs) == 108
    assert len(states) == 72 and len(paths) == 216
    measured, by_state = defaultdict(dict), defaultdict(dict)
    for p in paths:
        assert p["region"] in {"eu", "us"} and p["task_closure_ok"] == "true"
        assert p["p_core_8d_status"] == "observed" and int(p["branches_in_same_region"]) == 1
        measured[p["trace_sha256"]][p["region"]] = p
    for p in states:
        by_state[p["state_id"]][p["region"]] = core.extract_feature_vector(p, "P_core_8D")
    groups = defaultdict(dict)
    for r in runs:
        q = by_hash[r["trace_sha256"]]
        assert r["state_id"] == q["state_id"] and len(r["result_sha256"]) == 64
        assert r["result_sha256"] == q["result_sha256"]
        key = (q["question"], int(q["volume"]), int(q["repetition"]))
        assert q["arm"] not in groups[key] and len(measured[r["trace_sha256"]]) == 2
        assert r["regional_work_mem_kb"] == r["worker_work_mem_kb"] == "64"
        assert r["gac_work_mem_kb"] == ("64" if q["arm"] == "gac_low" else "65536")
        groups[key][q["arm"]] = r
    assert len(groups) == 36
    # Koristiti izvorna cjelobrojna očitanja prije dijeljenja i zaokruživanja.
    inputs = ("W", "R_g", "T_w_bytes", "T_w_max_worker_bytes", "T_c_bytes", "W_spread_abs",
              "W_isf_denom_abs", "C", "K_times_S", "R_f", "D_rep_bytes")
    block = defaultdict(list)
    for (question, volume, rep), arms in sorted(groups.items()):
        assert len(arms) == 3 and len({r["result_sha256"] for r in arms.values()}) == 1
        lo, hi, push = (arms[a] for a in ("gac_low", "gac_high", "regional"))
        assert int(lo["gac_temp_bytes"]) > 0 and int(hi["gac_temp_bytes"]) == 0
        assert lo["gac_spill_present"] == "true" and hi["gac_spill_present"] == "false"
        assert by_state[lo["state_id"]] == by_state[hi["state_id"]]
        for region in ("eu", "us"):
            a, b, c = (measured[r["trace_sha256"]][region] for r in (lo, hi, push))
            assert a["regional_agg_present"] == b["regional_agg_present"] == "false"
            assert c["regional_agg_present"] == "true"
            assert all(int(a[k]) == int(b[k]) for k in inputs), (question, volume, region, rep)
            assert int(b["W"]) * int(c["R_g"]) < int(c["W"]) * int(b["R_g"])
            assert by_state[push["state_id"]][region] != by_state[hi["state_id"]][region]
        block[question, volume].append(int(lo["gac_temp_bytes"]))
    assert len(block) == 12 and all(len(r) == 3 for r in block.values())
    for (q, volume), sizes in block.items():
        print(q, volume, median(sizes), "B na GAC-u prije, 0 B poslije.")
    print("Pitanja × obimi:", len(block), "Uparene trojke:", len(groups))


def episodes(executions, paths):
    """Isti razvojni inventar i redoslijed grana kao u regionalnoj provjeri."""
    runs = defaultdict(list)
    path_map = defaultdict(list)
    per_state = defaultdict(list)
    dev = [r for r in executions if r["campaign_id"] in core.D1_DEV_CAMPAIGNS]
    branches = [r for r in paths if r["campaign_id"] in core.D1_DEV_CAMPAIGNS]
    for r in dev:
        runs[r["campaign_id"], r["state_id"]].append(r)
    for p in branches:
        path_map[p["execution_id"]].append(p)
    for row in core.aggregate_state_paths(dev, branches):
        per_state[row["campaign_id"], row["state_id"]].append(row)
    assert len(runs) == 572 and len(per_state) == 570
    assert len(dev) == 1216 and len(branches) == 2512
    missing = {(r["trace_sha256"], r["path_id"]) for r in read(HERE / "planovi.csv")
               if int(r["zasebni_planovi"]) < int(r["zadaci"])}
    seen = set()
    # Kontrola uticaja obuhvata T_c. Ostale koordinate ostaju iz izvornih snimaka.
    replacement = {(r["kampanja"], r["stanje"], r["region"]): r
                   for r in read(HERE / "lokalni-planovi/putanje.csv")}
    used = set()
    cases, excluded = [], Counter()
    gac_and_coord = 0
    for key, repeats in sorted(runs.items()):
        group = per_state[key]
        assert all(len(path_map[r["execution_id"]]) == len(group) == int(r["path_count"])
                   for r in repeats)
        if not group:
            excluded["bez putanja"] += 1
            continue
        if group[0]["_G_sum_8D"] is None:
            assert len(group) == 1 and group[0]["W"] == group[0]["C"] == group[0]["R_g"] == 0
            excluded["nulti nazivnik"] += 1
            continue
        families = {r["semantic_sql_family"] for r in repeats + group}
        family, = families
        assert all(r["trace_complete"] == r["trace_valid"] == "true" for r in repeats)
        assert all(p["_G_mean_8D"] is not None and p["n_reps"] == len(repeats) for p in group)
        observed, gaps = [], set()
        for r in repeats:
            paths_in_run = path_map[r["execution_id"]]
            for p in paths_in_run:
                assert all(p[bit] in {"true", "false"} for bit in core.CORE_TARGETS)
                if (r["trace_sha256"], p["path_id"]) in missing:
                    gaps.add((r["trace_sha256"], p["path_id"]))
                    assert int(p["T_c_bytes"]) > 0
            bits = [int(any(p[bit] == "true" for p in paths_in_run)) for bit in core.CORE_TARGETS]
            assert (int(r["gac_temp_bytes"]) > 0) == (r["gac_spill_present"] == "true")
            observed.append(bits + [int(r["gac_spill_present"] == "true")])
        seen.update(gaps)
        # Mehanizmi mogu biti na različitim granama. Provjera zajedničkog izvršenja.
        labels = [max(p[bit] for p in group) for bit in core.CORE_TARGETS]
        labels.append(int(2 * sum(a[-1] for a in observed) >= len(repeats)))
        assert labels in observed, (key, labels, observed)
        assert labels == [int(2 * sum(col) >= len(repeats)) for col in zip(*observed)]
        received = sum(p["R_g"] for p in group)
        assert received > 0
        extra = log1p(median(int(r["gac_temp_bytes"]) for r in repeats) / received)
        if sum(labels) >= 2 and not any(p["is_mixed_core"] for p in group):
            assert labels == [0, 0, 0, 1, 1] and all(bits == labels for bits in observed)
            gac_and_coord += 1
        raw = group[0]["_G_sum_8D"]
        tc = []
        for p in group:
            k = (*key, p["region"])
            if k in replacement:
                assert len(group) == len({b["region"] for b in group})
                used.add(k)
                change = replacement[k]
                assert float(change["arhiva"]) * 8192 == p["T_c_bytes"]
                tc.append([float(change[col]) * 8192 for col in ("bez_zadataka", "sa_zadacima")])
            else:
                tc.append([p["T_c_bytes"]] * 2)
        w = sum(p["W"] for p in group)
        alternative = [log1p(sum(column) / w) for column in zip(*tc)]
        assert bool(gaps) == (alternative[1] > alternative[0])
        cases.append((family, raw, group[0]["_G_mean_8D"], extra, labels, bool(gaps), alternative))
    assert len(used) == len(replacement) == 86 and gac_and_coord == 140
    print("Mješovite epizode bez ijedne mješovite putanje:", gac_and_coord)
    assert seen == missing and excluded == {"bez putanja": 2, "nulti nazivnik": 4}
    return cases


def train(cases):
    families, raw, means, extra, y, missing, tc = map(np.array, zip(*cases))
    assert len(cases) == 566 and len(set(families)) == 20
    all_rows = np.ones(len(cases), dtype=bool)
    # Ni varijanta bez devete koordinate ne mijenja pet pitanja ni redove za ocjenu.
    full = np.column_stack([raw, extra])
    variants = [
        ("zbir+GAC", full, all_rows),
        ("prosjek+GAC", np.column_stack([means, extra]), all_rows),
        ("zbir", raw, all_rows),
        ("zbir+GAC potpuni", full, ~missing),
    ]
    for index, source in enumerate(("bez_zadataka", "sa_zadacima")):
        test = full.copy()
        test[:, 3] = tc[:, index]
        np.testing.assert_array_equal(test[~missing], full[~missing])
        variants.append(("zamjena_Tc_" + source, test, all_rows))
    assert missing.sum() == 48 and not y[~missing, 1].any()
    assert np.array_equal(full[:, [7, 1, 3, 8]] > 0, y[:, 1:])
    for name, matrix, select in variants:
        assert np.isfinite(matrix).all()
        for scale in SCALES:
            by, counts = mixed_scores(families, matrix, y.astype(float), select, select, scale)
            assert len(counts) == 15 and sum(counts.values()) == (255 if select.all() else 207)
            changes = {family: row["FCM-KM"] for family, row in by.items()}
            ci = core.block_bootstrap_ci(changes)
            km, fc = (np.mean([row[m] for row in by.values()]) for m in ("KM", "FCM"))
            print(name, scale, select.sum(), sum(counts.values()), len(counts),
                  f"KM {km:.7f}, FCM {fc:.7f}, razlika {ci['mean']:+.7f}",
                  f"[{ci['ci_lo']:+.7f}, {ci['ci_hi']:+.7f}]", flush=True)
            for f, row in by.items():
                keys = ("KM", "FCM", "FCM-KM", "KM_K2", "FCM_K2", "KM_K4", "FCM_K4", "KM_K6", "FCM_K6")
                yield dict(prikaz=name, skala=scale, familija=f, mjesovite=counts[f],
                           **{k: row[k] for k in keys})


def main():
    if not __debug__:
        raise SystemExit("Provjere pokrenite bez opcije -O.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--izlaz", type=Path, help="Novi direktorij za rezultat umjesto poređenja sa sačuvanim CSV-om.")
    args = parser.parse_args()
    runs, paths, _ = core.load_inventory(historical=True)
    unlogged_ratios(runs, paths)
    compare_branches(runs, paths)
    cases = episodes(runs, paths)
    if args.izlaz:
        args.izlaz.mkdir(exist_ok=False)
    rows = list(train(cases))
    if args.izlaz:
        save(args.izlaz, "epizode.csv", rows)
    else:
        for got, expected in zip(rows, read(HERE / "epizode.csv"), strict=True):
            assert got.keys() == expected.keys()
            for key, val in got.items():
                if isinstance(val, float):
                    assert abs(val - float(expected[key])) < 2e-9, (key, got)
                else:
                    assert str(val) == expected[key], (key, got)
        print("Ponovljeni obračun odgovara svim redovima datoteke epizode.csv.")


if __name__ == "__main__":
    main()
