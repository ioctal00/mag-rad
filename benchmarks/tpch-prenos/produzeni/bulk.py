"""After the timed panel, validate bulk SQL traffic between the two workers per region."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import shlex
import time

from scope import D, shared as c
from network import NET, each, latest, hosts

SQL = "SELECT string_agg(md5(i::text), '' ORDER BY i) FROM generate_series(1,32768) AS n(i)"
CLIENT = """import hashlib,json,subprocess,sys
r=subprocess.run(['psql','-X','-w','-qAt','-v','ON_ERROR_STOP=1','-h',sys.argv[1],'-p','5432','-U','postgres','-d','app','-c',sys.argv[2]],check=True,capture_output=True,timeout=15)
print(json.dumps({'stdout_bytes':len(r.stdout),'stdout_sha256':hashlib.sha256(r.stdout).hexdigest()}))
"""


def measure():
    c.assert_lock()
    assert (D / "checkpoint/main.json").is_file()
    if (D / "checkpoint/bulk-control.json").exists():
        return
    ip = hosts()
    meta = c.read(NET / "installed.json")
    text = (
        "".join(
            hashlib.md5(str(i).encode(), usedforsecurity=False).hexdigest()
            for i in range(1, 32769)
        )
        + "\n"
    )
    expected = hashlib.sha256(text.encode()).hexdigest()
    before = latest()

    def transfer(region):
        a, b = region + "-worker-1", region + "-worker-2"
        got = json.loads(
            c.remote(
                a,
                "sudo -u postgres python3 -c "
                + shlex.quote(CLIENT)
                + " "
                + shlex.quote(ip[b])
                + " "
                + shlex.quote(SQL),
            )
        )
        assert got["stdout_sha256"] == expected and got["stdout_bytes"] == len(text)
        return dict(
            region=region, sender=b, receiver=a, sql_field_bytes=len(text) - 1, **got
        )

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(transfer, c.REGIONS))
    time.sleep(2)
    after = latest()
    for r in results:
        for endpoint, peer, kind, field in (
            (r["sender"], r["receiver"], "tx", "sender_bytes"),
            (r["receiver"], r["sender"], "rx", "recipient_bytes"),
        ):
            i = meta[endpoint]["counters"].index(kind + "_" + peer.replace("-", "_"))
            delta = after[endpoint][4][i] - before[endpoint][4][i]
            assert delta >= r["sql_field_bytes"], (endpoint, peer, delta)
            r[field] = delta
    c.write(
        NET / "bulk.json", dict(sql=SQL, before=before, after=after, results=results)
    )
    topology = c.read(D / "initial.json")

    def interface(node):
        result = {}
        for dev in sorted({r["dev"] for r in topology[node]["routes"]}):
            cmd = (
                f'dev={shlex.quote(dev)}; printf "speed_mbps="; cat "/sys/class/net/$dev/speed" 2>/dev/null || echo unknown; '
                'printf "driver="; basename "$(readlink -f "/sys/class/net/$dev/device/driver")"; '
                'if command -v ethtool >/dev/null; then ethtool -k "$dev" | grep -E "^(generic-(receive|segmentation)-offload|tcp-segmentation-offload):" || true; fi'
            )
            result[dev] = c.remote(node, cmd).decode().splitlines()
        return result

    seen = each(interface)
    c.write(NET / "interfaces-end.json", seen)
    if (NET / "interfaces.json").exists():
        assert seen == c.read(NET / "interfaces.json")
    c.mark(
        "bulk-control",
        {"regional_pairs": len(results), "sql_field_bytes_each": len(text) - 1},
    )
