"""Manage a private, reversible nftables meter on each database host."""

from concurrent.futures import ThreadPoolExecutor
import gzip
import ipaddress
import json
import os
import shlex
import sys
import time

from scope import D, HERE, shared as c

STAGE = "/var/tmp/ct_tpch_sf1_dugi_meter"
UNIT = "ct-tpch-sf1-600-meter.service"
NET = D / "network"


def hosts():
    return {
        n: str(ipaddress.IPv4Address(h["private_ip"])) for n, h in c.config()[2].items()
    }


def each(fn):
    with ThreadPoolExecutor(max_workers=10) as ex:
        return dict(ex.map(lambda n: (n, fn(n)), sorted(hosts())))


def clocks(tag):
    def get(n):
        samples = []
        for _ in range(5):
            a = time.time()
            remote = float(c.remote(n, "date +%s.%N"))
            b = time.time()
            samples.append([a, remote, b])
        assert (
            c.remote(n, "timedatectl show -p NTPSynchronized --value").strip() == b"yes"
        )
        return samples

    c.write(NET / f"clock-{tag}.json", each(get))


def start():
    peers = hosts()
    NET.mkdir(parents=True, exist_ok=True)

    def node(n):
        local_peers = {k: v for k, v in peers.items() if n != k}
        # Only the fixed campaign path can be reused, with its original ownership token.
        c.remote(
            n,
            f'set -eu; if mkdir -m 700 {STAGE} 2>/dev/null; then echo {c.OWNER} > {STAGE}/OWNER; fi; test "$(cat {STAGE}/OWNER)" = {c.OWNER}',
        )
        for name, data in [
            ("meter.py", (HERE / "meter.py").read_bytes()),
            ("peers.json", json.dumps(local_peers, sort_keys=True).encode()),
        ]:
            c.remote(
                n,
                f"set -eu; cd {STAGE}; cat > {name}.partial; if test -f {name}; then cmp {name} {name}.partial; fi; mv {name}.partial {name}",
                data,
            )
        result = json.loads(c.remote(n, f"python3 {STAGE}/meter.py setup"))
        c.remote(
            n,
            f"if ! systemctl is-active --quiet {UNIT}; then systemd-run --quiet --collect --unit={UNIT} --property=RuntimeMaxSec=10800 /usr/bin/python3 {STAGE}/meter.py sample; fi; systemctl is-active --quiet {UNIT}",
        )
        return result

    stats = each(node)
    if (NET / "installed.json").exists():
        assert stats == c.read(NET / "installed.json")
    c.write(NET / "installed.json", stats)
    c.write(NET / "hosts.json", peers)
    clocks("start")
    c.mark("meter", {"hosts": len(peers), "counters_per_host": 18})


def latest():
    return each(
        lambda n: json.loads(
            c.remote(
                n,
                f"systemctl is-active --quiet {UNIT} && tail -1 {STAGE}/samples.jsonl",
            )
        )
    )


def endpoints():
    ip = hosts()
    fdw = json.loads(
        c.sql(
            c.GAC,
            "SELECT json_object_agg(srvname,(SELECT json_object_agg(option_name,option_value) FROM pg_options_to_table(srvoptions) WHERE option_name IN ('host','port'))) FROM pg_foreign_server",
        )
    )
    grids = {}
    for region, n in zip(c.REGIONS, c.COORDS):
        assert fdw[region + "_citus"] == {"host": ip[n], "port": "5432"}
        grid = json.loads(
            c.sql(
                n,
                "SELECT json_agg(json_build_array(nodename,nodeport,groupid)) FROM pg_dist_node WHERE isactive",
            )
        )
        assert {r[0] for r in grid} == {
            ip[n],
            ip[f"{region}-worker-1"],
            ip[f"{region}-worker-2"],
        }
        assert all(r[1] == 5432 for r in grid)
        grids[n] = grid
    c.write(NET / "endpoints.json", dict(fdw=fdw, citus=grids))


def calibrate():
    endpoints()
    ip = hosts()
    installed = c.read(NET / "installed.json")
    time.sleep(2)
    before = latest()
    links = []
    for region, coord in zip(c.REGIONS, c.COORDS):
        w1, w2 = f"{region}-worker-1", f"{region}-worker-2"
        links.extend([(c.GAC, coord), (coord, w1), (coord, w2), (w1, w2)])
    for src, dst in links:
        c.remote(src, f"pg_isready -q -h {ip[dst]} -p 5432 -t 3")
    time.sleep(2)
    after = latest()
    controls = []
    for a, b in links:
        for src, dst in [(a, b), (b, a)]:
            tx = installed[src]["counters"].index("tx_" + dst.replace("-", "_"))
            rx = installed[dst]["counters"].index("rx_" + src.replace("-", "_"))
            out = after[src][4][tx] - before[src][4][tx]
            received = after[dst][4][rx] - before[dst][4][rx]
            assert out > 0 and received > 0, (src, dst, out, received)
            controls.append(
                dict(source=src, destination=dst, tx_bytes=out, rx_bytes=received)
            )
    c.write(NET / "calibration.json", dict(before=before, after=after, checks=controls))
    c.mark("meter-control", {"directions": len(controls), "both_ends": True})


def stop():
    clocks("end")

    def node(n):
        dest = NET / (n + ".jsonl.gz")
        receipt = NET / (n + "-restored.json")
        if receipt.exists():
            assert c.sha(dest) == c.read(receipt)["samples_sha256"]
            return c.read(receipt)
        c.remote(
            n,
            f'set -eu; test "$(cat {STAGE}/OWNER)" = {c.OWNER}; if systemctl is-active --quiet {UNIT}; then systemctl stop {UNIT}; fi',
        )
        raw = c.remote(n, f"gzip -c {STAGE}/samples.jsonl", timeout=180)
        rows = gzip.decompress(raw).splitlines()
        assert rows and all(len(json.loads(r)) == 6 for r in rows)
        tmp = dest.with_suffix(".partial")
        tmp.write_bytes(raw)
        os.replace(tmp, dest)
        previous = c.read(NET / "installed.json")[n]["original"]
        actual = c.remote(n, f"python3 {STAGE}/meter.py remove").decode().strip()
        assert previous == actual
        result = dict(
            host=n,
            samples=len(rows),
            samples_sha256=c.sha(dest),
            restored_rules_sha256=actual,
        )
        c.write(receipt, result)
        return result

    restored = each(node)

    def clean(n):
        quoted = shlex.quote(STAGE)
        c.remote(
            n,
            f'set -eu; if test -d {quoted}; then cd {quoted}; test "$(cat OWNER)" = {c.OWNER}; rm -f -- meter.py peers.json samples.jsonl original.sha256 table.sha256; test -z "$(find . -mindepth 1 ! -name OWNER -print -quit)"; rm OWNER; cd /; rmdir {quoted}; fi',
        )

    each(clean)
    c.write(NET / "restored.json", restored)
    c.mark("meter-restored", {"nodes": len(restored)})


if __name__ == "__main__":
    c.assert_lock()
    {"start": start, "calibrate": calibrate, "stop": stop}[sys.argv[1]]()
