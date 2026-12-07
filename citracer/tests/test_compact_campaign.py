from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from scripts.compact_campaign import compact_campaign


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def campaign(tmp_path: Path, *, ready: bool = True) -> Path:
    root = tmp_path / "campaign"
    write_json(
        root / "analysis" / "analysis-summary.json",
        {"summary": {"ready_for_larger_campaign": ready}},
    )
    for repetition in (1, 2):
        run = root / "captures" / f"repetition-{repetition:02d}" / "runs" / "state-a"
        write_json(run / "trace" / "trace-document.json", {"trace": "x" * 1000})
        write_json(run / "source" / "collector-bundle.json", {"source": True})
        write_json(run / "views" / "metrics.json", {"view": True})
        write_json(
            root
            / "captures"
            / f"repetition-{repetition:02d}"
            / "comparisons"
            / "pair.json",
            {"comparison": repetition},
        )
    return root


def test_compacts_redundant_files_and_retains_readable_trace(tmp_path: Path) -> None:
    root = campaign(tmp_path)

    report = compact_campaign(root, set())

    assert report["compacted_run_count"] == 2
    assert report["newly_compressed_trace_count"] == 2
    assert report["bytes_after"] < report["bytes_before"]
    for repetition in (1, 2):
        run = root / "captures" / f"repetition-{repetition:02d}" / "runs" / "state-a"
        compressed = run / "trace" / "trace-document.json.gz"
        assert compressed.is_file()
        with gzip.open(compressed, "rt", encoding="utf-8") as handle:
            assert json.load(handle)["trace"].startswith("x")
        assert json.loads((run / "source/collector-bundle.json").read_text()) == {"source": True}
        assert not (run / "views").exists()
        assert (
            root
            / "captures"
            / f"repetition-{repetition:02d}"
            / "comparisons"
            / "pair.json.gz"
        ).is_file()


def test_refuses_unvalidated_campaign(tmp_path: Path) -> None:
    root = campaign(tmp_path, ready=False)

    with pytest.raises(ValueError, match="did not pass readiness"):
        compact_campaign(root, set())


def test_compaction_preserves_raw_capture_and_is_repeatable(tmp_path: Path) -> None:
    root = campaign(tmp_path)
    raw = root / 'captures/repetition-01/runs/state-a/capture/nodes/n/c/postgres-hook-events.json'
    write_json(raw, {'documents': [{'plan': {'Node Type': 'Hash Join'}}]})
    before = raw.read_bytes()
    compact_campaign(root, set())
    report = compact_campaign(root, set())
    assert raw.read_bytes() == before
    assert report['newly_compressed_trace_count'] == 0
