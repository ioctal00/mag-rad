"""Measure a real Citus join between differently distributed inputs on the EU pair."""

import hashlib
import json
from pathlib import Path
import time

from network import NET, latest
from scope import D, shared as c

COORD = "eu-coord-1"
WORKERS = ["eu-worker-1", "eu-worker-2"]
QUERY = """SELECT json_build_array(count(*), sum(o.o_totalprice)::text)
FROM {schema}.orders o JOIN {schema}.customer cu ON cu.c_custkey = o.o_custkey
WHERE o.o_orderkey < 2000001 AND cu.c_custkey < 50001"""
SET = "SET LOCAL statement_timeout='60s'; SET LOCAL citus.enable_repartition_joins=on;"


def measure():
    c.assert_lock()
    assert (D / "checkpoint/main.json").is_file()
    if (D / "checkpoint/regional-control.json").is_file():
        return
    sql = QUERY.format(schema=c.TAG)
    reference = QUERY.format(schema=c.ORACLE)
    control = D / "regional-control"
    design = c.read(control / "design.json")
    assert design["script_sha256"] == c.sha(Path(__file__)) and design["sql"] == sql
    oracle = json.loads(
        c.sql(
            c.GAC,
            "BEGIN READ ONLY; SET LOCAL statement_timeout='60s'; "
            + reference
            + "; COMMIT;",
        )
    )
    assert int(oracle[0]) > 0 and oracle[1] is not None
    plan = json.loads(
        c.sql(
            COORD,
            "BEGIN; " + SET + "EXPLAIN (FORMAT JSON, COSTS OFF) " + sql + "; COMMIT;",
        )
    )
    c.write(control / "plan.json", plan)
    meta = c.read(NET / "installed.json")

    def sample():
        return {n: x for n, x in latest().items() if n in WORKERS}

    def counters(before, after):
        records = []
        for a, b in (WORKERS, WORKERS[::-1]):
            tx = meta[a]["counters"].index("tx_" + b.replace("-", "_"))
            rx = meta[b]["counters"].index("rx_" + a.replace("-", "_"))
            records.append(
                dict(
                    source=a,
                    destination=b,
                    tx=after[a][4][tx] - before[a][4][tx],
                    rx=after[b][4][rx] - before[b][4][rx],
                )
            )
        return records

    for i in (1, 2):
        path = control / f"rep-{i}.json"
        if path.exists():
            assert c.read(path)["result"] == oracle
            continue
        pre = sample()
        time.sleep(8)
        begin = sample()
        values = c.sql(
            COORD,
            "BEGIN; "
            + SET
            + "SELECT extract(epoch FROM clock_timestamp()); "
            + sql
            + "; SELECT extract(epoch FROM clock_timestamp()); COMMIT;",
        ).splitlines()
        assert len(values) == 3
        start, result, end = float(values[0]), json.loads(values[1]), float(values[2])
        assert result == oracle and end > start
        time.sleep(1.5)
        post = sample()
        c.write(
            path,
            dict(
                rep=i,
                start=start,
                end=end,
                result=result,
                idle_before=pre,
                before=begin,
                after=post,
                idle_directions=counters(pre, begin),
                directions=counters(begin, post),
            ),
        )
    c.write(
        NET / "regional-join.json",
        dict(
            design=design,
            plan=plan,
            oracle=oracle,
            repeats=[c.read(control / f"rep-{i}.json") for i in (1, 2)],
        ),
    )
    c.mark(
        "regional-control",
        {
            "repeats": 2,
            "reference_rows_joined": oracle[0],
            "bytes_sha256": c.sha(NET / "regional-join.json"),
        },
    )


def register():
    """Write the separate control definition before its first execution."""
    p = D / "regional-control/design.json"
    if p.exists():
        assert c.read(p)["script_sha256"] == c.sha(Path(__file__))
        return
    sql = QUERY.format(schema=c.TAG)
    c.write(
        p,
        dict(
            registered_unix=time.time(),
            sql=sql,
            sql_sha256=hashlib.sha256(sql.encode()).hexdigest(),
            script_sha256=c.sha(Path(__file__)),
            oracle_sql=QUERY.format(schema=c.ORACLE),
            coordinator=COORD,
            workers=WORKERS,
            repetitions=2,
            window="worker counters before regional SQL to next sample after completion; idle about 8s beforehand",
            session="regional PostgreSQL Unix socket, SELECT only, transaction-local repartition joins enabled, statement timeout 60s; no global Citracer capture",
        ),
    )


if __name__ == "__main__":
    import sys

    {"register": register, "measure": measure}[sys.argv[1]]()
