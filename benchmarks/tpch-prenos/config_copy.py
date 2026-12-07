"""Store PG configuration bytes privately and compare their individual digests at handover."""

from concurrent.futures import ThreadPoolExecutor
import tarfile
import hashlib
import os
import subprocess
import sys
from common import D, assert_lock, config, conn, mark, read, sha, write


def run(phase):
    assert_lock()
    dst = D / "private-config" / phase
    dst.mkdir(parents=True, exist_ok=True, mode=0o700)
    (D / "private-config").chmod(0o700)

    def host(n):
        path = dst / (n + ".tar.gz")
        if not path.exists():
            tmp = path.with_suffix(".partial")
            command = """set -eu; cd /; test -r etc/postgresql/18/main/postgresql.conf; test -r var/lib/postgresql/18/main/postgresql.auto.conf; { find -L etc/postgresql/18/main -type f -name '*.conf'; echo var/lib/postgresql/18/main/postgresql.auto.conf; } | LC_ALL=C sort | tar -czhf - -T -"""
            with tmp.open("wb") as f:
                os.chmod(tmp, 0o600)
                subprocess.run([*conn(n), command], stdout=f, check=True, timeout=60)
            tmp.replace(path)
        with tarfile.open(path) as ar:
            return n, {
                m.name: hashlib.sha256(ar.extractfile(m).read()).hexdigest()
                for m in ar
                if m.isfile()
            }

    with ThreadPoolExecutor(max_workers=10) as ex:
        manifest = dict(ex.map(host, config()[2]))
    write(dst / "sha256.json", manifest)
    if phase == "end" and manifest != read(D / "private-config/start/sha256.json"):
        raise RuntimeError("PG config files changed")
    mark(
        "config-" + phase,
        {
            "nodes": len(manifest),
            "source_files": sum(map(len, manifest.values())),
            "manifest_sha256": sha(dst / "sha256.json"),
        },
    )


if __name__ == "__main__":
    run(sys.argv[1])
