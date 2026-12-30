"""Upareni online panel. Parametri su određeni u PROTOKOL.md."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import random
import shlex
import socket
import subprocess
import time
import urllib.request

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SQL_DIR = ROOT / "benchmarks/baseline/sql/queries"
SCENARIOS = {"fdw": ("large-fdw-flow.sql", "4MB"), "gac": ("gac-heavy-finalization.sql", "64kB"),
             "fdw_pgbench": ("large-fdw-flow.sql", "4MB")}
SEED = 20261129
BLOCKS = 12


def save(path, doc):
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def schedule():
    rng = random.Random(SEED)
    orders = {}
    for scenario in SCENARIOS:
        starts = ["idle", "full"] * (BLOCKS // 2)
        rng.shuffle(starts)
        orders[scenario] = ["idle"] + starts
    rows = []
    for block in range(BLOCKS + 1):
        scenarios = list(SCENARIOS)
        rng.shuffle(scenarios)
        for scenario in scenarios:
            first = orders[scenario][block]
            for arm in (first, "full" if first == "idle" else "idle"):
                rows.append(dict(block=block, scenario=scenario, arm=arm))
    return rows


def config():
    values = {}
    path = Path.home() / ".config/master-regimes-infra/env"
    for line in path.read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            key, val = line.removeprefix("export ").split("=", 1)
            parts = shlex.split(val, comments=True)
            if len(parts) == 1:
                values[key.strip()] = parts[0]
    key = Path(os.path.expanduser(values["MASTER_REGIMES_SSH_PRIVATE_KEY_FILE"]))
    hosts = {}
    groups = json.loads((ROOT / "infra/ansible/inventory/generated.json").read_text())["all"]["children"]
    for group in ("db_nodes", "analytics_clients"):
        hosts.update(groups[group]["hosts"])
    return key, values["CITRACER_SERVER_TOKEN"], hosts


def ssh(key, host):
    return ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o",
            "IdentitiesOnly=yes", "-o", "ConnectTimeout=8", "-i", str(key), "root@" + host]


def snapshot(key, hosts):
    query = """SELECT json_object_agg(name,setting) FROM pg_settings WHERE name IN
    ('shared_preload_libraries','track_io_timing','work_mem','citracer.enabled','citracer.capture_timing',
    'citracer.capture_buffers','citracer.capture_executor_segments','citracer.capture_tcp_info',
    'citracer.spool_fsync','citracer.queue_slots','citracer.flush_coalesce','citracer.flush_interval',
    'citracer.capture_citus_control','server_version','jit','max_parallel_workers_per_gather')"""
    clients = "SELECT count(*) FROM pg_stat_activity WHERE backend_type='client backend' AND state <> 'idle' AND pid <> pg_backend_pid()"
    def probe(item):
        node, h = item
        cmd = ("set -e; sha256sum /usr/lib/postgresql/18/lib/citracer_pg.so; "
               "tc qdisc show; echo NODE_SETTINGS; sudo -u postgres psql -XAtc " + shlex.quote(query)
               + "; sudo -u postgres psql -XAtc " + shlex.quote(clients))
        raw = subprocess.check_output([*ssh(key, h["ansible_host"]), cmd], text=True, timeout=30)
        net, settings = raw.split("NODE_SETTINGS\n")
        gucs, active = settings.splitlines()
        return node, dict(so_sha256=net.split()[0], qdisc=net.splitlines()[1:],
                          netem_count=net.count("netem"), active_clients=int(active), gucs=json.loads(gucs))
    with ThreadPoolExecutor(max_workers=10) as workers:
        return dict(workers.map(probe, sorted(hosts.items())))


def validate_snapshot(nodes, historical):
    if set(nodes) != set(historical):
        raise ValueError("Skup čvorova se promijenio.")
    for name, node in nodes.items():
        old = historical[name]
        if node["active_clients"] or node["netem_count"] or old["so_sha256"] != node["so_sha256"]:
            raise ValueError(f"Početno ili završno stanje čvora {name} odstupa.")
        if any(node["gucs"].get(k) != v for k, v in old["gucs"].items()):
            raise ValueError(f"Postavke čvora {name} odstupaju od prethodnog panela.")


@contextmanager
def controller(key, gac, token):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    opts = ssh(key, gac["ansible_host"])
    tunnel = subprocess.Popen([*opts[:-1], "-N", "-o", "ExitOnForwardFailure=yes", "-L",
                               f"127.0.0.1:{port}:{gac['private_ip']}:8750", opts[-1]])
    def api(path, doc=None):
        req = urllib.request.Request(f"http://127.0.0.1:{port}" + path,
                                     data=None if doc is None else json.dumps(doc).encode(),
                                     headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=50) as response:
            return json.load(response)
    try:
        for _ in range(30):
            try:
                api("/v1/health")
                break
            except OSError:
                time.sleep(.4)
        else:
            raise RuntimeError("Kontroler nije dostupan.")
        yield api
    finally:
        tunnel.terminate()
        tunnel.wait(timeout=10)


def remote(key, gac, action, params):
    payload = base64.b64encode(json.dumps(params).encode()).decode()
    source = (HERE / "remote.py").read_text()
    inside = ("set -a; . /etc/citracer-controller/controller.env; set +a; exec python3 -c "
              + shlex.quote(source) + " " + action + " " + payload)
    return [*ssh(key, gac["ansible_host"]), "sudo -u citracer_controller sh -c " + shlex.quote(inside)]


def full(api, key, gac, params, query):
    start = time.monotonic()
    state = api("/v1/runs", dict(target_id="gac", label=params["label"], logical_question_id=query,
                                  query_variant_id="paired-overhead", sql=params["sql"],
                                  session_settings={"work_mem": params["memory"]}, timeout_seconds=90))
    run_id = state["run_id"]
    while state["status"] not in ("complete", "failed", "aborted"):
        state = api(f"/v1/runs/{run_id}/wait?after_revision={state.get('revision', 0)}&timeout_seconds=20")
    end = time.monotonic()
    if state["status"] != "complete":
        raise RuntimeError((run_id, state["status"]))
    ex = state["execution"]
    result = {k: ex[k] for k in ("started_at_unix", "finished_at_unix", "duration_ms", "result_sha256", "result_row_count")}
    diag = json.loads(subprocess.check_output(remote(key, gac, "inspect", {"id": run_id}), text=True, timeout=30))
    return dict(**result, **diag, run_id=run_id, e2e_ms=(end-start)*1000)


def run_row(api, key, gac, row, label):
    filename, mem = SCENARIOS[row["scenario"]]
    params = dict(sql=(SQL_DIR / filename).read_text(), memory=mem, label=label)
    bg = None
    try:
        if row["scenario"] == "fdw_pgbench":
            bg = subprocess.Popen(remote(key, gac, "background", {"label":label}), stdout=subprocess.PIPE, text=True)
            if bg.stdout.readline().strip() != "READY":
                raise RuntimeError("Pozadina nije započela.")
        if row["arm"] == "idle":
            data = json.loads(subprocess.check_output(remote(key, gac, "direct", params), text=True, timeout=115))
        else:
            data = full(api, key, gac, params, filename)
        if bg is not None:
            tail, _ = bg.communicate(timeout=50)
            if bg.returncode:
                raise RuntimeError(f"pgbench se završio kodom {bg.returncode}")
            data["background"] = json.loads(tail)
        return data
    finally:
        if bg is not None and bg.poll() is None:
            bg.communicate(timeout=55)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    out = parser.parse_args().out
    out.mkdir(parents=True, exist_ok=False)
    key, token, hosts = config()
    gac = hosts["eu-analytics-1"]
    old = ROOT / "dokazi/01-tehnicka-validacija/overhead-panel-v2/sql-panel"
    historical = json.loads((old / "preflight.json").read_text())["nodes"]
    refs = {r["query"]: (r["result_sha256"], r["result_row_count"]) for r in json.loads((old / "records.json").read_text())}
    rows = schedule()
    save(out / "raspored.json", rows)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    save(out / "identitet.json", dict(utc=stamp, seed=SEED, git=subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip(),
         files={str(p.relative_to(ROOT)): sha(p) for p in [HERE / "PROTOKOL.md", Path(__file__).resolve(),
                  HERE / "remote.py", *(SQL_DIR / f for f, _ in SCENARIOS.values())]}))
    initial = snapshot(key, hosts)
    save(out / "pocetno.json", initial)
    validate_snapshot(initial, historical)
    try:
        with controller(key, gac, token) as api, (out / "izvrsenja.jsonl").open("x", buffering=1) as stream:
            for idx, row in enumerate(rows):
                label = f"rev-{stamp}-{idx}"
                print(idx+1, "/", len(rows), row, flush=True)
                result = run_row(api, key, gac, row, label)
                stream.write(json.dumps(dict(**row, label=label, **result)) + "\n")
                ref = refs["gac_finalize" if row["scenario"]=="gac" else "fdw_flow"]
                if ref != (result["result_sha256"], result["result_row_count"]):
                    raise ValueError("Rezultat odstupa od arhiviranog SQL rezultata.")
                if row["arm"]=="full" and (result["capture_quality"]!="complete" or result["queue_loss"] or not result["queue_records"]):
                    raise ValueError("Snimak je nepotpun.")
                if "background" in result:
                    bg = result["background"]
                    if not bg["start_unix"] <= result["started_at_unix"] < result["finished_at_unix"] <= bg["end_unix"]:
                        raise ValueError("Cijeli SQL interval mora biti obuhvaćen pozadinom.")
    finally:
        final = snapshot(key, hosts)
        save(out / "zavrsno.json", final)
        validate_snapshot(final, historical)


if __name__ == "__main__":
    main()
