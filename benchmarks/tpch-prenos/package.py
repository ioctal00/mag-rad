"""Publish the small, non-secret evaluation package after restoration and scoring."""

from datetime import datetime, timezone
import os
import shutil
import tempfile
from common import D, GAC, HERE, ROOT, read, sha, write


def main():
    from audit_archives import audit

    audit()
    dst = ROOT / "dokazi/09-tpch-prenos"
    results = D / "results"
    assert read(D / "checkpoint/restored.json")["matching_configuration"]
    assert (D / "checkpoint/config-end.json").is_file()
    for p in sorted(results.iterdir()):
        if p.is_file() and (p.suffix in (".csv", ".json")):
            shutil.copyfile(p, dst / p.name)
    for name in [
        "modeli.json",
        "population.json",
        "placements.json",
        "work-mem-probes.json",
        "source-tables.json",
        "schedule.json",
        "LOCK.json",
    ]:
        shutil.copyfile(D / name, dst / name)
    shutil.copyfile(HERE / "PROTOKOL.md", dst / "PROTOKOL.md")
    oracles = []
    for p in sorted((D / "oracle").glob("*/*.json")):
        oracles.append({"phase": p.parent.name, "question": int(p.stem[1:]), **read(p)})
    write(dst / "oracle.json", oracles)
    checkpoints = {
        p.stem: read(p)
        for p in (D / "checkpoint").glob("*.json")
        if p.stem
        in (
            "initial",
            "load-intent",
            "loaded",
            "oracle",
            "pilot",
            "main",
            "cleanup-intent",
            "restored",
            "config-start",
            "config-end",
            "plan-shapes",
            "population-after",
        )
    }
    write(
        dst / "postflight.json",
        dict(
            checkpoints=checkpoints,
            raw_paths="local/tpch-sf1-prenos/runs/<step>/<label>/capture.tar.gz",
            topology="eu-us-apac-gac-vps",
            dbgen_source="https://github.com/avamingli/pg_tpch/tree/2735b06a601f7f9b81012342e258a1712b7a904b",
            effective_initial={
                n: {
                    "db": x["db"]["db"],
                    "versions": x["db"]["extensions"],
                    "settings": x["db"]["settings"],
                    "extension_sha256": x["extension_sha"],
                }
                for n, x in read(D / "initial.json").items()
            },
        ),
    )
    decisions = []
    for d in sorted((D / "incidents").glob("*/decision.json")):
        decision = read(d)
        logs = read(d.parent / "logs.json")
        decisions.append(
            {
                **decision,
                "postgres_recovery": logs["postgres"],
                "kernel_summary": "signal 11 in citracer_pg.so"
                if any("citracer_pg.so" in v for v in logs["kernel"])
                else None,
            }
        )
    write(dst / "incidents.json", decisions)
    if (D / "plan-shapes/index.json").exists():
        index = read(D / "plan-shapes/index.json")
        # Compact diagnostic plans retain the node counts, not the complete SQL or cost trees.
        write(
            dst / "plan-shapes.json",
            [
                dict(
                    q=z["q"],
                    place=z["place"],
                    root=z["root"],
                    operators=z["operators"],
                    foreign_scans=len(z["foreign"]),
                    subplans=z["subplans"],
                    plan_sha256=z["plan_sha256"],
                )
                for z in index
            ],
        )
    prov = dict(
        generated_at=datetime.now(timezone.utc).isoformat(),
        lock_sha256=sha(D / "LOCK.json"),
        scripts={p.name: sha(p) for p in sorted(HERE.glob("*.py"))},
        run_index="runs.csv",
        reconstruction="benchmarks/reprezentacije-v1/inventar/build_inventory.py",
        verification="provjeri.py",
        population_rows=sum(v[0] for v in read(D / "population.json")[GAC].values()),
        model_replay_on_logistics="10 frozen models × 8 held-out SQL families, agrees within 1e-12",
    )
    write(dst / "provenance.json", prov)
    checksums(dst)


def checksums(dst):
    files = sorted(p for p in dst.iterdir() if p.is_file() and p.name != "SHA256SUMS")
    with tempfile.NamedTemporaryFile(mode="w", dir=dst.parent, delete=False) as manifest:
        for p in files:
            p.chmod(0o644)
            manifest.write(f"{sha(p)}  {p.name}\n")
        manifest.flush()
        os.fsync(manifest.fileno())
        os.fchmod(manifest.fileno(), 0o644)
    os.replace(manifest.name, dst / "SHA256SUMS")


if __name__ == "__main__":
    main()
