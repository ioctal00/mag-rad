"""Checkpoint the live cluster and rebuild the previously removed SF=1 population."""

from scope import BASE, D, ORIGINAL, shared as c
import runpy
import sys


def existing_script(name, *args):
    argv = sys.argv
    try:
        sys.argv = [str(BASE / name), *args]
        runpy.run_path(str(BASE / name), run_name="__main__")
    finally:
        sys.argv = argv


def prepare():
    c.assert_lock()
    if not (D / "checkpoint/initial.json").exists():
        existing_script("checkpoint.py", "initial")
    from checkpoint import stable

    if stable(c.read(D / "initial.json")) != stable(c.read(ORIGINAL / "restored.json")):
        raise RuntimeError("Cluster differs from the previous handover")
    if not (D / "checkpoint/config-start.json").exists():
        existing_script("config_copy.py", "start")
    if not (D / "tables").exists():
        (D / "tables").symlink_to(ORIGINAL / "tables", target_is_directory=True)
    for name, digest in c.read(ORIGINAL / "source-tables.json").items():
        assert c.sha(D / "tables" / name) == digest
    if not (D / "checkpoint/loaded.json").exists():
        existing_script("load.py")
    assert c.read(D / "population.json") == c.read(ORIGINAL / "population.json")
    c.mark("population-matched", {"sha256": c.sha(D / "population.json")})


if __name__ == "__main__":
    prepare()
