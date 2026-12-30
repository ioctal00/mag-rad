"""Read retained controller archives using the original regional-path extractors."""

from pathlib import Path
import json, csv, io, sys, tarfile, hashlib

D = Path(__file__).resolve().parents[3] / "local/logistika-prenos-r2"
X = Path.home() / "eldin/citracer/experiments"
sys.path.insert(0, str(X / "h3-path-transfer-v2"))
import run as old

sys.path.append(str(X / "h1-feature-discovery-v2"))
from facts import extract_facts


def digest(b):
    return hashlib.sha256(b).hexdigest()


def read(path):
    phase, rep, q = path.name.split("-")
    with tarfile.open(path / "capture.tar.gz") as tar:

        def raw(p):
            return tar.extractfile("./" + p).read()

        docraw = raw("trace/trace-document.json")
        doc = json.loads(docraw)
        exe = json.loads(raw("execution/execution.json"))
        result = list(csv.reader(io.StringIO(raw("execution/result.csv").decode())))
        answer = "".join("|".join(r) + "\n" for r in result[1:]).encode()
        expected = (
            D / "expected-pilot"
            if phase == "pilot"
            else D.parent / "logistika-odgovori-125k"
        ) / (q[:3] + ".rows")
        qual = json.loads(raw("source/collector-bundle.json"))["instrumentation"][
            "capture_quality"
        ]
        assert (
            result[0] == ["k", "total"]
            and expected.read_bytes() == answer
            and qual["status"] == "complete"
        ), (path, qual)
        meta = dict(
            dataset="logistika",
            state_id=q,
            capture_id=path.name,
            repetition=int(rep),
            family=q[:3],
            trace_sha256=digest(docraw),
        )
        cap = old.paths.extract(doc, meta)
        old.paths.validate(cap)
        cap["source"] = dict(trace_sha256=meta["trace_sha256"])
        tf = extract_facts(doc, meta)
        tables = {k: tf[k] for k in ["operators", "executions", "contexts"]}
        context = doc["context_snapshot"]["content"]
        snapshots = context["postgres_settings_by_scope"]["node_snapshots"]
        for o in tables["operators"]:
            if o.get("node_role") not in ("coordinator", "worker") or o.get(
                "block_size_bytes"
            ):
                continue
            host = o.get("node_id")
            if not host and o["node_role"] == "coordinator":
                matches = [
                    n["node_id"]
                    for n in context["topology"]["nodes"]
                    if n["node_role"] == "coordinator"
                    and n["logical_region"] == o.get("region")
                ]
                host = matches[0] if len(matches) == 1 else None
            entry = snapshots.get(host, {}).get("block_size", {})
            if entry.get("context") == "internal" and int(entry["setting"]) > 0:
                o["block_size_bytes"] = int(entry["setting"])
        base = old.features.extract(
            cap, tables["operators"], tables["executions"], tables["contexts"], {}
        )
        old.validate_regions(base)
        by = {p["path_id"]: p for p in cap["paths"]}
        raw_nodes = {n["id"]: n for n in doc["operator_execution_graph"]["nodes"]}
        out = []
        for r in base:
            inputs = old.compatibility_view(
                dict(row=r, path=by[r["path_id"]], capture=cap, **tables)
            )
            fdw = old.prepare.corrected_fdw(inputs, raw_nodes)
            red = old.reduction.evaluate(inputs)[old.reduction.WORKER]
            measures = {
                c: fdw["values"][c]
                if c in fdw["values"]
                else red
                if c == old.reduction.WORKER
                else r["features"][c]
                for c in old.COLUMNS
            }
            facts = old.prepare.annotations(inputs)
            ids = set(r["provenance"]["regional_execution_ids"])
            rops = [
                o
                for o in tables["operators"]
                if o["owner_node_id"] in ids
                and o["owner_relation"]
                in ("regional_plan", "citus_internal_stage_plan")
            ]

            def groups(ops):
                return [
                    dict(
                        id=o["operator_id"],
                        key=o["properties"].get("Group Key"),
                        output=o["properties"].get("Output"),
                    )
                    for o in ops
                    if o["node_type"] in ["Aggregate", "Group"]
                ]

            rg = groups(rops)
            gg = groups(
                [o for o in tables["operators"] if o["owner_relation"] == "gac_plan"]
            )
            grounded = bool(
                rops
                and any(
                    "sum(incoming.v)" in str(z["output"]) and z["key"] == ["incoming.k"]
                    for z in gg
                )
                and r["attribution_status"] == "proven"
            )
            target = any(
                z["key"] == ["remote_scan.k"]
                and "sum(remote_scan.v)" in str(z["output"])
                for z in rg
            )
            truth = (
                ("regional_preaggregation" if target else "gac_aggregation")
                if grounded and (target or not rg) and int(q[1:3]) <= 6
                else None
            )
            ok = (
                r["attribution_status"] == "proven"
                and r["worker_attribution_status"] == "available_for_recorded_work"
            )
            out.append(
                dict(
                    **meta,
                    region=r["region"],
                    match=r["match_key"],
                    path_id=r["path_id"],
                    oracle_sha256=digest(answer),
                    quality=qual["status"],
                    plans=dict(regional=rg, gac=gg),
                    truth=truth,
                    worker_plans=len(r["provenance"]["worker_execution_ids"]),
                    attribution=[
                        r["attribution_status"],
                        r["worker_attribution_status"],
                    ],
                    h1=dict(
                        duration_ms=exe["duration_ms"],
                        DRF=red["value"],
                        W=red["operands"]["worker_base_scan_emissions"]["value"],
                        R=red["operands"]["regional_root_emissions"]["value"],
                    ),
                    h2={k: v["value"] if ok else None for k, v in measures.items()},
                    reasons={k: v.get("reason") for k, v in measures.items()},
                    facts={k: v["value"] for k, v in facts.items()},
                )
            )
        return out


if __name__ == "__main__":
    for d in sorted((D / "runs").glob(sys.argv[1])):
        if not (d / "archive.sha256").exists():
            continue
        rows = read(d)
        (d / "paths.json").write_text(json.dumps(rows, indent=2) + "\n")
        print(
            d.name,
            [
                (
                    r["region"],
                    r["truth"],
                    r["worker_plans"],
                    sum(v is not None for v in r["h2"].values()),
                )
                for r in rows
            ],
            flush=True,
        )
