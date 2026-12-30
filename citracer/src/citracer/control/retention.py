from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ACTIVE_RUN_STATUSES = frozenset({"queued", "running"})
TERMINAL_RUN_STATUSES = frozenset({"complete", "failed", "aborted", "expired"})

_RUN_ID_TIMESTAMP_RE = re.compile(
    r"^([0-9]{4})([0-9]{2})([0-9]{2})T([0-9]{2})([0-9]{2})([0-9]{2})\.([0-9]{6})Z--"
)
_BYTE_SIZE_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([A-Za-z]{0,3})\s*$")
_BYTE_MULTIPLIERS: dict[str, int] = {
    "": 1,
    "b": 1,
    "k": 1024,
    "kb": 1000,
    "kib": 1024,
    "m": 1024**2,
    "mb": 1000**2,
    "mib": 1024**2,
    "g": 1024**3,
    "gb": 1000**3,
    "gib": 1024**3,
    "t": 1024**4,
    "tb": 1000**4,
    "tib": 1024**4,
}


@dataclass(frozen=True)
class StorageRetentionPolicy:
    """Automatic pruning thresholds for terminal controller runs.

    All fields default to ``None`` (disabled) for backwards compatibility.
    """

    max_stored_runs: int | None = None
    max_store_bytes: int | None = None
    run_retention_seconds: float | None = None
    min_free_bytes: int | None = None

    def __post_init__(self) -> None:
        if self.max_stored_runs is not None:
            if isinstance(self.max_stored_runs, bool) or not isinstance(self.max_stored_runs, int):
                raise ValueError("max_stored_runs must be an integer >= 1")
            if self.max_stored_runs < 1:
                raise ValueError("max_stored_runs must be >= 1")
        if self.max_store_bytes is not None:
            if isinstance(self.max_store_bytes, bool) or not isinstance(self.max_store_bytes, int):
                raise ValueError("max_store_bytes must be an integer >= 1")
            if self.max_store_bytes < 1:
                raise ValueError("max_store_bytes must be >= 1")
        if self.run_retention_seconds is not None:
            if isinstance(self.run_retention_seconds, bool) or not isinstance(
                self.run_retention_seconds, (int, float)
            ):
                raise ValueError("run_retention_seconds must be a finite number > 0")
            value = float(self.run_retention_seconds)
            if not math.isfinite(value) or value <= 0.0:
                raise ValueError("run_retention_seconds must be > 0")
            object.__setattr__(self, "run_retention_seconds", value)
        if self.min_free_bytes is not None:
            if isinstance(self.min_free_bytes, bool) or not isinstance(self.min_free_bytes, int):
                raise ValueError("min_free_bytes must be an integer >= 0")
            if self.min_free_bytes < 0:
                raise ValueError("min_free_bytes must be >= 0")

    @property
    def is_enabled(self) -> bool:
        return any(
            item is not None
            for item in (
                self.max_stored_runs,
                self.max_store_bytes,
                self.run_retention_seconds,
                self.min_free_bytes,
            )
        )

    @classmethod
    def from_config(cls, config: Any) -> StorageRetentionPolicy:
        return cls(
            max_stored_runs=getattr(config, "max_stored_runs", None),
            max_store_bytes=getattr(config, "max_store_bytes", None),
            run_retention_seconds=getattr(config, "run_retention_seconds", None),
            min_free_bytes=getattr(config, "min_free_bytes", None),
        )


# Recommended production retention policy for ~35-40 GB controller volumes:
# keep up to 250 terminal runs, cap runs/ at 8 GiB, expire terminal runs after
# 14 days, and maintain at least a 4 GiB filesystem free-space floor.
DEFAULT_PRODUCTION_POLICY = StorageRetentionPolicy(
    max_stored_runs=250,
    max_store_bytes=8 * 1024**3,
    run_retention_seconds=14 * 86_400.0,
    min_free_bytes=4 * 1024**3,
)


@dataclass
class _RunEntry:
    run_id: str
    path: Path
    category: str  # "active" | "terminal" | "malformed"
    status: str | None
    size_bytes: int
    age_timestamp: float | None
    sort_timestamp: float | None


def storage_usage_summary(runs_dir: Path) -> dict[str, int]:
    """Summarize run counts, stored bytes, and filesystem capacity for ``runs_dir``."""
    runs_dir = Path(runs_dir)
    entries, extra_bytes = _scan_runs(runs_dir)
    disk = _safe_disk_usage(runs_dir)
    active_count = sum(entry.category == "active" for entry in entries)
    terminal_count = sum(entry.category == "terminal" for entry in entries)
    total_size = extra_bytes + sum(entry.size_bytes for entry in entries)
    return {
        "run_count": len(entries),
        "active_run_count": active_count,
        "terminal_run_count": terminal_count,
        "total_size_bytes": total_size,
        "fs_free_bytes": int(disk.free),
        "fs_total_bytes": int(disk.total),
    }


def enforce_retention(
    runs_dir: Path,
    policy: StorageRetentionPolicy,
    *,
    protect_run_ids: set[str] | frozenset[str] | None = None,
    now_unix: float | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Enforce TTL, run-count, byte-budget, and free-space limits on ``runs_dir``.

    Active (``queued``, ``running``), protected, and malformed/unreadable run
    directories are never deleted.
    """
    runs_dir = Path(runs_dir)
    protected = frozenset(protect_run_ids or ())
    now = float(now_unix) if now_unix is not None else time.time()

    if not runs_dir.is_dir():
        return {
            "evicted_run_ids": [],
            "evicted_count": 0,
            "freed_bytes": 0,
            "remaining_runs": 0,
            "remaining_bytes": 0,
        }

    initial_free_bytes = (
        int(_safe_disk_usage(runs_dir).free) if policy.min_free_bytes is not None else 0
    )
    entries, extra_bytes = _scan_runs(runs_dir)
    remaining_runs = len(entries)
    remaining_bytes = extra_bytes + sum(entry.size_bytes for entry in entries)
    remaining_terminal_count = sum(entry.category == "terminal" for entry in entries)

    candidates = sorted(
        (
            entry
            for entry in entries
            if entry.category == "terminal" and entry.run_id not in protected
        ),
        key=_terminal_sort_key,
    )

    evicted_run_ids: list[str] = []
    freed_bytes = 0

    def evict(entry: _RunEntry) -> bool:
        nonlocal remaining_runs, remaining_bytes, remaining_terminal_count, freed_bytes
        if not dry_run:
            try:
                shutil.rmtree(entry.path)
            except FileNotFoundError:
                pass
        evicted_run_ids.append(entry.run_id)
        freed_bytes += entry.size_bytes
        remaining_runs = max(0, remaining_runs - 1)
        remaining_bytes = max(0, remaining_bytes - entry.size_bytes)
        remaining_terminal_count = max(0, remaining_terminal_count - 1)
        return True

    # 1. TTL eviction (run_retention_seconds)
    if policy.run_retention_seconds is not None:
        cutoff = now - policy.run_retention_seconds
        survivors: list[_RunEntry] = []
        for candidate in candidates:
            effective_ts = (
                candidate.age_timestamp
                if candidate.age_timestamp is not None
                else candidate.sort_timestamp
            )
            if effective_ts is not None and effective_ts < cutoff:
                evict(candidate)
            else:
                survivors.append(candidate)
        candidates = survivors

    # 2. Count cap (max_stored_runs)
    if policy.max_stored_runs is not None:
        idx = 0
        while remaining_terminal_count > policy.max_stored_runs and idx < len(candidates):
            evict(candidates[idx])
            idx += 1
        candidates = candidates[idx:]

    # 3. Store byte cap (max_store_bytes)
    if policy.max_store_bytes is not None:
        idx = 0
        while remaining_bytes > policy.max_store_bytes and idx < len(candidates):
            evict(candidates[idx])
            idx += 1
        candidates = candidates[idx:]

    # 4. Filesystem free-space floor (min_free_bytes)
    if policy.min_free_bytes is not None:
        projected_free = initial_free_bytes + freed_bytes
        idx = 0
        while projected_free < policy.min_free_bytes and idx < len(candidates):
            candidate = candidates[idx]
            evict(candidate)
            projected_free += candidate.size_bytes
            idx += 1
        candidates = candidates[idx:]

    return {
        "evicted_run_ids": evicted_run_ids,
        "evicted_count": len(evicted_run_ids),
        "freed_bytes": freed_bytes,
        "remaining_runs": remaining_runs,
        "remaining_bytes": remaining_bytes,
    }


def compact_run_directory(
    run_dir: Path,
    *,
    compresslevel: int = 3,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Safely compact an existing completed legacy run directory on disk.

    Incomplete (``queued``, ``running``, ``failed``, ``aborted``) or unreadable
    runs are left completely untouched.
    """
    run_dir = Path(run_dir)
    if not 1 <= int(compresslevel) <= 9:
        raise ValueError("compresslevel must be between 1 and 9")
    compresslevel = int(compresslevel)

    before_bytes = _directory_size_bytes(run_dir)
    state = _read_json_dict(run_dir / "run.json")
    if state is None:
        return {
            "run_id": run_dir.name,
            "status": "skipped",
            "compacted": False,
            "dry_run": dry_run,
            "skipped_reason": "unreadable_run_state",
            "before_bytes": before_bytes,
            "after_bytes": before_bytes,
            "saved_bytes": 0,
            "compressed_files": [],
            "removed_views": [],
            "removed_node_dirs": [],
        }

    run_id_in_state = state.get("run_id")
    if run_id_in_state is not None and str(run_id_in_state) != run_dir.name:
        return {
            "run_id": run_dir.name,
            "status": "skipped",
            "compacted": False,
            "dry_run": dry_run,
            "skipped_reason": "mismatched_run_id",
            "before_bytes": before_bytes,
            "after_bytes": before_bytes,
            "saved_bytes": 0,
            "compressed_files": [],
            "removed_views": [],
            "removed_node_dirs": [],
        }

    run_status = str(state.get("status") or "")
    if run_status != "complete":
        return {
            "run_id": run_dir.name,
            "status": "skipped",
            "compacted": False,
            "dry_run": dry_run,
            "skipped_reason": f"incomplete_run_status:{run_status or 'unknown'}",
            "before_bytes": before_bytes,
            "after_bytes": before_bytes,
            "saved_bytes": 0,
            "compressed_files": [],
            "removed_views": [],
            "removed_node_dirs": [],
        }

    compressed_files: list[str] = []
    removed_views: list[str] = []
    removed_node_dirs: list[str] = []
    projected_delta = 0

    # 1. Compress trace/trace-document.json and source/collector-bundle.json
    for rel_json in ("trace/trace-document.json", "source/collector-bundle.json"):
        json_path = run_dir / rel_json
        gz_path = run_dir / f"{rel_json}.gz"
        if not json_path.is_file() or json_path.is_symlink():
            continue
        original_size = json_path.stat().st_size
        rel_gz = f"{rel_json}.gz"
        if dry_run:
            if gz_path.is_file() and _is_valid_gzip(gz_path):
                gz_size = 0
            else:
                gz_size = _estimate_gzip_size(json_path, compresslevel=compresslevel)
                if gz_path.is_file():
                    gz_size -= gz_path.stat().st_size
            projected_delta += original_size - gz_size
            compressed_files.append(rel_gz)
        else:
            if not (gz_path.is_file() and _is_valid_gzip(gz_path)):
                _gzip_file_atomic(json_path, gz_path, compresslevel=compresslevel)
            if gz_path.is_file() and gz_path.stat().st_size > 0:
                json_path.unlink()
                compressed_files.append(rel_gz)

    # 2. Remove duplicate views/*.json except views/summary.json
    views_dir = run_dir / "views"
    if views_dir.is_dir() and not views_dir.is_symlink():
        for view_path in sorted(views_dir.glob("*.json")):
            if view_path.name == "summary.json" or not view_path.is_file() or view_path.is_symlink():
                continue
            rel_view = view_path.relative_to(run_dir).as_posix()
            if dry_run:
                projected_delta += view_path.stat().st_size
            else:
                view_path.unlink(missing_ok=True)
            removed_views.append(rel_view)

    # 3. Remove redundant raw capture/nodes/<node>/ dirs while keeping distributed-capture.json
    nodes_dir = run_dir / "capture" / "nodes"
    if nodes_dir.is_dir() and not nodes_dir.is_symlink():
        for child in sorted(nodes_dir.iterdir(), key=lambda item: item.name):
            if not child.is_dir() or child.is_symlink():
                continue
            rel_node = child.relative_to(run_dir).as_posix()
            if dry_run:
                projected_delta += _directory_size_bytes(child)
            else:
                shutil.rmtree(child)
            removed_node_dirs.append(rel_node)

    changed = bool(compressed_files or removed_views or removed_node_dirs)

    # 4. Keep artifact-index.json consistent if present
    if changed and not dry_run:
        _refresh_artifact_index_if_present(run_dir)

    if dry_run:
        after_bytes = max(0, before_bytes - projected_delta)
        status = "dry_run" if changed else "already_compacted"
    else:
        after_bytes = _directory_size_bytes(run_dir)
        status = "compacted" if changed else "already_compacted"

    saved_bytes = max(0, before_bytes - after_bytes)
    return {
        "run_id": run_dir.name,
        "status": status,
        "compacted": changed,
        "dry_run": dry_run,
        "skipped_reason": None,
        "before_bytes": before_bytes,
        "after_bytes": after_bytes,
        "saved_bytes": saved_bytes,
        "compressed_files": compressed_files,
        "removed_views": removed_views,
        "removed_node_dirs": removed_node_dirs,
    }


def compact_legacy_runs(
    runs_dir: Path,
    *,
    dry_run: bool = False,
    compresslevel: int = 3,
) -> dict[str, Any]:
    """Compact all completed legacy run directories under ``runs_dir``."""
    runs_dir = Path(runs_dir)
    if not runs_dir.is_dir():
        return {
            "dry_run": dry_run,
            "inspected_runs": 0,
            "compacted_runs": 0,
            "compacted_run_ids": [],
            "already_compacted_runs": 0,
            "skipped_runs": 0,
            "skipped_run_ids": [],
            "before_bytes": 0,
            "after_bytes": 0,
            "saved_bytes": 0,
            "freed_bytes": 0,
            "runs": [],
        }

    reports: list[dict[str, Any]] = []
    compacted_ids: list[str] = []
    skipped_ids: list[str] = []
    already_compacted = 0
    total_before = 0
    total_after = 0

    for entry in sorted(runs_dir.iterdir(), key=lambda item: item.name):
        if not entry.is_dir() or entry.is_symlink() or entry.name.startswith("."):
            continue
        report = compact_run_directory(
            entry,
            compresslevel=compresslevel,
            dry_run=dry_run,
        )
        reports.append(report)
        total_before += int(report["before_bytes"])
        total_after += int(report["after_bytes"])
        if report["status"] == "skipped":
            skipped_ids.append(entry.name)
        elif report["compacted"]:
            compacted_ids.append(entry.name)
        else:
            already_compacted += 1

    saved_bytes = max(0, total_before - total_after)
    return {
        "dry_run": dry_run,
        "inspected_runs": len(reports),
        "compacted_runs": len(compacted_ids),
        "compacted_run_ids": compacted_ids,
        "already_compacted_runs": already_compacted,
        "skipped_runs": len(skipped_ids),
        "skipped_run_ids": skipped_ids,
        "before_bytes": total_before,
        "after_bytes": total_after,
        "saved_bytes": saved_bytes,
        "freed_bytes": saved_bytes,
        "runs": reports,
    }


def _scan_runs(runs_dir: Path) -> tuple[list[_RunEntry], int]:
    if not runs_dir.is_dir():
        return [], 0
    entries: list[_RunEntry] = []
    extra_bytes = 0
    for child in sorted(runs_dir.iterdir(), key=lambda item: item.name):
        if child.is_symlink():
            continue
        if child.is_file():
            try:
                extra_bytes += child.stat().st_size
            except FileNotFoundError:
                pass
            continue
        if not child.is_dir():
            continue
        size_bytes = _directory_size_bytes(child)
        if child.name.startswith("."):
            extra_bytes += size_bytes
            continue
        entries.append(_classify_run_dir(child, size_bytes))
    return entries, extra_bytes


def _classify_run_dir(run_dir: Path, size_bytes: int) -> _RunEntry:
    state = _read_json_dict(run_dir / "run.json")
    if state is None:
        return _RunEntry(
            run_id=run_dir.name,
            path=run_dir,
            category="malformed",
            status=None,
            size_bytes=size_bytes,
            age_timestamp=None,
            sort_timestamp=None,
        )
    run_id_in_state = state.get("run_id")
    if run_id_in_state is not None and (
        not isinstance(run_id_in_state, str) or run_id_in_state != run_dir.name
    ):
        return _RunEntry(
            run_id=run_dir.name,
            path=run_dir,
            category="malformed",
            status=None,
            size_bytes=size_bytes,
            age_timestamp=None,
            sort_timestamp=None,
        )
    status = state.get("status")
    if not isinstance(status, str):
        return _RunEntry(
            run_id=run_dir.name,
            path=run_dir,
            category="malformed",
            status=None,
            size_bytes=size_bytes,
            age_timestamp=None,
            sort_timestamp=None,
        )
    if status in ACTIVE_RUN_STATUSES:
        category = "active"
    elif status in TERMINAL_RUN_STATUSES:
        category = "terminal"
    else:
        category = "malformed"

    finished_at = _finite_float(state.get("finished_at_unix"))
    created_at = _finite_float(state.get("created_at_unix"))
    age_timestamp = finished_at if finished_at is not None else created_at
    sort_timestamp = (
        age_timestamp
        if age_timestamp is not None
        else _timestamp_from_run_id(run_dir.name)
    )
    return _RunEntry(
        run_id=run_dir.name,
        path=run_dir,
        category=category,
        status=status,
        size_bytes=size_bytes,
        age_timestamp=age_timestamp,
        sort_timestamp=sort_timestamp,
    )


def _terminal_sort_key(entry: _RunEntry) -> tuple[int, float, str]:
    if entry.sort_timestamp is not None:
        return (1, entry.sort_timestamp, entry.run_id)
    return (0, 0.0, entry.run_id)


def _timestamp_from_run_id(run_id: str) -> float | None:
    match = _RUN_ID_TIMESTAMP_RE.match(run_id)
    if not match:
        return None
    try:
        year, month, day, hour, minute, second, microsecond = (
            int(part) for part in match.groups()
        )
        dt = datetime(
            year,
            month,
            day,
            hour,
            minute,
            second,
            microsecond,
            tzinfo=timezone.utc,
        )
    except ValueError:
        return None
    return dt.timestamp()


def _finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    parsed = float(value)
    return parsed if math.isfinite(parsed) else None


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    try:
        if not path.is_file() or path.is_symlink():
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _directory_size_bytes(path: Path) -> int:
    total = 0
    try:
        for root, dirs, files in os.walk(path, followlinks=False):
            root_path = Path(root)
            dirs[:] = [name for name in dirs if not (root_path / name).is_symlink()]
            for filename in files:
                candidate = root_path / filename
                try:
                    if not candidate.is_symlink():
                        total += candidate.stat().st_size
                except FileNotFoundError:
                    continue
    except FileNotFoundError:
        return 0
    return total


def _safe_disk_usage(path: Path) -> Any:
    candidate = path
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    return shutil.disk_usage(candidate)


def _gzip_file_atomic(source_path: Path, target_gz_path: Path, *, compresslevel: int) -> None:
    temp_path = target_gz_path.with_name(
        f".{target_gz_path.name}.tmp-{os.getpid()}-{threading.get_ident()}"
    )
    try:
        with source_path.open("rb") as src_handle, temp_path.open("wb") as raw_out:
            with gzip.GzipFile(
                filename="",
                mode="wb",
                fileobj=raw_out,
                compresslevel=compresslevel,
                mtime=0,
            ) as gz_out:
                while True:
                    chunk = src_handle.read(256 * 1024)
                    if not chunk:
                        break
                    gz_out.write(chunk)
            raw_out.flush()
            os.fsync(raw_out.fileno())
        os.replace(temp_path, target_gz_path)
    finally:
        temp_path.unlink(missing_ok=True)


def _is_valid_gzip(path: Path) -> bool:
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return False
        with gzip.open(path, "rb") as handle:
            while handle.read(256 * 1024):
                pass
    except (OSError, EOFError):
        return False
    return True


class _CountingWriter:
    def __init__(self) -> None:
        self.count = 0

    def write(self, data: bytes | bytearray | memoryview) -> int:
        length = len(data)
        self.count += length
        return length

    def flush(self) -> None:
        return None


def _estimate_gzip_size(source_path: Path, *, compresslevel: int) -> int:
    counter = _CountingWriter()
    with source_path.open("rb") as src_handle:
        with gzip.GzipFile(
            filename="",
            mode="wb",
            fileobj=counter,
            compresslevel=compresslevel,
            mtime=0,
        ) as gz_out:
            while True:
                chunk = src_handle.read(256 * 1024)
                if not chunk:
                    break
                gz_out.write(chunk)
    return counter.count


def _refresh_artifact_index_if_present(run_dir: Path) -> None:
    index_path = run_dir / "artifact-index.json"
    payload = _read_json_dict(index_path)
    if payload is None:
        return
    updated = dict(payload)
    entry_points = updated.get("entry_points")
    if isinstance(entry_points, dict):
        new_entries = dict(entry_points)
        if (run_dir / "source/collector-bundle.json.gz").is_file() and not (
            run_dir / "source/collector-bundle.json"
        ).is_file():
            new_entries["collector_bundle"] = "source/collector-bundle.json.gz"
        if (run_dir / "trace/trace-document.json.gz").is_file() and not (
            run_dir / "trace/trace-document.json"
        ).is_file():
            new_entries["trace_document"] = "trace/trace-document.json.gz"
        updated["entry_points"] = new_entries
    views = updated.get("views")
    if isinstance(views, dict):
        updated["views"] = {
            name: rel_path
            for name, rel_path in views.items()
            if isinstance(rel_path, str) and (run_dir / rel_path).is_file()
        }
    temp_path = index_path.with_name(
        f".{index_path.name}.tmp-{os.getpid()}-{threading.get_ident()}"
    )
    try:
        temp_path.write_text(
            json.dumps(updated, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        os.replace(temp_path, index_path)
    finally:
        temp_path.unlink(missing_ok=True)


def parse_byte_size(text: str) -> int:
    match = _BYTE_SIZE_RE.match(str(text))
    if not match:
        raise argparse.ArgumentTypeError(f"invalid byte size: {text!r}")
    amount_raw, unit_raw = match.groups()
    unit = unit_raw.lower()
    multiplier = _BYTE_MULTIPLIERS.get(unit)
    if multiplier is None:
        raise argparse.ArgumentTypeError(f"unsupported byte unit in {text!r}")
    if "." in amount_raw and multiplier == 1:
        raise argparse.ArgumentTypeError(f"fractional byte count is invalid: {text!r}")
    return int(float(amount_raw) * multiplier)


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(
        prog="python -m citracer.control.retention",
        description="Compact and prune stored Citracer controller run directories safely.",
    )
    cli.add_argument(
        "--runs-dir",
        type=Path,
        required=True,
        help="Path to the controller runs/ directory.",
    )
    cli.add_argument(
        "--compact",
        action="store_true",
        help="Compact completed legacy uncompressed runs on disk.",
    )
    cli.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview compaction and retention actions without modifying files.",
    )
    cli.add_argument(
        "--max-runs",
        type=int,
        default=None,
        help="Maximum number of terminal runs to keep.",
    )
    cli.add_argument(
        "--max-bytes",
        type=parse_byte_size,
        default=None,
        help="Maximum total byte size of runs/ (accepts bytes or KiB/MiB/GiB suffixes).",
    )
    cli.add_argument(
        "--retention-days",
        type=float,
        default=None,
        help="Maximum age in days for terminal runs.",
    )
    cli.add_argument(
        "--min-free-bytes",
        type=parse_byte_size,
        default=None,
        help="Minimum filesystem free bytes to maintain on the runs/ volume.",
    )
    return cli


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    runs_dir = args.runs_dir.expanduser().resolve()
    retention_seconds = (
        args.retention_days * 86_400.0 if args.retention_days is not None else None
    )
    policy = StorageRetentionPolicy(
        max_stored_runs=args.max_runs,
        max_store_bytes=args.max_bytes,
        run_retention_seconds=retention_seconds,
        min_free_bytes=args.min_free_bytes,
    )

    usage_before = storage_usage_summary(runs_dir)
    compaction_report: dict[str, Any] | None = None
    retention_report: dict[str, Any] | None = None

    if args.compact:
        compaction_report = compact_legacy_runs(runs_dir, dry_run=args.dry_run)
    if policy.is_enabled:
        retention_report = enforce_retention(
            runs_dir,
            policy,
            dry_run=args.dry_run,
        )

    usage_after = storage_usage_summary(runs_dir)
    print(
        json.dumps(
            {
                "runs_dir": str(runs_dir),
                "dry_run": args.dry_run,
                "usage_before": usage_before,
                "compaction": (
                    {k: v for k, v in compaction_report.items() if k != "runs"}
                    if compaction_report is not None
                    else None
                ),
                "retention": retention_report,
                "usage_after": usage_after,
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
