"""Host-side PostgreSQL packet/byte counters. No packet contents are collected."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

TABLE = "ct_tpch_600_v1"
OWNER = "citracer-tpch-SF1-600s-net-20261129"
ROOT = Path(__file__).resolve().parent


def nft(*args, data=None):
    return subprocess.run(["nft", *args], input=data, text=True, check=True, capture_output=True).stdout


def inventory():
    return json.loads((ROOT / "peers.json").read_text())


def counter_names():
    return [f"{direction}_{node.replace('-', '_')}" for direction in ("tx", "rx") for node in sorted(inventory())]


def setup():
    peers = inventory()
    existing = json.loads(nft("-j", "list", "tables"))["nftables"]
    present = any(o.get("table", {}).get("family") == "ip" and o["table"]["name"] == TABLE for o in existing)
    digest = ROOT / "table.sha256"
    if not present:
        if digest.exists():
            raise RuntimeError("Counter table vanished within an existing measurement")
        baseline = nft("-s", "list", "ruleset")
        orig = ROOT / "original.sha256"
        if orig.exists():
            assert orig.read_text() == hashlib.sha256(baseline.encode()).hexdigest()
        else:
            orig.write_text(hashlib.sha256(baseline.encode()).hexdigest())
        rules = [f'add table ip {TABLE} {{ comment "{OWNER}"; }}']
        for direction, hook, adr in (("tx","output","daddr"),("rx","input","saddr")):
            rules += [f"add chain ip {TABLE} {direction}_sql",
                f"add chain ip {TABLE} {hook}_meter {{ type filter hook {hook} priority -10; policy accept; }}",
                f"add rule ip {TABLE} {hook}_meter tcp sport 5432 goto {direction}_sql",
                f"add rule ip {TABLE} {hook}_meter tcp dport 5432 goto {direction}_sql"]
            for node, addr in sorted(peers.items()):
                name = direction + "_" + node.replace("-", "_")
                rules += [f"add counter ip {TABLE} {name}",
                          f"add rule ip {TABLE} {direction}_sql ip {adr} {addr} counter name {name}"]
        script = "\n".join(rules) + "\n"
        nft("-c", "-f", "-", data=script)
        nft("-f", "-", data=script)
    definition = nft("-s", "list", "table", "ip", TABLE)
    if f'comment "{OWNER}"' not in definition:
        raise RuntimeError("Unexpected table owner")
    checksum = hashlib.sha256(definition.encode()).hexdigest()
    if digest.exists():
        assert checksum == digest.read_text()
    else:
        assert (ROOT / "original.sha256").is_file()
        digest.write_text(checksum)
    print(json.dumps({"table":checksum,"original":(ROOT/"original.sha256").read_text(),"counters":counter_names()}))


def sample():
    names = counter_names()
    path = ROOT / "samples.jsonl"
    tick = int(time.time()) + 1
    with path.open("a", buffering=1) as out:
        while True:
            time.sleep(max(0, tick - time.time()))
            before = time.time_ns()
            mono = time.monotonic_ns()
            doc = json.loads(nft("-j", "list", "table", "ip", TABLE))
            after = time.time_ns()
            counters = {c["name"]: c for o in doc["nftables"] if (c := o.get("counter"))}
            if set(counters) != set(names):
                raise RuntimeError("Incomplete counter grid")
            out.write(json.dumps([tick,before,after,mono,[counters[n]["bytes"] for n in names],
                                  [counters[n]["packets"] for n in names]],separators=(",",":")) + "\n")
            if tick % 10 == 0:
                os.fsync(out.fileno())
            tick = max(tick+1,int(time.time())+1)


def remove():
    if (ROOT / "table.sha256").exists():
        tables = json.loads(nft("-j", "list", "tables"))["nftables"]
        if any(o.get("table", {}).get("family") == "ip" and o["table"]["name"] == TABLE for o in tables):
            current = nft("-s", "list", "table", "ip", TABLE)
            assert f'comment "{OWNER}"' in current and hashlib.sha256(current.encode()).hexdigest() == (ROOT/"table.sha256").read_text()
            nft("delete", "table", "ip", TABLE)
    actual = hashlib.sha256(nft("-s", "list", "ruleset").encode()).hexdigest()
    assert actual == (ROOT/"original.sha256").read_text(), "Other nftables changed since the start"
    print(actual)


if __name__ == "__main__":
    {"setup":setup, "sample":sample, "remove":remove}[sys.argv[1]]()
