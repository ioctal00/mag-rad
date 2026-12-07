"""Provjera diff presjeka, H4, rekonstrukcije i arhivskog panela troška."""
import argparse
import csv
import json
from collections import Counter
from pathlib import Path
from statistics import median

from h1 import write

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BASE = ROOT/"dokazi/01-tehnicka-validacija/overhead-panel-v2"


def read(path):
    with path.open() as f:
        return list(csv.DictReader(f))


def archived_cost(out):
    raw, summaries, backgrounds = [], [], []
    for panel in ("sql-panel","gac-pgbench-confirm"):
        directory = BASE/panel
        rs = json.loads((directory/"records.json").read_text())
        arms = {}
        for r in rs:
            if r["warmup"]:
                continue
            key = (r["query"],r["rep"],r["arm"])
            if key in arms:
                raise ValueError(key)
            arms[key] = r
        for query in sorted({k[0] for k in arms}):
            pairs = []
            for idx in sorted({k[1] for k in arms if k[0]==query}):
                direct, traced = (arms[query,idx,a] for a in ("idle", "full"))
                if direct["result_sha256"]!=traced["result_sha256"] or not direct["result_sha256"]:
                    raise ValueError((query,idx))
                a,b = direct["sql_duration_ms"],traced["sql_duration_ms"]
                pairs.append((a,b))
                raw.append(dict(panel=panel,SQL=query,par=idx+1,idle_ms=a,full_ms=b,
                                razlika_ms=b-a,promjena_posto=100*(b/a-1)))
            deltas = [100*(b/a-1) for a,b in pairs]
            summaries.append(dict(panel=panel,SQL=query,n=len(pairs),medijan_para_posto=median(deltas),
                                  pozitivno=sum(x>0 for x in deltas),min_posto=min(deltas),max_posto=max(deltas),
                                  omjer_odvojenih_medijana_posto=100*(median(b for _,b in pairs)/median(a for a,_ in pairs)-1)))
        b = json.loads((directory/"summary.json").read_text())["pgbench"]
        if len(b["IL"])!=len(b["FL"]):
            raise ValueError(panel)
        for rep,(a,f) in enumerate(zip(b["IL"],b["FL"]),1):
            backgrounds.append(dict(panel=panel,ponavljanje=rep,broj_FG_idle=a["fg_count"],broj_FG_full=f["fg_count"],
                                    TPS_idle=a["tps"],TPS_full=f["tps"],p95_idle=a["p95_ms"],p95_full=f["p95_ms"]))
    write(out/"trosak-arhivski-parovi.csv",raw)
    write(out/"trosak-arhivski-sazetak.csv",summaries)
    write(out/"trosak-arhivska-konkurencija.csv",backgrounds)


def h4(out):
    rows = read(HERE/"ulazi/h4-batchevi.csv")
    source = ROOT/"dokazi/02-h4-kompaktan-izlaz/h4-existing-evidence-v1/results/capture-measurements.csv"
    captures = {r["capture_id"]:r for r in read(source)}
    paths = read(ROOT/"dokazi/06-reprezentacije-v1/inventar/path_inventory.csv")
    results = []
    for pair, state, rep in sorted({(r["par"],r["stanje"],r["ponavljanje"]) for r in rows}):
        ref = captures[f"{state}:r{int(rep):02d}"]
        parts = Counter()
        for row in rows:
            if (row["stanje"],row["ponavljanje"]) != (state,rep):
                continue
            src, dst = row["izvor"],row["odrediste"]
            if "-worker-" not in src or not ("-worker-" in dst or "-coord-" in dst):
                raise ValueError((src,dst))
            kind = "lokalno" if src==dst else ("drugi_worker" if "-worker-" in dst else "koordinator")
            parts[kind] += int(row["materijalizovani_B"])
        inv = [r for r in paths if r["campaign_id"]=="corpus" and r["state_id"]==state and r["repetition_id"]==rep]
        total, remote = sum(parts.values()),parts["drugi_worker"]+parts["koordinator"]
        if total!=int(float(ref["repartition_bytes"])) or remote!=sum(int(r["D_remote_bytes"] or 0) for r in inv):
            raise ValueError((pair,rep))
        results.append(dict(par=pair,ponavljanje=rep,FDW_B=int(float(ref["boundary_bytes"])),FDW_redovi=int(float(ref["boundary_rows"])),
                            zavrsni_redovi=int(float(ref["final_rows"])),svi_materijalizovani_B=total,
                            na_istom_workeru_B=parts["lokalno"],drugom_workeru_B=parts["drugi_worker"],
                            koordinatoru_B=parts["koordinator"],sve_drugom_cvoru_B=remote))
    write(out/"h4-pet-spajanja.csv",results)


def diff_and_reconstruction(out):
    comparisons=read(HERE/"ulazi/diff-126.csv")
    count=Counter()
    for r in comparisons:
        field=r["repeat_supported_physical_changes"]
        count["pozitivan" if field and int(field)>0 else "nula" if field=="0" else "nedostaje"]+=1
    new=read(HERE/"ulazi/rekonstrukcije-50.csv")
    reference={r["sha256"]:r for r in read(BASE/"offline-50-bundles.csv")}
    if len(new)!=len(reference) or {r["sha256"] for r in new}!=reference.keys():
        raise ValueError("Panel ulaznih tragova se razlikuje")
    good = sum(all(r[k] == reference[r["sha256"]][k] for k in ("account_sha256","account_schema","trace_schema","python"))
               for r in new)
    if good!=50:
        raise ValueError("Rekonstrukcija odstupa od referentnog obračuna")
    summary = dict(usporedbe=len(comparisons),navedena_promjena=sum(bool(r["changed_domains"]) for r in comparisons),
                   status_rezultata=dict(Counter(r["result_check_status"] for r in comparisons)),
                   ponovljiva_fizicka_promjena=dict(count),isti_obracun_i_sheme=good)
    (out/"tehnicka-provjera.json").write_text(json.dumps(summary,indent=2)+"\n")


if __name__ == "__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out",type=Path,default=HERE/"rezultati")
    out=cli.parse_args().out
    archived_cost(out)
    h4(out)
    diff_and_reconstruction(out)
