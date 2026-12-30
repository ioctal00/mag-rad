"""End-to-end coordinator counters on a private, single-node Citus instance.

Only the calling GAC is a fixture. PostgreSQL executes a real FDW-style
cursor, including its subplans, shard tasks and nested PL/pgSQL statements.
Compare Citracer's plan ledger with separate pg_stat_statements readings.
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import uuid

import pytest

from citracer.agent.assemble import assemble_trace_bundle
from citracer.agent.collectors import hook_event_document
from citracer.analysis.accounting import build_execution_account
from citracer.trace.document import build_trace_document
from tests.test_agent import plan_document, write_distributed_capture


pytestmark = pytest.mark.skipif(
    os.environ.get("CITRACER_NATIVE_TEMP_ROOTS") != "1",
    reason="set CITRACER_NATIVE_TEMP_ROOTS=1 with PostgreSQL 18, Citus 14 and citracer_pg installed",
)


@pytest.fixture(scope="module")
def coordinator():
    # Never use the caller's cluster, PG service, authentication or configuration.
    with tempfile.TemporaryDirectory(prefix="ct-roots-", dir="/tmp") as tmp:
        base = Path(tmp)
        data, spool = base / "pg", base / "events"
        spool.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        env.update(PGHOST=tmp, PGPORT="57463", PGUSER="ct_test", PGDATABASE="postgres", LC_ALL="C")

        def run(*args, sql=None):
            result = subprocess.run(args, input=sql, cwd=tmp, env=env, text=True,
                                    capture_output=True, timeout=90)
            if result.returncode:
                log = base / "postgres.log"
                pytest.fail(result.stderr + (log.read_text()[-2000:] if log.exists() else ""))
            return result.stdout.strip()

        def execute(sql):
            return run("psql", "-XqAt", "-v", "ON_ERROR_STOP=1", sql=sql)

        run("initdb", "-D", data, "-U", "ct_test", "--locale=C", "-E", "UTF8",
            "--auth-local=trust", "--auth-host=reject", "--no-sync")
        with (data / "postgresql.conf").open("a") as conf:
            conf.write(f"""
listen_addresses = ''
port = {env['PGPORT']}
unix_socket_directories = '{tmp}'
shared_preload_libraries = 'citus,citracer_pg,pg_stat_statements'
pg_stat_statements.track = 'top'
max_parallel_workers_per_gather = 0
jit = off
citus.local_hostname = '{tmp}'
citus.enable_statistics_collection = off
citus.explain_all_tasks = on
citracer.enabled = on
citracer.capture_nested = on
citracer.capture_buffers = on
citracer.capture_timing = on
citracer.propagate_trace_id = on
citracer.include_query_text = on
citracer.node_role = 'coordinator'
citracer.spool_directory = '{spool}'
citracer.flush_interval = '10ms'
""")
        run("pg_ctl", "-D", data, "-l", base / "postgres.log", "-w", "start")
        try:
            execute(f"""
CREATE EXTENSION citus;
CREATE EXTENSION citracer_pg;
CREATE EXTENSION pg_stat_statements;
SELECT citus_set_coordinator_host('{tmp}', {env['PGPORT']});
SELECT citus_set_node_property(nodename, nodeport, 'shouldhaveshards', true) FROM pg_dist_node;
CREATE TABLE events(t int, v int);
SELECT create_distributed_table('events', 't', shard_count => 2);
INSERT INTO events SELECT x % 32, 100001 - x FROM generate_series(1, 100000) x;
ANALYZE events;
CREATE FUNCTION nested_sort() RETURNS bigint LANGUAGE plpgsql VOLATILE AS $$
DECLARE n bigint;
BEGIN
    SELECT sum(k) INTO n FROM
      (SELECT row_number() OVER (ORDER BY x DESC) k FROM generate_series(1, 60000) x) s;
    RETURN n;
END $$;
""")
            print(execute("SELECT version(), citus_version(), current_setting('block_size');"))
            yield execute, spool
        finally:
            run("pg_ctl", "-D", data, "-m", "fast", "-w", "stop")


PREP = ("WITH a AS MATERIALIZED (SELECT v,t FROM events ORDER BY v DESC LIMIT 40000) "
        "SELECT sum(d.v) {extra} FROM a JOIN events d USING(t,v)")


@pytest.mark.parametrize("case,sql,expected,positive", [
    ("task", "SELECT sum(r) FROM (SELECT row_number() OVER (PARTITION BY t ORDER BY v) AS r "
             "FROM events) a", 156300000, (False, False, True)),
    ("prepare", PREP.format(extra=""), 3200020000, (False, True, False)),
    ("nested", "SELECT sum(v) + nested_sort() FROM events", 6800080000, (True, False, False)),
    ("both", PREP.format(extra="+ nested_sort()"), 5000050000, (True, True, False)),
])
def test_distinct_coordinator_roots(coordinator, tmp_path, case, sql, expected, positive):
    execute, spool = coordinator
    token = "citracer-trace:" + uuid.uuid4().hex
    # Isolate external sorting either in the other backends or in the cursor.
    task_mem = "64kB" if case == "task" else "32MB"
    execute(f"ALTER DATABASE postgres SET work_mem='{task_mem}'; SELECT pg_stat_statements_reset();")
    result = execute(f"""
SHOW pg_stat_statements.track;
SET work_mem='64kB';
BEGIN ISOLATION LEVEL REPEATABLE READ;
SET LOCAL application_name='{token}';
DECLARE c1 CURSOR FOR {sql};
FETCH 100 FROM c1;
CLOSE c1;
COMMIT;
""")
    track, answer = result.splitlines()
    assert track == "top"
    assert int(answer) == expected
    # Top level only. FETCH contains its SPI calls and preparatory work.
    reference = execute("""
SELECT sum(temp_blks_written), sum(temp_blks_read),
       sum(calls) FILTER (WHERE query LIKE 'FETCH %'),
       sum(temp_blks_written) FILTER (WHERE query LIKE 'FETCH %')
FROM pg_stat_statements WHERE toplevel AND
    (query LIKE 'FETCH %' OR query LIKE 'SELECT * FROM worker_save_query_explain_analyze%');
""")
    written, read, fetch_calls, fetch_written = map(int, reference.split("|"))
    assert fetch_calls == 1
    assert written > 0 and read > 0
    docs = read_cursor_events(spool, token)
    cursor, = [d for d in docs if d["statement_kind"] == "fdw_cursor"]
    nested = [d for d in docs if d["pid"] == cursor["pid"] and d["nesting_level"] == 1
              and d["plan"].get("Query Text")]
    if case in ("nested", "both"):
        child, = nested
        assert child["parent_backend_statement_sequence"] == cursor["backend_statement_sequence"]
        assert child["plan"]["Plan"]["Temp Written Blocks"] == cursor["plan"]["Plan"]["Temp Written Blocks"] > 0

    caller = plan_document({"Plan": {
        "Node Type": "Foreign Scan", "Schema": "fdw_eu", "Relation Name": "events",
        "Remote SQL": sql, "Actual Rows": 1, "Actual Loops": 1,
    }}, token, 100, 1.0)
    write_distributed_capture(tmp_path, {
        "gac": ({"node_id": "gac", "node_role": "gac", "logical_region": "global"}, [caller]),
        "eu": ({"node_id": "eu", "node_role": "coordinator", "logical_region": "eu",
                "database_endpoint": str(spool.parent)}, docs),
    })
    bundle = assemble_trace_bundle(tmp_path, trace_token=token)
    trace = build_trace_document(bundle)
    ledger = build_execution_account(trace)["ledgers"]["coordinators"]
    total = ledger["by_region"]["eu"]["coordinator_plan_root_resources"]
    components = tuple(total["components"][key]["temp_written_blocks"].get("value") or 0
                       for key in ("outer_plans", "internal_stages", "local_tasks"))
    print(case, "outer, preparation, tasks", components, "reference (write, read)", (written, read))
    assert tuple(v > 0 for v in components) == positive
    assert fetch_written == components[0] + components[1]
    if case == "nested":
        outer = cursor["plan"]["Plan"]["Temp Written Blocks"]
        inner = nested[0]["plan"]["Plan"]["Temp Written Blocks"]
        accounted = total["temp_written_blocks"]["value"]
        print(f"track={track} outer={outer} inner={inner} FETCH={fetch_written} Citracer={accounted}")
        assert outer == inner == fetch_written == accounted > 0
    for key, expected_value in (("temp_written_blocks", written), ("temp_read_blocks", read)):
        assert total[key]["coverage_status"] == "complete"
        assert total[key]["value"] == expected_value

    # Replay the same execution without the separate task plans, as in O7.
    # The task still appears in the parent plan. Its transfer is not a spill counter.
    tasks = bundle["coordinator_task_plans"]
    assert tasks and all(int(t["coordinator_pid"]) != int(cursor["pid"]) for t in tasks)
    replay = build_trace_document({**bundle, "coordinator_task_plans": []})
    local = [n["attributes"] for n in replay["operator_execution_graph"]["nodes"]
             if n["kind"] == "citus_task" and n["attributes"]["execution_site"] == "regional_coordinator"]
    assert len(local) == len(tasks)
    assert all(float(t["tuple_data_received"].split()[0]) > 0 for t in local)
    partial = build_execution_account(replay)["ledgers"]["coordinators"]["by_region"]["eu"]
    roots = partial["coordinator_plan_root_resources"]
    assert roots["uncaptured_local_task_plan_count"] == len(tasks)
    bound = roots["temp_written_blocks"]
    assert bound["coverage_status"] == "partial"
    assert bound["value"] == fetch_written
    assert written - bound["value"] == components[2]
    print(case, "without task plans", bound["value"], bound["coverage_status"])


def read_cursor_events(spool, token):
    """Wait for the background writer to publish the completed cursor."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        docs = []
        for path in sorted(spool.glob("*.jsonl")):
            for line in path.read_text().splitlines():
                event = json.loads(line)
                if event.get("trace_id") == token and event["source"] == "postgres_executor_hook":
                    docs.append(hook_event_document(event))
        if any(d["statement_kind"] == "fdw_cursor" for d in docs):
            return docs
        time.sleep(0.025)
    pytest.fail("No completed coordinator cursor reached the local spool")
