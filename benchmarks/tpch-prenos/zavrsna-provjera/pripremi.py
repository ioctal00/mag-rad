"""Iz zapisa kampanje napravi tabelu obuhvata i provjeri objašnjenje razlike MSE."""

import argparse
import csv
import hashlib
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PRIMARY = ROOT / "dokazi/09-tpch-prenos"
NETWORK = ROOT / "dokazi/10-tpch-mreza"
sys.path.insert(0, str(ROOT / "dokazi/08-revizija"))
from h2 import PODUZORCI, core, razvojni_podaci


def rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def by_question(records, field):
    groups = defaultdict(list)
    for record in records:
        groups[int(record[field])].append(record)
    return groups


def outcome(run):
    if run["status"] == "not_submitted":
        return "preskočen"
    if run["sql_status"] == "timed_out":
        return "rok"
    if run["sql_status"] == "failed":
        return "greška SQL-a"
    correct = run.get("sql_equivalent", run.get("result_semantic_ok"))
    if run["sql_status"] == "complete" and correct == "True":
        return "potpun" if run["accepted"] == "True" else "nepotpun"
    raise ValueError(f"Neprepoznat ishod u zapisu {run['step']}")


def panel_status(runs):
    if not runs:
        return "izostavljen"
    first, second = sorted(runs, key=lambda r: int(r["rep"]))
    a, b = outcome(first), outcome(second)
    if a == b:
        return a
    if (a, b) == ("greška SQL-a", "preskočen"):
        return "pad u prvom"
    raise ValueError(f"Različiti ishodi za {first['step']} i {second['step']}")


def coverage():
    primary = by_question((r for r in rows(PRIMARY / "runs.csv") if r["phase"] == "main"), "q")
    network = by_question(rows(NETWORK / "izvrsenja.csv"), "q")
    pairs = by_question(rows(PRIMARY / "pairs.csv"), "question")
    extra = by_question(rows(NETWORK / "spori-parovi.csv"), "question")
    crashes = {r["question"] for r in json.loads((PRIMARY / "incidents.json").read_text())
               if r["reason"] == "backend_signal_11_in_instrumentation"}
    manifest = json.loads((HERE.parent / "provjera-ispravke-fdw.json").read_text())
    fixes = {r["question"]: r for r in manifest["original_scale"]["result_checks"]}
    assert set(primary) == set(range(1, 23))
    assert set(fixes) == crashes == set(primary) - set(network)
    table = []
    for q in sorted(primary):
        status = panel_status(primary[q])
        accepted = [r for r in pairs[q] if r["accepted"] == "True"]
        omitted = [r for r in pairs[q] if r["accepted"] == "False"]
        assert all(r["reason"] == "profile_undefined_zero_denominator" for r in omitted)
        assert bool(accepted) == (status == "potpun")
        assert (status == "pad u prvom") == (q in crashes)
        net = network[q]
        limits = {r["timeout"] for r in net}
        if net and len(limits) != 1:
            raise ValueError(f"Različiti mrežni rokovi za Q{q}")
        fix = fixes.get(q)
        after = ""
        if fix:
            if fix["sql_status"] == "timed_out":
                after = "rok"
            elif fix["result_matches"]:
                after = "potpun" if fix["complete_trace"] else "nepotpun"
            else:
                raise ValueError(f"Neprepoznat ishod provjere popravke Q{q}")
        table.append(dict(
            pitanje=f"Q{q}", primarni=status, kandidati=len(pairs[q]) if pairs[q] else None,
            prihvaceni=len(accepted) if pairs[q] else None,
            bez_aktivne=sum(r["signatures"] == "0000" for r in accepted) if pairs[q] else None,
            izostavljeni=len(omitted) if pairs[q] else None, mrezni=panel_status(net),
            rok_mrezni_s=next(iter(limits), None),
            novi_parovi=sum(r["accepted"] == "True" for r in extra[q]) if extra[q] else None,
            kontrola_nakon_popravke_sf1=after,
        ))
    return table


def diagnostic(out):
    pairs = [r for r in rows(PRIMARY / "pairs.csv") if r["accepted"] == "True"]
    by_q = by_question(pairs, "question")
    errors = by_question(rows(PRIMARY / "mse.csv"), "question")
    name = "regional_agg_present"
    metrics = list(core.CORE_TARGETS)
    delta = {}
    for q, records in errors.items():
        models = {model: {int(r["seed"]): r for r in records if r["model"] == model}
                  for model in ("prirodni", "balansirani")}
        assert all(set(sample) == set(PODUZORCI) for sample in models.values())
        delta[q] = {k: mean(float(models["balansirani"][s][k]) - float(models["prirodni"][s][k])
                            for s in PODUZORCI) for k in metrics}
    assert set(delta) == set(by_q)
    effects = {r["metric"]: float(r["difference"]) for r in rows(PRIMARY / "effects.csv")
               if r["subset"] == "all"}
    assert all(math.isclose(mean(d[k] for d in delta.values()), effects[k]) for k in metrics)
    assert math.isclose(mean(effects[k] for k in metrics), effects["MSE"])
    with (out / "agregacija-po-pitanju.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["pitanje", "parovi", "s_agregacijom", "razlika_mse_agregacija"])
        for q in sorted(by_q):
            positives = sum(r["signatures"][metrics.index(name)] == "1" for r in by_q[q])
            writer.writerow([f"Q{q}", len(by_q[q]), positives, f"{delta[q][name]:.9f}"])

    _, targets, _ = razvojni_podaci()
    aggregate = targets[:, metrics.index(name)].astype(int)
    spill = targets[:, metrics.index("regional_spill_present")]
    strata = [np.flatnonzero(spill == bit) for bit in (0, 1)]
    per_stratum = min(map(len, strata))
    frozen = json.loads((PRIMARY / "modeli.json").read_text())
    hashes = {(r["seed"], r["uzorak"]): r["ix_sha"] for r in frozen}
    assert len(hashes) == len(frozen) == 2 * len(PODUZORCI)
    print("Razvoj, agregacija uz odsutan i prisutan upis koordinatora:",
          [(int(aggregate[ix].sum()), len(ix)) for ix in strata])
    for seed in PODUZORCI:
        rng = np.random.default_rng([seed, 1])
        natural = np.random.default_rng([seed, 0]).choice(len(spill), 2 * per_stratum, replace=False)
        balanced = np.concatenate([rng.choice(ix, per_stratum, replace=False) for ix in strata])
        for model, ix in [("prirodni", natural), ("balansirani", balanced)]:
            digest = hashlib.sha256(np.sort(ix).astype("<i8").tobytes()).hexdigest()
            assert digest == hashes[seed, model]
        print(f"Sjeme {seed}, agregacija u {len(natural)} odabira po modelu:",
              int(aggregate[natural].sum()), int(aggregate[balanced].sum()))


def render(table, out):
    with (out / "obuhvat.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=table[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(table)
    lines = []
    for r in table:
        cols = [r["pitanje"], r["primarni"], r["prihvaceni"], r["bez_aktivne"], r["izostavljeni"],
                r["mrezni"], r["rok_mrezni_s"]]
        lines.append(" & ".join("--" if v is None else str(v) for v in cols) + r" \\")
    template = (HERE / "tabela.in.tex").read_text(encoding="utf-8")
    totals = [sum(r[key] for r in table if r[key] is not None)
              for key in ("prihvaceni", "bez_aktivne", "izostavljeni")]
    values = " & ".join(r"\textbf{" + str(total) + "}" for total in totals)
    assert template.count("% REDOVI") == template.count("BROJEVI_UKUPNO") == 1
    tex = template.replace("% REDOVI", "\n".join(lines)).replace("BROJEVI_UKUPNO", values)
    (out / "obuhvat.tex").write_text(tex, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="Direktorij za tri izlazne datoteke")
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    render(coverage(), args.out)
    diagnostic(args.out)
