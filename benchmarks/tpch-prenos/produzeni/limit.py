"""Temporarily expose a 600 s GAC target using two read-only systemd bind mounts."""

import hashlib
import io
import json
import sys
import tarfile

from scope import D, shared as c

NODE = c.GAC
SERVICE = "citracer-controller"
BASE = "/run/ct_tpch_sf1_dugi_controller"
DROP_DIR = "/run/systemd/system/citracer-controller.service.d"
DROP = DROP_DIR + "/90-ct-tpch-sf1-dugi.conf"
CFG = "/etc/citracer-controller/controller.json"
CODE = "/opt/citracer-controller/src/citracer/control/config.py"
PUB = D / "controller-limit"
PRIVATE = D / "private-controller"
OVERRIDE = f"[Service]\nBindReadOnlyPaths={BASE}/controller.json:{CFG}\nBindReadOnlyPaths={BASE}/config.py:{CODE}\n"


def bytes_sha(data):
    return hashlib.sha256(data).hexdigest()


def status():
    key, t, hosts = c.config()
    with c.controller(key, hosts[NODE], t) as api:
        runs = api("/v1/runs?limit=500")["runs"]
        if any(r["status"] in ("queued", "running") for r in runs):
            raise RuntimeError("Controller busy; a restart must wait")
        return {
            v["target_id"]: v["max_query_seconds"] for v in api("/v1/system")["targets"]
        }


def apply():
    limits = status()
    PUB.mkdir(parents=True, exist_ok=True)
    PRIVATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not (PUB / "original.json").exists():
        c.remote(NODE, f"test ! -e {DROP} && test ! -e {BASE}")
        assert set(limits.values()) == {300}
        raw = c.remote(NODE, f"tar -C / -czf - {CFG[1:]} {CODE[1:]}")
        (PRIVATE / "original.tar.gz").write_bytes(raw)
        (PRIVATE / "original.tar.gz").chmod(0o600)
        with tarfile.open(fileobj=io.BytesIO(raw)) as a:
            config = a.extractfile(CFG[1:]).read()
            code = a.extractfile(CODE[1:]).read()
        c.write(
            PUB / "original.json",
            dict(
                limits=limits,
                config_sha256=bytes_sha(config),
                code_sha256=bytes_sha(code),
            ),
        )
    with tarfile.open(PRIVATE / "original.tar.gz") as a:
        config = json.load(a.extractfile(CFG[1:]))
        code = a.extractfile(CODE[1:]).read().decode()
    for target in config["targets"]:
        if target["target_id"] == "gac":
            target["max_query_seconds"] = 600
    subs = [
        (
            "MAX_QUERY_SECONDS = 300.0",
            "DEFAULT_QUERY_SECONDS = 300.0\nMAX_QUERY_SECONDS = 600.0",
        ),
        (
            "max_query_seconds: float = MAX_QUERY_SECONDS",
            "max_query_seconds: float = DEFAULT_QUERY_SECONDS",
        ),
        (
            'item.get("max_query_seconds", MAX_QUERY_SECONDS)',
            'item.get("max_query_seconds", DEFAULT_QUERY_SECONDS)',
        ),
    ]
    for left, right in subs:
        assert code.count(left) == 1
        code = code.replace(left, right)
    compile(code, CODE, "exec")
    files = {
        "config.py": code.encode(),
        "controller.json": (json.dumps(config, indent=2) + "\n").encode(),
    }
    c.remote(
        NODE,
        f'set -eu; if mkdir -m 750 {BASE} 2>/dev/null; then echo {c.OWNER} > {BASE}/OWNER; fi; test "$(cat {BASE}/OWNER)" = {c.OWNER}; chgrp citracer_controller {BASE}',
    )
    for n, data in files.items():
        dest = BASE + "/" + n
        c.remote(
            NODE,
            f"set -eu; umask 077; cat > {dest}.partial; chown root:citracer_controller {dest}.partial; chmod {640 if n.endswith('json') else 644} {dest}.partial; mv {dest}.partial {dest}",
            data,
        )
    c.remote(
        NODE,
        f"set -eu; mkdir -p {DROP_DIR}; if test -e {DROP}; then test \"$(sha256sum {DROP} | cut -d' ' -f1)\" = {bytes_sha(OVERRIDE.encode())}; fi; cat > {DROP}; systemctl daemon-reload; systemctl restart {SERVICE}",
        OVERRIDE.encode(),
    )
    observed = status()
    assert observed == {**c.read(PUB / "original.json")["limits"], "gac": 600.0}
    c.write(
        PUB / "active.json",
        dict(
            limits=observed,
            config_sha256=bytes_sha(files["controller.json"]),
            code_sha256=bytes_sha(files["config.py"]),
            dropin_sha256=bytes_sha(OVERRIDE.encode()),
        ),
    )
    c.mark("controller-600", dict(limits=observed))


def restore():
    orig = c.read(PUB / "original.json")
    status()
    c.remote(
        NODE,
        f"set -eu; if test -e {DROP}; then test \"$(sha256sum {DROP} | cut -d' ' -f1)\" = {bytes_sha(OVERRIDE.encode())}; rm -- {DROP}; systemctl daemon-reload; systemctl restart {SERVICE}; fi",
    )
    current = status()
    assert current == orig["limits"]
    for path, key in [(CFG, "config_sha256"), (CODE, "code_sha256")]:
        got = (
            c.remote(
                NODE,
                f"pid=$(systemctl show -p MainPID --value {SERVICE}); sha256sum {path} /proc/$pid/root{path}",
            )
            .decode()
            .splitlines()
        )
        assert all(s.split()[0] == orig[key] for s in got)
    c.remote(
        NODE,
        f'set -eu; if test -d {BASE}; then cd {BASE}; test "$(cat OWNER)" = {c.OWNER}; rm -- controller.json config.py OWNER; cd /; rmdir {BASE}; fi; rmdir --ignore-fail-on-non-empty {DROP_DIR} 2>/dev/null || true',
    )
    c.write(PUB / "restored.json", orig)
    c.mark("controller-restored", dict(limits=current))


if __name__ == "__main__":
    c.assert_lock()
    {"apply": apply, "restore": restore}[sys.argv[1]]()
