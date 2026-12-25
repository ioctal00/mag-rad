from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path

import pytest

from citracer.trace.document import build_trace_document
from tests.fixtures import trace_bundle


def load_runner():
    path = Path(__file__).resolve().parents[1] / "scripts" / "run_readiness_panel.py"
    spec = importlib.util.spec_from_file_location("run_readiness_panel", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def readiness_trace(name: str) -> dict:
    repo = Path(__file__).resolve().parents[2]
    root = Path(os.environ.get("CITRACER_ARCHIVE_ROOT", repo / "citracer"))
    original = Path("examples/traces/readiness") / name
    path = root / original
    if path.is_file():
        return json.loads(path.read_bytes())
    public = root / "01-validacija-i-trosak/citracer-referentni-primjeri"
    if not public.is_dir():
        pytest.skip("Set CITRACER_ARCHIVE_ROOT to the extracted archive or the original capture tree")
    manifest = json.loads((repo / "provenance/archived-traces.json").read_bytes())
    entry = next(v for v in manifest["traces"] if v["source_path"] == original.as_posix())
    data = (public / (entry["example_id"] + ".json")).read_bytes()
    assert hashlib.sha256(data).hexdigest() == entry["sha256"], name
    return json.loads(data)


def test_validates_current_trace_and_builds_modern_index(tmp_path: Path) -> None:
    runner = load_runner()
    run_out = tmp_path / "runs" / "quick-n3"
    trace_path = run_out / "trace" / "trace-document.json"
    trace_path.parent.mkdir(parents=True)
    document = build_trace_document(trace_bundle())
    trace_path.write_text(json.dumps(document), encoding="utf-8")

    validation = runner.validate_downloaded_trace(run_out)
    index = runner.build_trace_index(
        {
            "panel_id": "edge-suite",
            "runs": [
                {
                    "execution_id": "quick-n3",
                    "run_id": "run-1",
                    "status": "complete",
                    "dataset_snapshot_id": "snapshot-1",
                    "trace_validation": validation,
                    "expectation_validation": {"status": "passed"},
                }
            ],
        }
    )

    assert validation["status"] == "passed"
    assert validation["schema_version"] == runner.TRACE_DOCUMENT_SCHEMA_VERSION
    assert validation["document_id"] == document["document_id"]
    assert len(validation["sha256"]) == 64
    assert index["trace_document_schema_version"] == runner.TRACE_DOCUMENT_SCHEMA_VERSION
    assert index["traces"][0]["trace_validation"]["status"] == "passed"


def test_modern_index_excludes_invalid_or_failed_expectation_runs() -> None:
    runner = load_runner()
    valid = {
        "execution_id": "valid",
        "run_id": "run-valid",
        "status": "complete",
        "trace_validation": {"status": "passed"},
        "expectation_validation": {"status": "passed"},
    }
    unsupported = {
        "execution_id": "unsupported",
        "run_id": "run-unsupported",
        "status": "complete",
        "trace_validation": {"status": "passed"},
        "expectation_validation": {"status": "unsupported"},
    }
    invalid = {
        "execution_id": "invalid",
        "run_id": "run-invalid",
        "status": "complete",
        "trace_validation": {"status": "failed"},
        "expectation_validation": {"status": "passed"},
    }
    failed_expectation = {
        "execution_id": "failed-expectation",
        "run_id": "run-failed-expectation",
        "status": "complete",
        "trace_validation": {"status": "passed"},
        "expectation_validation": {"status": "failed"},
    }

    index = runner.build_trace_index(
        {
            "panel_id": "edge-suite",
            "runs": [valid, unsupported, invalid, failed_expectation],
        }
    )

    assert [item["execution_id"] for item in index["traces"]] == [
        "valid",
        "unsupported",
    ]


def test_rejects_stale_trace_schema(tmp_path: Path) -> None:
    runner = load_runner()
    run_out = tmp_path / "run"
    trace_path = run_out / "trace" / "trace-document.json"
    trace_path.parent.mkdir(parents=True)
    document = build_trace_document(trace_bundle())
    document["schema_version"] = "citracer-trace-document-v4"
    trace_path.write_text(json.dumps(document), encoding="utf-8")

    validation = runner.validate_downloaded_trace(run_out)

    assert validation["status"] == "failed"
    assert "unsupported trace document schema" in validation["error"]


def test_panel_enforces_cap_and_unique_execution_ids(tmp_path: Path) -> None:
    runner = load_runner()
    panel_path = tmp_path / "panel.json"
    panel_path.write_text(
        json.dumps(
            {
                "executions": [
                    {"execution_id": "same", "sql_path": "one.sql"},
                    {"execution_id": "same", "sql_path": "two.sql"},
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="must be unique"):
        runner.load_panel(panel_path, max_executions=50)

    panel_path.write_text(
        json.dumps(
            {
                "executions": [
                    {"execution_id": f"case-{index}", "sql_path": "one.sql"}
                    for index in range(51)
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="above the cap"):
        runner.load_panel(panel_path, max_executions=50)


def test_panel_cap_applies_after_explicit_execution_selection(tmp_path: Path) -> None:
    runner = load_runner()
    panel_path = tmp_path / "panel.json"
    panel_path.write_text(
        json.dumps(
            {
                "executions": [
                    {"execution_id": f"case-{index}", "sql_path": "one.sql"}
                    for index in range(28)
                ]
            }
        ),
        encoding="utf-8",
    )

    panel = runner.load_panel(
        panel_path,
        max_executions=2,
        selected_ids=["case-3", "case-17"],
    )

    assert [
        item["execution_id"]
        for item in runner.select_executions(panel, ["case-3", "case-17"])
    ] == ["case-3", "case-17"]

    with pytest.raises(ValueError, match="selection contains 3 executions"):
        runner.load_panel(
            panel_path,
            max_executions=2,
            selected_ids=["case-3", "case-17", "case-21"],
        )


def test_controller_cleanup_waits_for_declared_comparison() -> None:
    runner = load_runner()

    class Client:
        def __init__(self) -> None:
            self.deleted: list[str] = []

        def request(self, path: str, *, method: str = "GET") -> bytes:
            assert method == "DELETE"
            self.deleted.append(path)
            return json.dumps({"status": "deleted", "run_id": path.rsplit("/", 1)[-1]}).encode()

    panel = {
        "comparisons": [
            {
                "comparison_id": "before-after",
                "before_execution_id": "before",
                "after_execution_id": "after",
            }
        ]
    }
    result = {
        "runs": [
            {"execution_id": "before", "run_id": "run-before", "status": "complete"},
            {"execution_id": "unpaired", "run_id": "run-unpaired", "status": "complete"},
        ],
        "comparisons": [],
    }
    client = Client()

    runner.cleanup_completed_controller_runs(client, panel, result)

    assert client.deleted == ["/v1/runs/run-unpaired"]
    assert "remote_cleanup" not in result["runs"][0]
    result["runs"].append(
        {"execution_id": "after", "run_id": "run-after", "status": "complete"}
    )
    result["comparisons"].append(
        {
            "comparison_id": "before-after",
            "before_run_id": "run-before",
            "after_run_id": "run-after",
            "status": "created",
        }
    )
    runner.cleanup_completed_controller_runs(client, panel, result)
    assert client.deleted[-2:] == ["/v1/runs/run-before", "/v1/runs/run-after"]


def test_reconcile_invalidates_comparison_when_a_run_is_replaced(tmp_path: Path) -> None:
    runner = load_runner()
    panel = {
        "comparisons": [
            {
                "comparison_id": "before-after",
                "before_execution_id": "before",
                "after_execution_id": "after",
            }
        ]
    }
    result = {
        "runs": [
            {
                "execution_id": "before",
                "run_id": "run-before-new",
                "dataset_snapshot_id": "snapshot-2",
            },
            {
                "execution_id": "after",
                "run_id": "run-after-new",
                "dataset_snapshot_id": "snapshot-2",
            },
        ],
        "comparisons": [
            {
                "comparison_id": "before-after",
                "before_run_id": "run-before-old",
                "after_run_id": "run-after-old",
                "dataset_snapshot_id": "snapshot-1",
                "status": "created",
            }
        ],
    }
    artifact = tmp_path / "comparisons" / "before-after.json"
    artifact.parent.mkdir()
    artifact.write_text("{}", encoding="utf-8")

    runner.reconcile_comparison_records(result, panel, tmp_path)

    assert result["comparisons"] == []
    assert not artifact.exists()


def test_reconcile_migrates_legacy_comparison_from_evidence_refs(tmp_path: Path) -> None:
    runner = load_runner()
    panel = {
        "comparisons": [
            {
                "comparison_id": "before-after",
                "before_execution_id": "before",
                "after_execution_id": "after",
            }
        ]
    }
    result = {
        "runs": [
            {
                "execution_id": "before",
                "run_id": "run-before",
                "dataset_snapshot_id": "snapshot-1",
            },
            {
                "execution_id": "after",
                "run_id": "run-after",
                "dataset_snapshot_id": "snapshot-1",
            },
        ],
        "comparisons": [
            {
                "comparison_id": "before-after",
                "status": "created",
                "result_contract": {
                    "evidence_ref": [
                        "run:run-after:execution_state.result_evidence",
                        "run:run-before:execution_state.result_evidence",
                    ]
                },
            }
        ],
    }

    runner.reconcile_comparison_records(result, panel, tmp_path)

    assert result["comparisons"][0]["before_run_id"] == "run-before"
    assert result["comparisons"][0]["after_run_id"] == "run-after"
    assert result["comparisons"][0]["dataset_snapshot_id"] == "snapshot-1"


def test_deleted_paired_run_is_not_resumable_without_current_comparison() -> None:
    runner = load_runner()
    panel = {
        "comparisons": [
            {
                "comparison_id": "before-after",
                "before_execution_id": "before",
                "after_execution_id": "after",
            }
        ]
    }
    before = {
        "execution_id": "before",
        "run_id": "run-before-new",
        "dataset_snapshot_id": "snapshot-2",
        "remote_cleanup": {"status": "deleted"},
    }
    after = {
        "execution_id": "after",
        "run_id": "run-after-new",
        "dataset_snapshot_id": "snapshot-2",
    }
    result = {
        "runs": [before, after],
        "comparisons": [
            {
                "comparison_id": "before-after",
                "before_run_id": "run-before-old",
                "after_run_id": "run-after-old",
                "status": "created",
            }
        ],
    }

    assert not runner.run_has_required_remote_evidence(before, panel, result)
    result["comparisons"] = [
        {
            "comparison_id": "before-after",
            "before_run_id": "run-before-new",
            "after_run_id": "run-after-new",
            "dataset_snapshot_id": "snapshot-2",
            "status": "created",
        }
    ]
    assert runner.run_has_required_remote_evidence(before, panel, result)


def test_comparison_cannot_span_dataset_snapshots() -> None:
    runner = load_runner()
    comparison = {
        "comparison_id": "before-after",
        "before_run_id": "run-before",
        "after_run_id": "run-after",
        "status": "created",
    }
    before = {
        "run_id": "run-before",
        "dataset_snapshot_id": "snapshot-1",
    }
    after = {
        "run_id": "run-after",
        "dataset_snapshot_id": "snapshot-2",
    }

    assert not runner.comparison_matches_runs(comparison, before, after)


def test_trace_expectations_validate_observed_execution_mechanisms() -> None:
    runner = load_runner()

    quick = runner.validate_trace_expectations(
        {
            "trace_expectations": {
                "assertions": [
                    "canonical_graph_present",
                    "three_fdw_branches",
                    "three_fdw_regions",
                    "three_regional_statements",
                    "nonempty_input",
                ]
            }
        },
        readiness_trace("quick-n3-pushdown.json"),
        query_text="SELECT * FROM x WHERE created_at >= timestamptz '2026-06-01'",
    )
    before = runner.validate_trace_expectations(
        {
            "trace_expectations": {
                "assertions": ["materialized_on_gac", "large_region_to_gac_row_flow"]
            }
        },
        readiness_trace("join-before-pushdown.json"),
        query_text="SELECT 1",
    )
    after = runner.validate_trace_expectations(
        {
            "trace_expectations": {
                "assertions": [
                    "regional_worker_plan_contains_join",
                    "repartition_stage_count_equals_zero",
                    "gac_join_absent",
                ]
            }
        },
        readiness_trace("join-after-pushdown.json"),
        query_text="SELECT 1",
    )
    repartition = runner.validate_trace_expectations(
        {
            "trace_expectations": {
                "assertions": [
                    "repartition_stage_present",
                    "apac_worker_plans_present",
                    "nonempty_input",
                ]
            }
        },
        readiness_trace("apac-repartition-join.json"),
        query_text="SELECT 1",
    )

    assert quick["status"] == "passed"
    canonical = next(
        item
        for item in quick["assertions"]
        if item["assertion_id"] == "canonical_graph_present"
    )
    assert canonical["actual"] > 0
    assert before["status"] == "passed"
    assert after["status"] == "passed"
    assert repartition["status"] == "passed"


def test_trace_expectations_cover_gac_and_worker_execution_shapes() -> None:
    runner = load_runner()

    gac_join = runner.validate_trace_expectations(
        {
            "trace_expectations": {
                "assertions": ["gac_join_present", "materialized_on_gac"]
            }
        },
        readiness_trace("join-before-pushdown.json"),
        query_text="SELECT 1",
    )
    worker_shape = runner.validate_trace_expectations(
        {
            "trace_expectations": {
                "assertions": [
                    "worker_shard_plans_present",
                    "multiple_worker_executions_present",
                    "worker_finalization_operator",
                ]
            }
        },
        readiness_trace("join-after-pushdown.json"),
        query_text="SELECT 1",
    )

    assert gac_join["status"] == "passed"
    assert worker_shape["status"] == "passed"


def test_every_edge_suite_execution_declares_trace_expectations() -> None:
    runner = load_runner()
    panel_path = (
        Path(os.environ.get("CITRACER_ARCHIVE_ROOT", Path(__file__).resolve().parents[1]))
        / "experiments"
        / "mechanism-diff-panel-v1"
        / "panel.json"
    )

    if not panel_path.exists():
        panel_path = Path(__file__).parent / "contracts/mechanism-diff-panel-v1.json"
    panel = runner.load_panel(panel_path, max_executions=50)
    source = json.loads(panel_path.read_text(encoding="utf-8"))

    assert len(panel["executions"]) == len(source["executions"])
    assert all(execution.get("trace_expectations") for execution in panel["executions"])


def test_async_expectations_require_context_and_plan_evidence() -> None:
    runner = load_runner()
    document = readiness_trace("async-n3-aggregate.json")
    async_execution = document["temporal_execution_view"]["async_execution"]
    async_execution["planner_async_capable_count"] = 3
    for server in async_execution["fdw_context"]["servers"]:
        server["async_capable"] = True

    enabled = runner.validate_trace_expectations(
        {"trace_expectations": {"assertions": ["async_capable_true"]}},
        document,
        query_text="SELECT 1",
    )

    async_execution["planner_async_capable_count"] = 0
    for server in async_execution["fdw_context"]["servers"]:
        server["async_capable"] = False
    disabled = runner.validate_trace_expectations(
        {"trace_expectations": {"assertions": ["async_capable_false"]}},
        document,
        query_text="SELECT 1",
    )

    assert enabled["status"] == "passed"
    assert disabled["status"] == "passed"


def test_unsupported_pair_is_retained_but_not_treated_as_observed_mechanism() -> None:
    runner = load_runner()
    result = runner.validate_trace_expectations(
        {
            "trace_expectations": {
                "on_failure": "unsupported_pair",
                "assertions": ["repartition_stage_present"],
            }
        },
        readiness_trace("quick-n3-pushdown.json"),
        query_text="SELECT 1",
    )

    assert result["status"] == "unsupported"
    assert result["failed_count"] == 1
    assert result["assertions"][0]["actual"] == 0


def test_panel_rejects_unknown_trace_assertion(tmp_path: Path) -> None:
    runner = load_runner()
    sql_path = tmp_path / "query.sql"
    sql_path.write_text("SELECT 1", encoding="utf-8")
    panel_path = tmp_path / "panel.json"
    panel_path.write_text(
        json.dumps(
            {
                "executions": [
                    {
                        "execution_id": "case",
                        "sql_path": "query.sql",
                        "trace_expectations": {"assertions": ["typo_in_contract"]},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="unknown trace assertion IDs"):
        runner.load_panel(panel_path, max_executions=50)
