#!/usr/bin/env python3
"""Shared operational helpers for prospective live campaign L1-L3 (Protocol v1.0-frozen + v1.1-zscore).

Strictly follows citracer-infra, citracer-ops, and citracer-experiments skills:
  - Single-writer flock lockfile per topology
  - Isolated schemas (live25_l1, live25_l2, live25_l2_4x) — never alters public/stats tables
  - Independent GAC / regional coordinator / worker work_mem control with fresh-session verification
  - Strictly scoped SQL-only WAN 40ms netem (TCP port 5432 to US/APAC coordinators only;
    Citracer agent port 8743 & controller port 8750 untouched, verified by tc snapshots)
  - Atomic artifact persistence with SHA-256 verification and full post-campaign restoration
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shlex
import socket
import subprocess
import sys
import tarfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "local/opt-bench"))
import bench  # noqa: E402

CAMPAIGN_DIR = REPO_ROOT / "local" / "live-reprezentacije-v1"
HOSTS = bench.load_hosts()
ENV = bench.load_env(bench.ENV_FILE)
SSH_KEY = os.path.expanduser(ENV["MASTER_REGIMES_SSH_PRIVATE_KEY_FILE"].replace("\\~", "~"))
GAC_HOST = "eu-analytics-1"
REGIONS = ("eu", "us", "apac")
COORDS = ("eu-coord-1", "us-coord-1", "apac-coord-1")
WORKERS = ("eu-worker-1", "eu-worker-2", "us-worker-1", "us-worker-2", "apac-worker-1", "apac-worker-2")
DB_NODES = COORDS + WORKERS
ALL_NODES = (GAC_HOST,) + DB_NODES


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def atomic_write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def ssh_base(node: str) -> list[str]:
    return [
        "ssh",
        "-o", "ControlMaster=auto",
        "-o", "ControlPersist=120",
        "-o", "ControlPath=/tmp/live25-%C",
        *bench.ssh_cmd(HOSTS[node]["ansible_host"], SSH_KEY)[1:],
    ]


def remote_cmd(node: str, cmd: str, *, stdin_bytes: bytes | None = None, timeout: float = 300, retries: int = 4) -> bytes:
    last_err = ""
    for attempt in range(retries):
        proc = subprocess.run(
            [*ssh_base(node), cmd],
            input=stdin_bytes,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout
        last_err = proc.stderr.decode("utf-8", errors="replace")[-2000:]
        # Retry only transient SSH transport errors (rc=255)
        if proc.returncode == 255 and attempt + 1 < retries:
            time.sleep(2.0 * (attempt + 1))
            continue
        raise RuntimeError(f"[{node}] rc={proc.returncode}: {last_err}")
    raise RuntimeError(f"[{node}] SSH failed after {retries} retries: {last_err}")


def psql_exec(node: str, sql_text: str, *, db: str | None = None, extra_opts: str = "", timeout: float = 300) -> str:
    target_db = db or ("analytics" if node == GAC_HOST else "app")
    cmd = f"sudo -u postgres psql -XqAt -v ON_ERROR_STOP=1 -d {shlex.quote(target_db)} {extra_opts}"
    return remote_cmd(node, cmd, stdin_bytes=sql_text.encode("utf-8"), timeout=timeout).decode("utf-8")


def capture_cluster_state() -> dict[str, Any]:
    """Snapshot clean-slate DB settings, role overrides, schemas, and tc qdisc across all 10 nodes."""
    def inspect_node(n: str) -> tuple[str, dict[str, Any]]:
        db_info = psql_exec(
            n,
            """
            SELECT json_build_object(
              'version', version(),
              'work_mem', current_setting('work_mem'),
              'max_parallel_workers_per_gather', current_setting('max_parallel_workers_per_gather'),
              'hash_mem_multiplier', current_setting('hash_mem_multiplier'),
              'role_settings', COALESCE((
                SELECT json_agg(json_build_object('db', d.datname, 'role', r.rolname, 'cfg', s.setconfig) ORDER BY d.datname, r.rolname)
                FROM pg_db_role_setting s
                LEFT JOIN pg_database d ON d.oid = s.setdatabase
                LEFT JOIN pg_roles r ON r.oid = s.setrole
              ), '[]'::json),
              'live25_schemas', COALESCE((
                SELECT json_agg(nspname ORDER BY nspname)
                FROM pg_namespace WHERE nspname LIKE 'live25%'
              ), '[]'::json)
            )::text;
            """,
        ).strip()
        qdisc = remote_cmd(n, "tc qdisc show").decode("utf-8")
        return n, {"db": json.loads(db_info), "tc_qdisc": qdisc.splitlines()}

    with ThreadPoolExecutor(max_workers=10) as ex:
        snap = dict(ex.map(inspect_node, ALL_NODES))
    return {"captured_at_unix": time.time(), "nodes": snap}


def set_layer_work_mem(reg_wm: str | None, wrk_wm: str | None, *, restore: bool = False) -> dict[str, Any]:
    """Independently set (or restore) work_mem & parallel=0 on regional coordinators vs workers.

    Uses citus.enable_ddl_propagation=off so coordinators and workers hold distinct budgets!
    Verifies effective settings in a brand-new psql connection on every DB node.
    """
    def apply_one(n: str) -> tuple[str, dict[str, str]]:
        is_coord = n in COORDS
        wm = reg_wm if is_coord else wrk_wm
        if restore:
            stmts = [
                "BEGIN;",
                "SET LOCAL citus.enable_ddl_propagation = off;",
                "ALTER ROLE postgres IN DATABASE app RESET work_mem;",
                "ALTER ROLE postgres IN DATABASE app RESET max_parallel_workers_per_gather;",
                "ALTER ROLE postgres IN DATABASE app RESET hash_mem_multiplier;",
                "COMMIT;",
            ]
        else:
            assert wm is not None
            stmts = [
                "BEGIN;",
                "SET LOCAL citus.enable_ddl_propagation = off;",
                f"ALTER ROLE postgres IN DATABASE app SET work_mem = '{wm}';",
                "ALTER ROLE postgres IN DATABASE app SET max_parallel_workers_per_gather = '0';",
                "ALTER ROLE postgres IN DATABASE app SET hash_mem_multiplier = '2';",
                "COMMIT;",
            ]
        psql_exec(n, "\n".join(stmts))
        # Verify in a FRESH connection!
        check = psql_exec(
            n,
            "SELECT current_setting('work_mem') || '|' || current_setting('max_parallel_workers_per_gather') || '|' || current_setting('hash_mem_multiplier');",
        ).strip()
        parts = check.split("|")
        return n, {"work_mem": parts[0], "max_parallel": parts[1], "hash_mem_mult": parts[2]}

    with ThreadPoolExecutor(max_workers=4) as ex:
        res = dict(ex.map(apply_one, DB_NODES))

    if not restore:
        for n in COORDS:
            assert res[n]["max_parallel"] == "0", f"Parallel not 0 on {n}: {res[n]}"
        for n in WORKERS:
            assert res[n]["max_parallel"] == "0", f"Parallel not 0 on {n}: {res[n]}"
    return res


def detect_gac_vpc_dev() -> str:
    """Resolve the egress network interface on eu-analytics-1 to us-coord-1."""
    us_ip = HOSTS["us-coord-1"]["private_ip"]
    out = remote_cmd(GAC_HOST, f"ip -j route get {shlex.quote(us_ip)}").decode("utf-8")
    route = json.loads(out)[0]
    return str(route["dev"])


def apply_sql_wan_40ms() -> dict[str, Any]:
    """Apply 40ms netem delay ONLY on SQL TCP port 5432 from GAC -> US & APAC coordinators.

    Strictly leaves Citracer agent port 8743 and controller port 8750 in prio band 1 (untreated).
    Captures full tc state before and after for network audit.
    """
    dev = detect_gac_vpc_dev()
    us_ip = HOSTS["us-coord-1"]["private_ip"]
    apac_ip = HOSTS["apac-coord-1"]["private_ip"]
    before = remote_cmd(GAC_HOST, f"tc -s -d qdisc show dev {shlex.quote(dev)}").decode("utf-8")
    script = f"""set -eu
DEV={shlex.quote(dev)}
tc qdisc del dev "$DEV" root 2>/dev/null || true
tc qdisc add dev "$DEV" root handle 1: prio bands 3 priomap 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0
tc qdisc add dev "$DEV" parent 1:3 handle 30: netem delay 40ms
tc filter add dev "$DEV" protocol ip parent 1:0 prio 1 u32 match ip dst {shlex.quote(us_ip)}/32 match ip protocol 6 0xff match ip dport 5432 0xffff flowid 1:3
tc filter add dev "$DEV" protocol ip parent 1:0 prio 1 u32 match ip dst {shlex.quote(apac_ip)}/32 match ip protocol 6 0xff match ip dport 5432 0xffff flowid 1:3
"""
    remote_cmd(GAC_HOST, script)
    after_q = remote_cmd(GAC_HOST, f"tc -s -d qdisc show dev {shlex.quote(dev)}").decode("utf-8")
    after_f = remote_cmd(GAC_HOST, f"tc -d filter show dev {shlex.quote(dev)} parent 1:0").decode("utf-8")
    assert "delay 40" in after_q and "1538/0000ffff" in after_f, f"WAN 40ms rule verification failed!\n{after_q}\n{after_f}"
    return {
        "dev": dev,
        "treated_targets": [f"{us_ip}:5432", f"{apac_ip}:5432"],
        "untreated_ports": ["8743 (citracer-agent)", "8750 (citracer-controller)"],
        "before_qdisc": before.splitlines(),
        "after_qdisc": after_q.splitlines(),
        "after_filter": after_f.splitlines(),
    }


def clear_sql_wan_40ms() -> dict[str, Any]:
    """Remove our root prio/netem rule on GAC VPC dev and verify clean restoration."""
    dev = detect_gac_vpc_dev()
    remote_cmd(GAC_HOST, f"tc qdisc del dev {shlex.quote(dev)} root 2>/dev/null || true")
    after_q = remote_cmd(GAC_HOST, f"tc -s -d qdisc show dev {shlex.quote(dev)}").decode("utf-8")
    assert "netem" not in after_q, f"netem still active on {dev}!\n{after_q}"
    return {"dev": dev, "after_qdisc": after_q.splitlines()}


class LiveControllerSession:
    """Context manager holding topology flock + SSH tunnel to Citracer controller."""

    def __init__(self, lock_path: Path):
        self.lock_path = lock_path
        self.lock_fh = None
        self.tunnel = None
        self.ctrl: bench.Controller | None = None

    def __enter__(self) -> "LiveControllerSession":
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_fh = self.lock_path.open("a")
        fcntl.flock(self.lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        args = ssh_base(GAC_HOST)
        self.tunnel = subprocess.Popen(
            [*args[:-1], "-o", "ExitOnForwardFailure=yes", "-N", "-L", f"127.0.0.1:{port}:{HOSTS[GAC_HOST]['private_ip']}:8750", args[-1]]
        )
        self.ctrl = bench.Controller(f"http://127.0.0.1:{port}", ENV["CITRACER_SERVER_TOKEN"])
        for _ in range(30):
            try:
                health = self.ctrl.get("/v1/health")
                if health.get("status") == "ok":
                    return self
            except OSError:
                time.sleep(0.25)
        raise RuntimeError("Citracer controller unreachable through SSH tunnel!")

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.tunnel is not None:
            self.tunnel.terminate()
            try:
                self.tunnel.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.tunnel.kill()
        if self.lock_fh is not None:
            fcntl.flock(self.lock_fh, fcntl.LOCK_UN)
            self.lock_fh.close()

    def execute_and_archive(
        self,
        *,
        run_dir: Path,
        label: str,
        sql: str,
        logical_question_id: str,
        query_variant_id: str,
        session_settings: dict[str, str],
        timeout_seconds: int = 180,
        save_archive: bool = True,
    ) -> dict[str, Any]:
        """Idempotent resumable controller run with intent journal, wait loop, and atomic tarball archive."""
        assert self.ctrl is not None
        run_dir.mkdir(parents=True, exist_ok=True)
        done_marker = run_dir / ("archive.sha256" if save_archive else "warmup.done")
        if done_marker.exists():
            return json.loads((run_dir / "terminal.json").read_text(encoding="utf-8"))

        accepted_path = run_dir / "accepted.json"
        intent_path = run_dir / "intent.json"
        if not accepted_path.exists():
            if intent_path.exists():
                # Reconcile with controller run list before ever re-posting!
                runs = self.ctrl.get("/v1/runs?limit=500").get("runs", [])
                matches = [r for r in runs if r.get("label") == label]
                if len(matches) == 1:
                    atomic_write_json(accepted_path, matches[0])
                elif len(matches) > 1:
                    raise RuntimeError(f"Ambiguous controller runs for label {label}: {len(matches)}")
                else:
                    # Not received by controller — safe to post
                    req = json.loads(intent_path.read_text(encoding="utf-8"))
                    st = self.ctrl.post("/v1/runs", req)
                    atomic_write_json(accepted_path, st)
            else:
                req = {
                    "sql": sql,
                    "target_id": "gac",
                    "label": label,
                    "logical_question_id": logical_question_id,
                    "query_variant_id": query_variant_id,
                    "result_semantics": "ordered",
                    "session_settings": session_settings,
                    "timeout_seconds": timeout_seconds,
                }
                atomic_write_json(intent_path, req)
                st = self.ctrl.post("/v1/runs", req)
                atomic_write_json(accepted_path, st)

        state = json.loads(accepted_path.read_text(encoding="utf-8"))
        rid = state["run_id"]
        while state.get("status") not in ("complete", "failed", "aborted"):
            rev = state.get("revision", 0)
            state = self.ctrl.get(f"/v1/runs/{rid}/wait?after_revision={rev}&timeout_seconds=20")
        atomic_write_json(run_dir / "terminal.json", state)

        if state.get("status") != "complete":
            raise RuntimeError(f"Run {label} ({rid}) terminated with status={state.get('status')}: {state.get('error')}")

        if save_archive:
            tar_tmp = run_dir / "capture.tar.gz.tmp"
            tar_final = run_dir / "capture.tar.gz"
            for att in range(3):
                try:
                    with tar_tmp.open("wb") as out:
                        subprocess.run(
                            [
                                *ssh_base(GAC_HOST),
                                f"GZIP=-1 tar --exclude=./views -C /var/lib/citracer-controller/runs/{shlex.quote(rid)} -czf - .",
                            ],
                            stdout=out,
                            check=True,
                        )
                    break
                except subprocess.CalledProcessError:
                    if att == 2:
                        raise
                    time.sleep(3.0 * (att + 1))
            with tarfile.open(tar_tmp, "r:gz") as tf:
                run_meta = json.load(tf.extractfile("./run.json"))
                assert run_meta["run_id"] == rid
                tr_mem = tf.getmember("./trace/trace-document.json")
                assert tr_mem.size > 0
            tar_tmp.replace(tar_final)
            digest = sha256_bytes(tar_final.read_bytes())
            (run_dir / "archive.sha256").write_text(f"{digest}  capture.tar.gz\n", encoding="utf-8")
            # Verified local copy is now durable & checksummed; prune remote run dir to keep GAC disk safe (<22GB free)
            try:
                self.ctrl.delete(f"/v1/runs/{rid}")
            except Exception:
                pass
        else:
            (run_dir / "warmup.done").write_text(f"{rid}\n", encoding="utf-8")
        return state
