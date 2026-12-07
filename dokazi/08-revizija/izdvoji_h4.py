"""Fajlovi pojedinačnih repartition batch-eva u pet JOIN parova iz H4."""
import argparse
from collections import Counter, defaultdict
import csv
import gzip
import hashlib
import json
from pathlib import Path

from izdvoji_ulaze import HERE, ROOT, read_csv, write_csv


def unique(rows, key):
    values = {r[key]:r for r in rows}
    if len(values)!=len(rows):
        raise ValueError(f"Višestruka referenca na {key}")
    return values


def run(archive, out):
    base = ROOT/"dokazi/02-h4-kompaktan-izlaz/h4-existing-evidence-v1/results"
    pairs = {r["pair_id"]:r for r in read_csv(base/"paired-results.csv")}
    selected = {pairs[r["pair_id"]]["before"]:r["par"] for r in read_csv(ROOT/"evaluacija/podaci/h4_parovi.csv")
                if r["tip"]=="spajanje"}
    inventory = ROOT/"dokazi/06-reprezentacije-v1/inventar/execution_inventory.csv"
    rows = []
    for r in read_csv(inventory):
        if r["campaign_id"]!="corpus" or r["state_id"] not in selected:
            continue
        path = Path(r["source_relpath"]).relative_to("eldin")
        payload = gzip.decompress((archive/path).read_bytes())
        if hashlib.sha256(payload).hexdigest()!=r["trace_sha256"]:
            raise ValueError(path)
        graph = json.loads(payload)["intermediate_result_graph"]
        by = defaultdict(list)
        for node in graph["nodes"]:
            by[node["kind"]].append(node["attributes"])
        fragments = unique(by["produced_fragment"],"produced_fragment_id")
        attempts = unique(by["transfer_attempt"],"result_id")
        matrix, counts = Counter(), Counter()
        for batch in by["transfer_batch"]:
            rid, = batch["result_ids"]
            att = attempts[rid]
            frag = fragments[att["produced_fragment_id"]]
            src, dst = frag["source_node_id"],batch["target_node_id"]
            observed = batch["transfer_bytes"]
            if (observed["availability"]!="observed" or att["target_node_id"]!=dst or frag["result_id"]!=rid
                    or observed["semantics"]!="citus_fetch_batch_materialized_bytes"):
                raise ValueError((path,rid))
            matrix[src,dst] += int(observed["value"])
            counts[src,dst] += 1
        if sum(matrix.values())!=graph["summary"]["repartition_transfer_bytes"]:
            raise ValueError(path)
        for (src,dst), size in sorted(matrix.items()):
            rows.append(dict(par=selected[r["state_id"]],stanje=r["state_id"],ponavljanje=r["repetition_id"],
                             izvor=src,odrediste=dst,batchevi=counts[src,dst],materijalizovani_B=size,
                             trace_sha256=r["trace_sha256"]))
    if len({r["trace_sha256"] for r in rows}) != 10:
        raise ValueError("Očekuje se pet JOIN parova sa po dva nekolocirana izvršenja.")
    write_csv(out,rows)


if __name__ == "__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--archive",type=Path,default=Path.home()/"eldin")
    cli.add_argument("--out",type=Path,default=HERE/"ulazi/h4-batchevi.csv")
    args=cli.parse_args()
    run(args.archive,args.out)
