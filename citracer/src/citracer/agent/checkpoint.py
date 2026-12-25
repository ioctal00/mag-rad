"""Local commit point for a stopped node capture, before releasing its remote spool."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, BinaryIO


def sync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save_record(path: Path, value: Any) -> None:
    with tempfile.NamedTemporaryFile(
        "w", dir=path.parent, prefix=f".{path.name}.", encoding="utf-8", delete=False
    ) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(value, handle, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
            temporary.replace(path)
            sync_dir(path.parent)
        finally:
            temporary.unlink(missing_ok=True)


def stream_digest(handle: BinaryIO) -> str:
    hasher = hashlib.sha256()
    for block in iter(lambda: handle.read(1024 * 1024), b""):
        hasher.update(block)
    return hasher.hexdigest()


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return stream_digest(handle)


def file_manifest(directory: Path, *, sync: bool = False) -> dict[str, str]:
    if not directory.is_dir():
        raise ValueError(f"missing capture directory: {directory.name}")
    result = {}
    for path in directory.rglob("*"):
        if path.is_file():
            with path.open("rb") as handle:
                result[path.relative_to(directory).as_posix()] = stream_digest(handle)
                if sync:
                    os.fsync(handle.fileno())
    if sync:
        for child in sorted((p for p in directory.rglob("*") if p.is_dir()), reverse=True):
            sync_dir(child)
        sync_dir(directory)
    return result


def check_artifacts(capture: dict, hashes: dict[str, str]) -> None:
    for entry in capture.get("artifacts", []):
        name = entry["relative_path"]
        if hashes.get(name) != entry["sha256"]:
            raise ValueError(f"capture artifact missing or changed: {name}")


def resume_node(
    output: Path, node: str, capture_id: str, previous: dict | None, retain_archives: bool
) -> dict | None:
    directory = output / node
    if not directory.exists():
        return None
    checkpoint = directory / ".checkpoint.json"
    saved = json.loads(checkpoint.read_bytes()) if checkpoint.exists() else None
    # An older completed acquisition has only the distributed manifest and the
    # checksums reported by its agents. Preserve that evidence when reopening it.
    entry = saved["entry"] if saved is not None else previous
    capture = entry["capture"] if entry else {}
    if capture.get("capture_id") != capture_id or capture.get("node", {}).get("node_id") != node:
        raise ValueError(f"unverified capture directory for {node}: {directory}")
    hashes = file_manifest(directory / capture_id)
    if saved is not None and hashes != saved["files"]:
        raise ValueError(f"checkpoint files changed for {node}")
    check_artifacts(entry["capture"], hashes)
    if saved is None and not entry["capture"].get("artifacts") and not entry.get("archive"):
        raise ValueError(f"no saved checksums for {node}")
    if entry.get("archive"):
        if digest(output / f"{node}.tar.gz") != entry["archive_sha256"]:
            raise ValueError(f"checkpoint archive changed for {node}")
    elif retain_archives:
        raise ValueError(f"the existing checkpoint for {node} did not retain its tar archive")
    return entry
