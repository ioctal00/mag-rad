"""Obnovi veze planova i particija iz sačuvanih tragova sintetičkog ogleda."""
import argparse
import csv
import gzip
import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parents[1] / "citracer/src"))
from citracer.analysis.repartition import replay_repartition_tasks


def provjeri(uslov, opis):
    if not uslov:
        raise ValueError(opis)


def particije(trag, direktorij):
    put = direktorij / trag["seq"].zfill(3) / "trace-document.json.gz"
    raw = gzip.decompress(put.read_bytes())
    provjeri(hashlib.sha256(raw).hexdigest() == trag["trace_json_sha256"], put)
    doc = json.loads(raw)
    validacija = doc["validation"]
    graf, tok = doc["operator_execution_graph"], doc["intermediate_result_graph"]
    provjeri(validacija["valid"] and validacija["incomplete_layers"] == ["actual_worker_plans"]
             and not graf["issues"] and not tok["issues"], put)
    provjeri(doc["capture_context"]["instrumentation"]["capture_quality"]["status"] == "complete", put)
    veze = replay_repartition_tasks(graf)
    provjeri(len(veze) == 2 and {v["region"] for v in veze.values()} == {"eu", "us"}, put)
    cvor = {n["id"]: n["attributes"] for n in graf["nodes"]}
    vrste = {n["id"]: n["kind"] for n in graf["nodes"]}
    operatori = set()
    for i, vrsta in vrste.items():
        if vrsta.endswith("_operator"):
            p = cvor[i]["properties"]
            provjeri(p["Actual Loops"] > 0, (put, i))
            operatori.add(vrsta + ":" + p["Node Type"])
    planovi = {e["source"]: cvor[e["target"]]["properties"]
               for e in graf["edges"] if e["relation"] == "actual_worker_plan"}
    radni = {i for i, vrsta in vrste.items() if vrsta == "worker_execution"}
    obuhvat = set()
    for vlasnik, v in sorted(veze.items(), key=lambda x: x[1]["region"]):
        region = v["region"]
        kljuc = (put, region)
        citanja = v["resolved"]
        provjeri(not v["issues"] and not v["unresolved"] and len(citanja) == v["expected"], kljuc)
        provjeri(len(v["map_candidates"]) == v["expected_maps"], kljuc)
        # Zasebni lokalni zadatak završnog sabiranja nije zadatak spajanja.
        lokalni, = v["other_local"]
        deklaracija, = (e["target"] for e in graf["edges"]
                        if e["source"] == vlasnik and e["relation"] == "coordinator_local_execution")
        provjeri(cvor[deklaracija]["source_text_sha256"] == cvor[lokalni]["source_text_sha256"], kljuc)
        # Svaki skenira po jedan shard. Za svaku izlaznu particiju mora
        # postojati po jedan fragment iz svakog izvornog zadatka.
        izvori = Counter()
        shardovi = set()
        redovi = 0
        for i in v["map_candidates"]:
            a = cvor[i]
            relacija, = a["physical_relations"]
            plan = planovi[i]
            provjeri(plan["Node Type"] == "Seq Scan" and plan["Actual Loops"] == 1
                     and plan["Schema"] + "." + plan["Relation Name"] == relacija, kljuc)
            redovi += plan["Actual Rows"]
            shardovi.add(relacija)
            tabela = relacija.split(".")[-1].rsplit("_", 1)[0]
            izvori[tabela, a["worker_host"], a["worker_pid"]] += 1
        provjeri(len(shardovi) == v["expected_maps"], kljuc)
        zapisi = defaultdict(list)
        for n in tok["nodes"]:
            a = n["attributes"]
            if a.get("region") == region:
                zapisi[n["kind"]].append(a)
        proizvedeni = Counter()
        po_particiji = defaultdict(Counter)
        for a in zapisi["produced_fragment"]:
            proizvedeni[a["result_id"]] += 1
            po_particiji[a["destination_partition_id"]][
                a["join_input_name"], a["source_node_id"], a["source_backend_pid"]
            ] += 1
        provjeri(len(po_particiji) == v["expected"]
                 and all(broj == izvori for broj in po_particiji.values()), kljuc)
        procitani = Counter()
        ulazi = defaultdict(set)
        for a in zapisi["consumer_read"]:
            i = a["consumer_execution_node_id"]
            posao = a["result_set_id"].removeprefix("repartition_")
            particija = str(a["destination_partition_id"])
            provjeri(i in citanja and citanja[i].split(":")[1] == particija, kljuc)
            ulazi[i].add(posao)
            procitani.update(a["result_ids"])
        provjeri(proizvedeni == procitani and all(n == 1 for n in procitani.values()), kljuc)
        provjeri(all(set(k.split(":")[0].split("+")) == ulazi[i] for i, k in citanja.items()), kljuc)
        radni_planovi = set(v["map_candidates"]) | (set(citanja) & radni)
        obuhvat.update(radni_planovi)
        blokovi = sum(planovi[i]["Temp Written Blocks"] for i in radni_planovi)
        yield dict(seq=trag["seq"], stanje=trag["stanje"], region=region, shardovi=len(shardovi),
                   fragmenti=len(procitani), ocekivano=v["expected"], radnici=len(radni & set(citanja)),
                   koordinator=len(set(citanja) - radni), W=redovi, T_w=blokovi,
                   kljucevi=" ".join(sorted(citanja.values())), operatori=" | ".join(sorted(operatori)))
    provjeri(obuhvat == radni, put)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", type=Path, help="Direktorij sa snimcima sintetičkog panela")
    args = parser.parse_args()
    with (ROOT / "tragovi.csv").open(encoding="utf8", newline="") as f:
        redovi = [r for t in csv.DictReader(f)
                  if t["panel"] == "S" and t["upit"] == "repartition_join"
                  for r in particije(t, args.captures)]
    pisac = csv.DictWriter(sys.stdout, fieldnames=redovi[0], lineterminator="\n")
    pisac.writeheader()
    pisac.writerows(redovi)


if __name__ == "__main__":
    main()
