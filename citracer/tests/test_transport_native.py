"""Opt-in tests on a disposable PostgreSQL instance, never the caller's server."""
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid

import pytest

from citracer.agent.collectors import (
    hook_event_document,
    hook_queue_status_delta,
    hook_transport_loss_summary,
)

pytestmark = pytest.mark.skipif(
    os.getenv("CITRACER_NATIVE_TRANSPORT") != "1" or not sys.platform.startswith("linux"),
    reason="requires Linux, PostgreSQL 18, postgres_fdw and citracer_pg",
)


@pytest.fixture(scope="module")
def server():
    with tempfile.TemporaryDirectory(prefix="ct-io-", dir="/tmp") as tmp:
        base = Path(tmp)
        data, spool = base / "db", base / "events"
        spool.mkdir()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        env.update(PGHOST=tmp, PGPORT=str(port), PGDATABASE="postgres",
                   PGUSER="ct_test", LC_ALL="C")

        def run(*args, sql=None, timeout=30):
            return subprocess.run(args, input=sql, text=True, capture_output=True, env=env,
                                  cwd=tmp, check=True, timeout=timeout).stdout.strip()

        def execute(sql, *, timeout=30):
            return run("psql", "-XqAt", "-v", "ON_ERROR_STOP=1", sql=sql, timeout=timeout)

        run("initdb", "-D", data, "-U", "ct_test", "--locale=C", "-E", "UTF8",
            "--auth-host=reject", "--auth-local=trust", "--no-sync")
        # Only the disposable read-only FDW role can connect over TCP.
        (data / "pg_hba.conf").write_text(
            "local postgres ct_test trust\nhost postgres ct_reader 127.0.0.1/32 scram-sha-256\n"
        )
        with (data / "postgresql.conf").open("a") as conf:
            conf.write(f"""
listen_addresses = '127.0.0.1'
port = {port}
unix_socket_directories = '{tmp}'
shared_preload_libraries = 'citracer_pg'
max_parallel_workers_per_gather = 0
jit = off
citracer.enabled = on
citracer.node_role = 'gac'
citracer.spool_directory = '{spool}'
citracer.queue_slots = 8
citracer.queue_event_bytes = '2MB'
citracer.flush_interval = '10ms'
citracer.capture_tcp_info = on
citracer.tcp_info_remote_ports = '{port}'
""")
        run("pg_ctl", "-D", data, "-l", base / "postgres.log", "-w", "start")
        try:
            assert execute("SHOW data_directory;") == str(data)
            password = secrets.token_hex(24)
            execute(f"""
CREATE EXTENSION citracer_pg;
CREATE EXTENSION postgres_fdw;
CREATE ROLE ct_reader LOGIN PASSWORD '{password}';
CREATE TABLE sample AS SELECT i FROM generate_series(1, 4096) AS i;
GRANT SELECT ON sample TO ct_reader;
CREATE SERVER peer FOREIGN DATA WRAPPER postgres_fdw
    OPTIONS (host '127.0.0.1', port '{port}', dbname 'postgres', sslmode 'disable', fetch_size '512');
CREATE USER MAPPING FOR ct_test SERVER peer OPTIONS (user 'ct_reader', password '{password}');
CREATE FOREIGN TABLE remote_sample (i int) SERVER peer OPTIONS (table_name 'sample');
""")
            yield data, spool, execute
        finally:
            run("pg_ctl", "-D", data, "-w", "stop", "-m", "fast")


def drained(spool):
    after = time.time()
    for _ in range(400):
        path = spool / "citracer-status.json"
        if path.exists():
            stats = json.loads(path.read_text())
            if stats["sampled_at_unix"] >= after and stats["depth"] == 0:
                return stats
        time.sleep(.01)
    pytest.fail("no fresh status from the queue writer")


def events(spool, token):
    return [e for path in spool.glob("citracer-batch-*.jsonl")
            for line in path.read_text().splitlines()
            if (e := json.loads(line))["trace_id"] == token]


@pytest.mark.parametrize("timeout", [0, 15])
def test_exact_target_saturation(server, timeout):
    if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        pytest.skip("requires Linux pidfd support for the private writer")
    data, spool, execute = server
    execute(f"ALTER SYSTEM SET citracer.target_enqueue_timeout = {timeout}; SELECT pg_reload_conf();")
    for _ in range(100):
        if execute("SELECT setting FROM pg_settings WHERE name='citracer.target_enqueue_timeout';") == str(timeout):
            break
        time.sleep(.01)
    else:
        pytest.fail("timeout was not applied")
    token = "citracer-trace:" + uuid.uuid4().hex
    before = drained(spool)
    owner = (data / "postmaster.pid").read_text().splitlines()[0]
    children = Path(f"/proc/{owner}/task/{owner}/children").read_text().split()
    writers = []
    for child in children:
        try:
            if b"citracer plan spool writer" in Path(f"/proc/{child}/cmdline").read_bytes():
                writers.append(int(child))
        except (FileNotFoundError, ProcessLookupError):
            pass
    pid, = writers
    # Freeze just this writer. Bind the signal to a handle and check the
    # private postmaster parent before acting, even if a PID was recycled.
    fd = os.pidfd_open(pid)
    try:
        assert Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1] == owner
        signal.pidfd_send_signal(fd, signal.SIGSTOP)
        try:
            # Each statement emits a start record and a final plan.
            result = execute(f"SET citracer.trace_id='{token}';\n" + "SELECT 42;\n" * 6)
        finally:
            signal.pidfd_send_signal(fd, signal.SIGCONT)
    finally:
        os.close(fd)
    assert result.splitlines() == ["42"] * 6
    after = drained(spool)
    assert after["queue_started_at_unix"] == before["queue_started_at_unix"]
    delta = hook_queue_status_delta(before, after)
    accepted = events(spool, token)
    assert len(accepted) == delta["persisted"] == 8
    assert all(e["capture_mode"] == "exact_session" for e in accepted)
    assert delta["target_enqueue_waits"] == delta["target_enqueue_timeouts"] == (4 if timeout else 0)
    assert delta["dropped_full"] == (0 if timeout else 4)
    assert hook_transport_loss_summary(delta)["queue_drops"] == 4
    print("timeout", timeout, "persisted", len(accepted), "lost", 4, "wait_ms", delta["target_enqueue_wait_ms"])


def test_numeric_settings_keep_their_own_values_across_statements(server):
    _, spool, execute = server
    token = "citracer-trace:" + uuid.uuid4().hex
    # Exercise both reuse and invalidation of the settings cache in one backend.
    out = execute(f"""
SET work_mem = '64kB';
SET hash_mem_multiplier = 2.5;
SET max_parallel_workers_per_gather = 1;
SET citracer.trace_id = '{token}';
SELECT current_setting('block_size');
SELECT 2;
SET work_mem = '4MB';
SELECT 3;
SET work_mem = '64kB';
SELECT 4;
""")
    drained(spool)
    plans = sorted((e for e in events(spool, token) if "effective_settings" in e),
                   key=lambda e: e["backend_statement_sequence"])
    assert len(plans) == 4
    for plan, memory in zip(plans, ("64", "64", "4096", "64"), strict=True):
        settings = plan["effective_settings"]
        assert settings["block_size"]["value"] == out.splitlines()[0]
        assert settings["work_mem"]["value"] == memory
        assert settings["hash_mem_multiplier"]["value"] == "2.5"
        assert settings["max_parallel_workers_per_gather"]["value"] == "1"
    a, b, c, d = (e["settings_snapshot_id"] for e in plans)
    assert a and a == b == d and c and c != a


def test_parallel_scan_counts_each_process_once(server):
    _, spool, execute = server
    token = "citracer-trace:" + uuid.uuid4().hex
    result = execute(f"""
CREATE TABLE ct_parallel WITH (parallel_workers=2) AS
SELECT i FROM generate_series(1, 120000) AS s(i);
ANALYZE ct_parallel;
SET max_parallel_workers_per_gather = 2;
SET min_parallel_table_scan_size = 0;
SET parallel_setup_cost = 0;
SET parallel_tuple_cost = 0;
SET parallel_leader_participation = off;
SET citracer.trace_id = '{token}';
SELECT count(*) FROM ct_parallel WHERE i % 3 = 0;
""")
    assert result == "40000"
    drained(spool)
    plans = [hook_event_document(e)["plan"]["Plan"]
             for e in events(spool, token) if "plan_payload" in e]

    def walk(node):
        yield node
        for child in node.get("Plans", []):
            yield from walk(child)

    gather, = (node for plan in plans for node in walk(plan)
               if node["Node Type"] == "Gather")
    assert gather["Workers Launched"] > 0
    scan, = (node for node in walk(gather) if node["Node Type"] == "Seq Scan")
    assert scan["Parallel Aware"]
    assert scan["Citracer Exact Rows"] == 40000
    assert scan["Citracer Exact Rows Removed by Filter"] == 80000
    assert scan["Citracer Exact Loops"] == scan["Actual Loops"]


def test_nested_fetch_on_one_socket(server):
    _, spool, execute = server
    token = "citracer-trace:" + uuid.uuid4().hex
    result = execute(f"""
SET citracer.trace_id='{token}';
SELECT count(*) FROM remote_sample WHERE i > (SELECT avg(i) FROM remote_sample);
""")
    assert result == "2048"
    drained(spool)
    event, = (e for e in events(spool, token) if "network_observation" in e)
    net = event["network_observation"]
    endpoint, = net["endpoints"]
    branches = net["fdw_branches"]
    assert len(branches) == 2
    assert endpoint["socket_cookie"] is not None
    assert all(b["bytes_received"] > 0 and b["coverage"]["status"] == "complete"
               and b["socket_cookie"] == endpoint["socket_cookie"] for b in branches)
    total = sum(b["bytes_received"] for b in branches)
    print("socket", endpoint["bytes_received"], "branches", [b["bytes_received"] for b in branches])
    assert total == endpoint["bytes_received"]
    assert net["reconciliation"]["branch_overage_bytes_received"] == 0
