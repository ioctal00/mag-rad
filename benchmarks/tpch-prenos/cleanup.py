"""Remove only the campaign-owned schemas and staging after checking dependencies."""

from checkpoint import capture, stable
import sys
from common import (
    COORDS,
    CUT,
    D,
    FED,
    GAC,
    ORACLE,
    OWNER,
    STAGE,
    TAG,
    assert_lock,
    config,
    controller,
    mark,
    read,
    remote,
    sha,
    sql,
    write,
)
from heartbeat import heartbeat


def remove_schema(n, s):
    comment = sql(
        n,
        f"SELECT coalesce(obj_description(oid,'pg_namespace'),'unmarked') FROM pg_namespace WHERE nspname='{s}'",
    )
    if not comment:
        return
    if comment != OWNER:
        raise RuntimeError("Schema ownership changed")
    outside = sql(
        n,
        f"""SELECT DISTINCT v.oid::regclass FROM pg_depend d JOIN pg_rewrite r ON r.oid=d.objid JOIN pg_class v ON v.oid=r.ev_class JOIN pg_class base ON base.oid=d.refobjid WHERE d.classid='pg_rewrite'::regclass AND d.refclassid='pg_class'::regclass AND base.relnamespace='{s}'::regnamespace AND v.relnamespace<>base.relnamespace""",
    )
    if outside:
        raise RuntimeError("External dependent view on " + n + " " + s)
    sql(n, f"DROP SCHEMA {s} CASCADE;", timeout=180)
    mark("removed-" + n + "-" + s, {"schema": s})


def cleanup():
    assert_lock()
    k, t, h = config()
    with controller(k, h[GAC], t) as api:
        active = [
            r["run_id"]
            for r in api("/v1/runs?limit=500")["runs"]
            if r["status"] in ("running", "queued")
        ]
        if active:
            raise RuntimeError("Active captures during restoration")
    measured = (D / "main-progress.json").is_file()
    if (
        measured
        and len(read(D / "main-progress.json")) != 44
        and "--interrupt" not in sys.argv
    ):
        raise RuntimeError("Collection in progress")
    mark("cleanup-intent", {"resume": "cleanup.py", "stage": STAGE})
    with heartbeat(D) as beat:
        for node in (GAC, *COORDS):
            beat(operation="restore", node=node)
            for schema in [FED, ORACLE] if node == GAC else [TAG]:
                remove_schema(node, schema)
            files = [
                "dbgen",
                "dists.dss",
                "tables.sha256",
                "dbgen.log",
                *[t + ".tbl" for t in CUT],
            ]
            cmd = (
                f'set -eu; if [ -d {STAGE} ]; then cd {STAGE}; test "$(cat OWNER)" = {OWNER}; rm -f -- '
                + " ".join(files)
                + '; if [ -d build ]; then rmdir build; fi; test -z "$(find . -mindepth 1 ! -name OWNER -print -quit)"; rm OWNER; cd /; rmdir '
                + STAGE
                + "; fi"
            )
            remote(node, cmd)
        raw = capture()
        write(D / "restored.json", raw)
        if stable(raw) != stable(read(D / "initial.json")):
            raise RuntimeError("Postflight drift; inspect restored.json")
        if any(r["db"]["other_active"] for r in raw.values()):
            raise RuntimeError("Active non-probe SQL at postflight")
        with controller(k, h[GAC], t) as api:
            remote_runs = api("/v1/runs?limit=500")["runs"]
            identities = {
                r["label"]: r["run_id"]
                for path in (D / "runs").glob("*/outcome.json")
                if (r := read(path)).get("run_id")
            }
            matched = [r for r in remote_runs if r.get("label") in identities]
            if len(matched) != len(identities) or any(
                r["run_id"] != identities[r["label"]] for r in matched
            ):
                raise RuntimeError(
                    "Unresolved or duplicate controller identity during handover"
                )
            response = api("/v1/system?targets=true")
            targets = {
                r["target_id"]: r["connection"]["status"] for r in response["targets"]
            }
            expected = {
                r["target_id"]: r["connection"]["status"]
                for r in read(D / "controller-initial.json")["targets"]
            }
            if targets != expected or set(targets.values()) != {"ready"}:
                raise RuntimeError(
                    "Controller targets are not back to their original availability"
                )
        mark(
            "restored",
            {
                "nodes": len(raw),
                "target_connections": targets,
                "unique_controller_runs": len(matched),
                "matching_configuration": True,
                "schemas_removed": True,
                "initial_sha256": sha(D / "initial.json"),
                "restored_sha256": sha(D / "restored.json"),
            },
        )


if __name__ == "__main__":
    cleanup()
