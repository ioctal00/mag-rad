"""Provjera ulaznih uslova i obračun intervala iz završenih uparenih blokova."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path

import numpy as np

from pokreni import BLOCKS, ROOT, SCENARIOS, SEED, schedule, sha, validate_snapshot


def read(path):
    return json.loads(path.read_text())


def write(path, rows):
    with path.open("w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def result(source, dest):
    meta=read(source/"identitet.json")
    for filename,expected in meta["files"].items():
        if sha(ROOT/filename)!=expected:
            raise ValueError(f"Promijenjen ulaz ili postupak iz kampanje: {filename}")
    baseline=ROOT/"dokazi/01-tehnicka-validacija/overhead-panel-v2/sql-panel"
    nodes=read(baseline/"preflight.json")["nodes"]
    pre, post = (read(source/name) for name in ("pocetno.json","zavrsno.json"))
    validate_snapshot(pre,nodes)
    validate_snapshot(post,nodes)
    if any(pre[n]["gucs"]!=post[n]["gucs"] or pre[n]["qdisc"]!=post[n]["qdisc"] for n in nodes):
        raise ValueError("Promjena postavki između početka i završetka")
    refs={r["query"]:(r["result_sha256"],r["result_row_count"]) for r in read(baseline/"records.json")}
    scheduled=read(source/"raspored.json")
    records=[json.loads(line) for line in (source/"izvrsenja.jsonl").read_text().splitlines()]
    if scheduled!=schedule() or [{k:r[k] for k in ("block","scenario","arm")} for r in records]!=scheduled:
        raise ValueError("Ostvareni redoslijed odstupa od unaprijed utvrđenog")
    labels=set()
    for r in records:
        if r["label"] in labels:
            raise ValueError(r["label"])
        labels.add(r["label"])
        if (r["result_sha256"],r["result_row_count"]) != refs["gac_finalize" if r["scenario"]=="gac" else "fdw_flow"]:
            raise ValueError("SQL rezultat odstupa")
        if not np.isclose(r["duration_ms"],1000*(r["finished_at_unix"]-r["started_at_unix"]),atol=.1):
            raise ValueError("Granice vremena SQL-a odstupaju")
        if r["arm"]=="full":
            if r["queue_loss"] or r["capture_quality"]!="complete" or r["queue_records"]!=len(nodes) or len(r["bundle_sha256"])!=64:
                raise ValueError("Nepotpun snimak")
        if r["scenario"]=="fdw_pgbench":
            b=r["background"]
            if not (b["clients"]==4 and b["window_seconds"]==30 and b["failed"]==0 and b["transactions"]>0 and
                    b["start_unix"]<=r["started_at_unix"]<r["finished_at_unix"]<=b["end_unix"]):
                raise ValueError("Nejednak pozadinski uslov")
    output,summaries=[],[]
    for scenario in SCENARIOS:
        block_rows=[]
        for block in range(1,BLOCKS+1):
            pair=[r for r in records if r["block"]==block and r["scenario"]==scenario]
            arms={r["arm"]:r for r in pair}
            a,b=arms["idle"],arms["full"]
            row=dict(scenarij=scenario,blok=block,prvi=pair[0]["arm"],idle_ms=a["duration_ms"],full_ms=b["duration_ms"],
                     razlika_ms=b["duration_ms"]-a["duration_ms"],SQL_posto=100*(b["duration_ms"]/a["duration_ms"]-1),
                     full_do_traga_ms=b["e2e_ms"],TPS_idle="",TPS_full="",TPS_posto="",p95_idle_ms="",
                     p95_full_ms="",p95_posto="",transakcije_idle="",transakcije_full="")
            if scenario=="fdw_pgbench":
                x,y=a["background"],b["background"]
                row.update(TPS_idle=x["tps"],TPS_full=y["tps"],TPS_posto=100*(y["tps"]/x["tps"]-1),
                           p95_idle_ms=x["p95_ms"],p95_full_ms=y["p95_ms"],p95_posto=100*(y["p95_ms"]/x["p95_ms"]-1),
                           transakcije_idle=x["transactions"],transakcije_full=y["transactions"])
            block_rows.append(row)
        if Counter(r["prvi"] for r in block_rows)!={"idle":6,"full":6}:
            raise ValueError("Neuravnotežen redoslijed")
        output.extend(block_rows)
        draws=np.random.default_rng(SEED).integers(BLOCKS,size=(10000,BLOCKS))
        for measure in ("SQL_posto","razlika_ms","full_do_traga_ms","TPS_posto","p95_posto"):
            if block_rows[0][measure]=="":
                continue
            values=np.array([r[measure] for r in block_rows])
            low,high=np.quantile(np.median(values[draws],axis=1),[.025,.975])
            summaries.append(dict(scenarij=scenario,mjera=measure,parova=len(values),medijan=np.median(values),
                                  donja_95=low,gornja_95=high,minimum=values.min(),maksimum=values.max(),
                                  pozitivno=int(np.sum(values>0)),
                                  medijan_idle_prvi=np.median([r[measure] for r in block_rows if r['prvi']=='idle']),
                                  medijan_full_prvi=np.median([r[measure] for r in block_rows if r['prvi']=='full'])))
    write(dest/"trosak-novi-parovi.csv",output)
    write(dest/"trosak-novi-sazetak.csv",summaries)


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("izvor",type=Path)
    p.add_argument("--out",type=Path,required=True)
    args=p.parse_args()
    result(args.izvor,args.out)
