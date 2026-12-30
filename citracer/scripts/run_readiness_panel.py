#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from citracer.trace.document import (  # noqa: E402
    TRACE_DOCUMENT_SCHEMA_VERSION,
    validate_trace_document,
)

DEFAULT_MAX_EXECUTIONS = 50
TERMINAL_STATUSES = {"complete", "failed", "aborted"}
EXPECTATION_PASS_STATUSES = {"not_declared", "passed"}
EXPECTATION_RESUME_STATUSES = {*EXPECTATION_PASS_STATUSES, "unsupported"}
TRACE_ASSERTION_IDS = {
    "apac_worker_plans_present",
    "async_capable_false",
    "async_capable_true",
    "canonical_graph_present",
    "fixed_time_predicate",
    "gac_finalization_operator",
    "gac_join_absent",
    "gac_join_present",
    "large_region_to_gac_row_flow",
    "materialized_on_gac",
    "nonempty_input",
    "read_intermediate_result_present",
    "recursive_intermediate_result_present",
    "recursive_subplan_absent",
    "reference_replica_read",
    "regional_finalization_operator",
    "regional_worker_plan_contains_join",
    "repartition_stage_absent",
    "repartition_stage_count_equals_zero",
    "repartition_stage_present",
    "three_fdw_branches",
    "three_fdw_regions",
    "three_regional_statements",
    "two_fdw_branches_one_region",
    "one_fdw_branch_one_region",
    "multiple_worker_executions_present",
    "worker_finalization_operator",
    "worker_shard_plans_present",
}
RETAINED_ARTIFACTS = {
    "request.json",
    "query.sql",
    "run.json",
    "execution/execution.json",
    "execution/result.csv",
    "source/collector-bundle.json",
    "trace/trace-document.json",
    "views/summary.json",
    "views/metrics.json",
    "views/diagnostic-metrics.json",
    "views/context-snapshot.json",
    "views/distributed-stages.json",
    "views/intermediate-results.json",
    "views/timeline.json",
}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run a bounded one-shot Citracer readiness panel through the controller API."
    )
    parser.add_argument("--controller", required=True)
    parser.add_argument("--panel", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--token-env", default="CITRACER_SERVER_TOKEN")
    parser.add_argument("--max-executions", type=int, default=DEFAULT_MAX_EXECUTIONS)
    parser.add_argument("--poll-seconds", type=float, default=1.0)
    parser.add_argument(
        "--dataset-snapshot-id",
        default="",
        help="Override the panel dataset snapshot ID with the applied suite snapshot.",
    )
    parser.add_argument(
        "--execution-id",
        action="append",
        default=[],
        help="Run only this execution ID. Repeat the option to select more than one case.",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Keep completed runs from the existing panel-result.json and continue the panel.",
    )
    parser.add_argument(
        "--rerun-completed",
        action="store_true",
        help=(
            "Replace explicitly selected completed runs and rebuild comparisons that use "
            "them. Requires --resume and at least one --execution-id."
        ),
    )
    parser.add_argument(
        "--cleanup-controller-runs",
        action="store_true",
        help=(
            "Delete terminal controller runs after retained artifacts and all declared "
            "comparisons that reference them have been stored locally."
        ),
    )
    args = parser.parse_args()
    if args.rerun_completed and (not args.resume or not args.execution_id):
        parser.error("--rerun-completed requires --resume and --execution-id")

    token = os.environ.get(args.token_env, "")
    if not token:
        parser.error(f"environment variable {args.token_env} is empty")
    panel = load_panel(
        args.panel,
        max_executions=args.max_executions,
        selected_ids=args.execution_id,
    )
    executions = select_executions(panel, args.execution_id)
    client = ControllerClient(args.controller, token)
    args.out.mkdir(parents=True, exist_ok=True)

    result_path = args.out / "panel-result.json"
    panel_result = load_or_create_result(
        result_path,
        panel=panel,
        controller=args.controller,
        max_executions=args.max_executions,
        resume=args.resume,
    )
    refresh_run_validations(
        panel_result,
        args.out,
        panel=panel,
        panel_path=args.panel,
    )
    reconcile_comparison_records(panel_result, panel, args.out)
    rerun_ids = {str(item) for item in args.execution_id} if args.rerun_completed else set()
    if rerun_ids:
        panel_result["comparisons"] = [
            item
            for item in panel_result["comparisons"]
            if str(item.get("before_execution_id")) not in rerun_ids
            and str(item.get("after_execution_id")) not in rerun_ids
        ]
    completed_ids = {
        str(item.get("execution_id"))
        for item in panel_result["runs"]
        if item.get("status") == "complete"
        and item.get("trace_validation", {}).get("status") == "passed"
        and item.get("expectation_validation", {}).get("status")
        in EXPECTATION_RESUME_STATUSES
        and (
            not args.dataset_snapshot_id
            or item.get("dataset_snapshot_id") == args.dataset_snapshot_id
        )
        and run_has_required_remote_evidence(item, panel, panel_result)
    }
    completed_ids.difference_update(rerun_ids)
    write_json(args.out / "panel-result.json", panel_result)

    for index, execution in enumerate(executions, start=1):
        execution_id = execution["execution_id"]
        if execution_id in completed_ids:
            print(f"[{index}/{len(executions)}] keep completed {execution_id}", flush=True)
            continue
        sql_path = resolve_sql_path(args.panel, execution["sql_path"])
        request_body = {
            "target_id": execution.get("target_id", "gac"),
            "label": execution.get("label", execution_id),
            "logical_question_id": execution.get("logical_question_id", execution_id),
            "query_variant_id": execution.get("query_variant_id", "one-shot"),
            "dataset_snapshot_id": execution.get(
                "dataset_snapshot_id", panel.get("dataset_snapshot_id")
            ),
            "session_settings": execution.get("session_settings"),
            "timeout_seconds": execution.get("timeout_seconds", 300),
            "sql": sql_path.read_text(encoding="utf-8"),
        }
        if args.dataset_snapshot_id:
            request_body["dataset_snapshot_id"] = args.dataset_snapshot_id
        request_body = {key: value for key, value in request_body.items() if value is not None}
        print(f"[{index}/{len(executions)}] submit {execution_id}", flush=True)
        try:
            state = client.post_json("/v1/runs", request_body)
        except HTTPError as exc:
            detail = read_http_error(exc).strip()
            message = f"POST /v1/runs returned HTTP {exc.code}"
            if detail:
                message += f": {detail}"
            raise RuntimeError(message) from exc
        run_id = str(state["run_id"])
        state = wait_for_run(client, run_id, state, poll_seconds=args.poll_seconds)
        record = {
            "execution_id": execution_id,
            "run_id": run_id,
            "status": state.get("status"),
            "phase": state.get("phase"),
            "evidence_status": state.get("evidence_status"),
            "execution": state.get("execution"),
            "error": state.get("error"),
            "warnings": state.get("warnings", []),
            "sql_path": str(sql_path),
            "dataset_snapshot_id": request_body.get("dataset_snapshot_id"),
            "session_settings": request_body.get("session_settings", {}),
        }
        run_out = args.out / "runs" / execution_id
        run_out.mkdir(parents=True, exist_ok=True)
        write_json(run_out / "run-state.json", state)
        download_key_artifacts(client, run_id, run_out)
        record["trace_validation"] = validate_downloaded_trace(run_out)
        record["expectation_validation"] = validate_trace_expectations(
            execution,
            load_downloaded_trace(run_out),
            query_text=request_body["sql"],
        )
        upsert_run(panel_result, record)
        reconcile_comparison_records(panel_result, panel, args.out)
        write_json(args.out / "panel-result.json", panel_result)
        if state.get("status") != "complete":
            print(f"  failed: {state.get('error') or state.get('phase')}", flush=True)
            continue
        duration = (state.get("execution") or {}).get("duration_ms")
        print(f"  complete: {run_id} ({format_duration(duration)})", flush=True)

    run_records = {
        str(item["execution_id"]): item
        for item in panel_result["runs"]
        if item.get("status") == "complete"
        and item.get("run_id")
        and item.get("trace_validation", {}).get("status") == "passed"
        and item.get("expectation_validation", {}).get("status")
        in EXPECTATION_PASS_STATUSES
    }
    run_ids = {
        execution_id: str(record["run_id"])
        for execution_id, record in run_records.items()
    }
    for comparison in panel.get("comparisons", []):
        before_id = str(comparison["before_execution_id"])
        after_id = str(comparison["after_execution_id"])
        if before_id not in run_ids or after_id not in run_ids:
            continue
        comparison_id = str(comparison.get("comparison_id") or f"{before_id}--{after_id}")
        before_record = run_records[before_id]
        after_record = run_records[after_id]
        if current_comparison_record(
            panel_result, comparison_id, before_record, after_record
        ) is not None:
            continue
        remove_comparison_record(panel_result, comparison_id)
        before_snapshot = before_record.get("dataset_snapshot_id")
        after_snapshot = after_record.get("dataset_snapshot_id")
        if before_snapshot != after_snapshot:
            panel_result["comparisons"].append(
                {
                    "comparison_id": comparison_id,
                    "before_execution_id": before_id,
                    "after_execution_id": after_id,
                    "before_run_id": run_ids[before_id],
                    "after_run_id": run_ids[after_id],
                    "status": "unavailable",
                    "reason": "dataset_snapshot_mismatch",
                    "before_dataset_snapshot_id": before_snapshot,
                    "after_dataset_snapshot_id": after_snapshot,
                }
            )
            continue
        payload = {
            "before_run_id": run_ids[before_id],
            "after_run_id": run_ids[after_id],
            "logical_question_id": comparison.get("logical_question_id"),
            "declared_action": comparison.get("declared_action"),
        }
        payload = {key: value for key, value in payload.items() if value is not None}
        try:
            result = client.post_json("/v1/comparisons", payload)
        except HTTPError as exc:
            result = {
                "status": "unavailable",
                "http_status": exc.code,
                "reason": read_http_error(exc),
            }
        write_json(args.out / "comparisons" / f"{comparison_id}.json", result)
        expected_result = comparison.get("expected_result_contract")
        result_validation = validate_expected_result_contract(result, expected_result)
        panel_result["comparisons"].append(
            {
                "comparison_id": comparison_id,
                "before_execution_id": before_id,
                "after_execution_id": after_id,
                "before_run_id": run_ids[before_id],
                "after_run_id": run_ids[after_id],
                "dataset_snapshot_id": before_snapshot,
                "status": result.get("status", "created"),
                "result_contract": result.get("outcome", {}).get("result_contract"),
                "expected_result_contract": expected_result,
                "result_validation": result_validation,
            }
        )

    if args.cleanup_controller_runs:
        cleanup_completed_controller_runs(client, panel, panel_result)

    panel_result["finished_at_unix"] = time.time()
    panel_result["summary"] = summarize(panel_result)
    write_json(args.out / "panel-result.json", panel_result)
    write_json(args.out / "modern-trace-index.json", build_trace_index(panel_result))
    print(json.dumps(panel_result["summary"], indent=2, sort_keys=True), flush=True)
    return (
        0
        if panel_result["summary"]["failed_runs"] == 0
        and panel_result["summary"]["failed_result_contracts"] == 0
        and panel_result["summary"]["invalid_trace_documents"] == 0
        and panel_result["summary"]["failed_trace_expectations"] == 0
        and panel_result["summary"]["controller_cleanup_failures"] == 0
        and panel_result["summary"]["comparison_construction_failures"] == 0
        else 1
    )


def validate_expected_result_contract(
    result: dict[str, Any], expected: Any
) -> dict[str, Any]:
    if not isinstance(expected, dict):
        return {"status": "not_declared"}
    actual = result.get("outcome", {}).get("result_contract", {})
    actual_status = actual.get("status") if isinstance(actual, dict) else None
    expected_status = "equivalent" if expected.get("same_result") is True else None
    if expected_status is None:
        return {
            "status": "not_checked",
            "reason": "only same_result=true is enforced by this bounded panel runner",
        }
    return {
        "status": "passed" if actual_status == expected_status else "failed",
        "expected_status": expected_status,
        "actual_status": actual_status,
        "rule": expected.get("rule"),
        "shape": expected.get("shape"),
    }


class ControllerClient:
    def __init__(self, base_url: str, token: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token

    def get_json(self, path: str) -> dict[str, Any]:
        value = json.loads(self.request(path).decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError(f"controller returned a non-object for {path}")
        return value

    def post_json(self, path: str, value: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(value, separators=(",", ":")).encode("utf-8")
        payload = json.loads(self.request(path, method="POST", body=body).decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"controller returned a non-object for {path}")
        return payload

    def request(self, path: str, *, method: str = "GET", body: bytes | None = None) -> bytes:
        request = Request(
            f"{self.base_url}{path}",
            method=method,
            data=body,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        with urlopen(request, timeout=60) as response:
            return response.read()


def load_panel(
    path: Path,
    *,
    max_executions: int,
    selected_ids: list[str] | None = None,
) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or not isinstance(value.get("executions"), list):
        raise ValueError("panel must be an object with an executions list")
    executions = value["executions"]
    if not 1 <= max_executions <= DEFAULT_MAX_EXECUTIONS:
        raise ValueError(f"max_executions must be between 1 and {DEFAULT_MAX_EXECUTIONS}")
    requested = set(selected_ids or [])
    execution_count = (
        sum(
            1
            for item in executions
            if isinstance(item, dict) and str(item.get("execution_id")) in requested
        )
        if requested
        else len(executions)
    )
    if execution_count > max_executions:
        raise ValueError(
            f"selection contains {execution_count} executions, above the cap of "
            f"{max_executions}"
        )
    ids = [str(item.get("execution_id") or "") for item in executions if isinstance(item, dict)]
    if len(ids) != len(executions) or any(not item for item in ids):
        raise ValueError("every execution requires execution_id")
    if len(set(ids)) != len(ids):
        raise ValueError("execution_id values must be unique; repetitions must be explicit cases")
    for execution in executions:
        expectations = execution.get("trace_expectations")
        if expectations is None:
            continue
        if not isinstance(expectations, dict):
            raise ValueError("trace_expectations must be an object")
        policy = expectations.get("on_failure", "fail")
        if policy not in {"fail", "unsupported_pair"}:
            raise ValueError(f"unsupported trace expectation failure policy: {policy}")
        assertions = expectations.get("assertions")
        if not isinstance(assertions, list) or not assertions:
            raise ValueError("trace_expectations.assertions must be a non-empty list")
        unknown = sorted({str(item) for item in assertions} - TRACE_ASSERTION_IDS)
        if unknown:
            raise ValueError(f"unknown trace assertion IDs: {unknown}")
    value["panel_id"] = str(value.get("panel_id") or path.stem)
    return value


def select_executions(panel: dict[str, Any], selected_ids: list[str]) -> list[dict[str, Any]]:
    executions = list(panel["executions"])
    if not selected_ids:
        return executions
    requested = set(selected_ids)
    known = {str(item["execution_id"]) for item in executions}
    unknown = sorted(requested - known)
    if unknown:
        raise ValueError(f"unknown execution IDs: {unknown}")
    return [item for item in executions if str(item["execution_id"]) in requested]


def load_or_create_result(
    path: Path,
    *,
    panel: dict[str, Any],
    controller: str,
    max_executions: int,
    resume: bool,
) -> dict[str, Any]:
    if resume and path.is_file():
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or value.get("panel_id") != panel["panel_id"]:
            raise ValueError("existing panel-result.json belongs to another panel")
        if not isinstance(value.get("runs"), list) or not isinstance(
            value.get("comparisons"), list
        ):
            raise ValueError("existing panel-result.json has an invalid shape")
        value.pop("finished_at_unix", None)
        value.pop("summary", None)
        value["resumed_at_unix"] = time.time()
        return value
    return {
        "schema_version": "citracer-readiness-panel-result-v1",
        "panel_id": panel["panel_id"],
        "controller": controller.rstrip("/"),
        "started_at_unix": time.time(),
        "execution_policy": {
            "repetitions_per_case": 1,
            "max_executions": max_executions,
            "purpose": "collector_and_contract_readiness_not_tail_latency_benchmark",
        },
        "runs": [],
        "comparisons": [],
    }


def upsert_run(result: dict[str, Any], record: dict[str, Any]) -> None:
    execution_id = str(record["execution_id"])
    for index, item in enumerate(result["runs"]):
        if str(item.get("execution_id")) == execution_id:
            result["runs"][index] = record
            return
    result["runs"].append(record)


def declared_comparison_id(comparison: dict[str, Any]) -> str:
    return str(
        comparison.get("comparison_id")
        or f"{comparison['before_execution_id']}--{comparison['after_execution_id']}"
    )


def comparison_evidence_run_ids(record: dict[str, Any]) -> set[str]:
    result_contract = record.get("result_contract")
    if not isinstance(result_contract, dict):
        return set()
    refs = result_contract.get("evidence_ref")
    if not isinstance(refs, list):
        return set()
    run_ids: set[str] = set()
    for ref in refs:
        if not isinstance(ref, str) or not ref.startswith("run:"):
            continue
        run_ids.add(ref[4:].split(":", 1)[0])
    return run_ids


def comparison_matches_runs(
    record: dict[str, Any],
    before_record: dict[str, Any],
    after_record: dict[str, Any],
) -> bool:
    before_run_id = str(before_record.get("run_id") or "")
    after_run_id = str(after_record.get("run_id") or "")
    if not before_run_id or not after_run_id:
        return False
    recorded_before = str(record.get("before_run_id") or "")
    recorded_after = str(record.get("after_run_id") or "")
    if recorded_before or recorded_after:
        if recorded_before != before_run_id or recorded_after != after_run_id:
            return False
    else:
        if {before_run_id, after_run_id} - comparison_evidence_run_ids(record):
            return False
    before_snapshot = before_record.get("dataset_snapshot_id")
    after_snapshot = after_record.get("dataset_snapshot_id")
    if before_snapshot != after_snapshot:
        return False
    recorded_snapshot = record.get("dataset_snapshot_id")
    return recorded_snapshot in (None, before_snapshot)


def current_comparison_record(
    result: dict[str, Any],
    comparison_id: str,
    before_record: dict[str, Any],
    after_record: dict[str, Any],
) -> dict[str, Any] | None:
    for record in reversed(result.get("comparisons", [])):
        if not isinstance(record, dict):
            continue
        if str(record.get("comparison_id")) != comparison_id:
            continue
        if record.get("status") == "unavailable":
            continue
        if comparison_matches_runs(record, before_record, after_record):
            return record
    return None


def remove_comparison_record(result: dict[str, Any], comparison_id: str) -> None:
    result["comparisons"] = [
        record
        for record in result.get("comparisons", [])
        if str(record.get("comparison_id")) != comparison_id
    ]


def reconcile_comparison_records(
    result: dict[str, Any], panel: dict[str, Any], out: Path
) -> None:
    run_records = {
        str(record.get("execution_id")): record
        for record in result.get("runs", [])
        if isinstance(record, dict) and record.get("execution_id")
    }
    declared = {
        declared_comparison_id(comparison): comparison
        for comparison in panel.get("comparisons", [])
        if isinstance(comparison, dict)
    }
    kept: list[dict[str, Any]] = []
    kept_ids: set[str] = set()
    stale_ids: set[str] = set()
    for record in reversed(result.get("comparisons", [])):
        if not isinstance(record, dict):
            continue
        comparison_id = str(record.get("comparison_id") or "")
        comparison = declared.get(comparison_id)
        if comparison is None or comparison_id in kept_ids:
            stale_ids.add(comparison_id)
            continue
        before_record = run_records.get(str(comparison["before_execution_id"]))
        after_record = run_records.get(str(comparison["after_execution_id"]))
        if (
            before_record is None
            or after_record is None
            or not comparison_matches_runs(record, before_record, after_record)
        ):
            stale_ids.add(comparison_id)
            continue
        record["before_run_id"] = str(before_record["run_id"])
        record["after_run_id"] = str(after_record["run_id"])
        record["dataset_snapshot_id"] = before_record.get("dataset_snapshot_id")
        kept.append(record)
        kept_ids.add(comparison_id)
    result["comparisons"] = list(reversed(kept))
    for comparison_id in stale_ids - kept_ids:
        if comparison_id:
            (out / "comparisons" / f"{comparison_id}.json").unlink(missing_ok=True)


def run_has_required_remote_evidence(
    record: dict[str, Any], panel: dict[str, Any], result: dict[str, Any]
) -> bool:
    if record.get("remote_cleanup", {}).get("status") != "deleted":
        return True
    execution_id = str(record.get("execution_id") or "")
    run_records = {
        str(item.get("execution_id")): item
        for item in result.get("runs", [])
        if isinstance(item, dict) and item.get("execution_id")
    }
    required = [
        comparison
        for comparison in panel.get("comparisons", [])
        if execution_id
        in {
            str(comparison.get("before_execution_id") or ""),
            str(comparison.get("after_execution_id") or ""),
        }
    ]
    for comparison in required:
        before_record = run_records.get(str(comparison["before_execution_id"]))
        after_record = run_records.get(str(comparison["after_execution_id"]))
        if before_record is None or after_record is None:
            return False
        if current_comparison_record(
            result,
            declared_comparison_id(comparison),
            before_record,
            after_record,
        ) is None:
            return False
    return True


def resolve_sql_path(panel_path: Path, configured: str) -> Path:
    path = Path(configured)
    if not path.is_absolute():
        path = panel_path.parent / path
    path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    return path


def wait_for_run(
    client: ControllerClient,
    run_id: str,
    initial: dict[str, Any],
    *,
    poll_seconds: float,
) -> dict[str, Any]:
    state = initial
    while state.get("status") not in TERMINAL_STATUSES:
        revision = int(state.get("revision") or 0)
        state = client.get_json(
            f"/v1/runs/{quote(run_id)}/wait?after_revision={revision}&timeout_seconds=20"
        )
        if state.get("status") not in TERMINAL_STATUSES:
            time.sleep(max(0.1, poll_seconds))
    return state


def download_key_artifacts(client: ControllerClient, run_id: str, out: Path) -> None:
    index = client.get_json(f"/v1/runs/{quote(run_id)}/artifacts")
    write_json(out / "artifact-index.json", index)
    for artifact in index.get("artifacts", []):
        if not isinstance(artifact, dict):
            continue
        relative = str(artifact.get("path") or artifact.get("relative_path") or "")
        path = Path(relative)
        raw_replay_input = relative.startswith('capture/nodes/') and (
            path.name in {'distributed-capture.json', 'postgres-hook-events.json',
                          'postgres-metadata.json', 'postgres-activity.jsonl'}
            or (path.name.startswith('auto-explain-') and path.suffix == '.json')
        )
        if relative not in RETAINED_ARTIFACTS and not raw_replay_input:
            continue
        if path.is_absolute() or '..' in path.parts:
            raise ValueError(f'Unsafe retained artifact path: {relative}')
        try:
            payload = client.request(
                f"/v1/runs/{quote(run_id)}/artifacts/{quote(relative, safe='/')}"
            )
        except HTTPError:
            if raw_replay_input or relative == 'source/collector-bundle.json':
                raise
            continue
        if raw_replay_input and artifact.get('size_bytes') is not None and len(payload) != artifact['size_bytes']:
            raise ValueError(f'Incomplete replay artifact: {relative}')
        destination = out / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(payload)


def summarize(result: dict[str, Any]) -> dict[str, Any]:
    runs = result["runs"]
    comparisons = result["comparisons"]
    return {
        "requested_runs": len(runs),
        "complete_runs": sum(item.get("status") == "complete" for item in runs),
        "failed_runs": sum(item.get("status") != "complete" for item in runs),
        "complete_evidence_runs": sum(
            item.get("status") == "complete" and item.get("evidence_status") == "complete"
            for item in runs
        ),
        "comparison_count": len(comparisons),
        "failed_result_contracts": sum(
            item.get("result_validation", {}).get("status") == "failed"
            for item in comparisons
        ),
        "valid_trace_documents": sum(
            item.get("trace_validation", {}).get("status") == "passed" for item in runs
        ),
        "invalid_trace_documents": sum(
            item.get("status") == "complete"
            and item.get("trace_validation", {}).get("status") != "passed"
            for item in runs
        ),
        "passed_trace_expectations": sum(
            item.get("expectation_validation", {}).get("status") == "passed"
            for item in runs
        ),
        "failed_trace_expectations": sum(
            item.get("status") == "complete"
            and item.get("expectation_validation", {}).get("status") == "failed"
            for item in runs
        ),
        "unsupported_trace_expectations": sum(
            item.get("status") == "complete"
            and item.get("expectation_validation", {}).get("status") == "unsupported"
            for item in runs
        ),
        "controller_cleanup_failures": sum(
            item.get("remote_cleanup", {}).get("status") == "failed" for item in runs
        ),
        "comparison_construction_failures": sum(
            item.get("status") == "unavailable" for item in comparisons
        ),
    }


def cleanup_completed_controller_runs(
    client: ControllerClient,
    panel: dict[str, Any],
    panel_result: dict[str, Any],
) -> None:
    run_records = {
        str(item.get("execution_id")): item
        for item in panel_result.get("runs", [])
        if isinstance(item, dict) and item.get("execution_id")
    }
    completed_comparisons: set[str] = set()
    for comparison in panel.get("comparisons", []):
        before_record = run_records.get(str(comparison["before_execution_id"]))
        after_record = run_records.get(str(comparison["after_execution_id"]))
        if before_record is None or after_record is None:
            continue
        comparison_id = declared_comparison_id(comparison)
        if current_comparison_record(
            panel_result, comparison_id, before_record, after_record
        ) is not None:
            completed_comparisons.add(comparison_id)
    required_by_execution: dict[str, set[str]] = {}
    for comparison in panel.get("comparisons", []):
        comparison_id = str(
            comparison.get("comparison_id")
            or f"{comparison['before_execution_id']}--{comparison['after_execution_id']}"
        )
        for key in ("before_execution_id", "after_execution_id"):
            required_by_execution.setdefault(str(comparison[key]), set()).add(comparison_id)

    for record in panel_result.get("runs", []):
        if not isinstance(record, dict) or record.get("status") not in TERMINAL_STATUSES:
            continue
        if record.get("remote_cleanup", {}).get("status") == "deleted":
            continue
        execution_id = str(record.get("execution_id") or "")
        if not required_by_execution.get(execution_id, set()).issubset(completed_comparisons):
            continue
        run_id = str(record.get("run_id") or "")
        if not run_id:
            continue
        try:
            payload = json.loads(
                client.request(f"/v1/runs/{quote(run_id)}", method="DELETE").decode("utf-8")
            )
            record["remote_cleanup"] = payload
        except HTTPError as exc:
            if exc.code == 404:
                record["remote_cleanup"] = {
                    "status": "deleted",
                    "run_id": run_id,
                    "already_absent": True,
                }
            else:
                record["remote_cleanup"] = {"status": "failed", "error": str(exc)}
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            record["remote_cleanup"] = {"status": "failed", "error": str(exc)}


def refresh_run_validations(
    result: dict[str, Any],
    out: Path,
    *,
    panel: dict[str, Any],
    panel_path: Path,
) -> None:
    executions = {
        str(item["execution_id"]): item
        for item in panel.get("executions", [])
        if isinstance(item, dict) and item.get("execution_id")
    }
    for record in result.get("runs", []):
        if not isinstance(record, dict) or not record.get("execution_id"):
            continue
        execution_id = str(record["execution_id"])
        run_out = out / "runs" / execution_id
        record["trace_validation"] = validate_downloaded_trace(run_out)
        execution = executions.get(execution_id)
        if execution is None:
            record["expectation_validation"] = {
                "status": "failed",
                "reason": "execution is not present in the current panel contract",
            }
            continue
        query_text = resolve_sql_path(panel_path, execution["sql_path"]).read_text(
            encoding="utf-8"
        )
        record["expectation_validation"] = validate_trace_expectations(
            execution,
            load_downloaded_trace(run_out),
            query_text=query_text,
        )


def validate_downloaded_trace(run_out: Path) -> dict[str, Any]:
    path = run_out / "trace" / "trace-document.json"
    if not path.is_file():
        return {
            "status": "missing",
            "expected_schema_version": TRACE_DOCUMENT_SCHEMA_VERSION,
            "path": str(path),
        }
    payload = path.read_bytes()
    result: dict[str, Any] = {
        "path": str(path),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "size_bytes": len(payload),
        "expected_schema_version": TRACE_DOCUMENT_SCHEMA_VERSION,
    }
    try:
        document = json.loads(payload)
        if not isinstance(document, dict):
            raise ValueError("trace document root is not an object")
        validation = validate_trace_document(document)
        result.update(
            {
                "status": "passed" if validation.get("valid") is True else "failed",
                "schema_version": document.get("schema_version"),
                "document_id": document.get("document_id"),
                "trace_token": document.get("trace_token"),
                "validation": validation,
            }
        )
    except (TypeError, ValueError) as exc:
        result.update({"status": "failed", "error": str(exc)})
    return result


def load_downloaded_trace(run_out: Path) -> dict[str, Any] | None:
    path = run_out / "trace" / "trace-document.json"
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return document if isinstance(document, dict) else None


def validate_trace_expectations(
    execution: dict[str, Any],
    document: dict[str, Any] | None,
    *,
    query_text: str,
) -> dict[str, Any]:
    contract = execution.get("trace_expectations")
    if contract is None:
        return {"status": "not_declared", "assertions": []}
    policy = str(contract.get("on_failure") or "fail")
    assertion_ids = [str(item) for item in contract.get("assertions", [])]
    if document is None:
        return {
            "status": "failed",
            "on_failure": policy,
            "reason": "current trace document is missing or invalid JSON",
            "assertions": [],
        }

    facts = trace_expectation_facts(document, query_text=query_text)
    assertions = [evaluate_trace_assertion(assertion_id, facts) for assertion_id in assertion_ids]
    failed = [item for item in assertions if item["status"] != "passed"]
    if not failed:
        status = "passed"
    elif policy == "unsupported_pair":
        status = "unsupported"
    else:
        status = "failed"
    return {
        "status": status,
        "on_failure": policy,
        "assertion_count": len(assertions),
        "passed_count": len(assertions) - len(failed),
        "failed_count": len(failed),
        "assertions": assertions,
    }


def trace_expectation_facts(
    document: dict[str, Any], *, query_text: str
) -> dict[str, Any]:
    graph = document.get("operator_execution_graph") or {}
    nodes = [item for item in graph.get("nodes", []) if isinstance(item, dict)]
    edges = [item for item in graph.get("edges", []) if isinstance(item, dict)]
    gac_nodes = [item for item in nodes if item.get("kind") == "gac_operator"]
    regional_nodes = [item for item in nodes if item.get("kind") == "regional_operator"]
    worker_nodes = [item for item in nodes if item.get("kind") == "worker_operator"]
    regional_executions = [
        item for item in nodes if item.get("kind") == "regional_execution"
    ]
    worker_executions = [item for item in nodes if item.get("kind") == "worker_execution"]
    fdw_dispatches = [item for item in nodes if item.get("kind") == "fdw_dispatch"]
    node_by_id = {str(item.get("id")): item for item in nodes if item.get("id")}

    def properties(node: dict[str, Any]) -> dict[str, Any]:
        attributes = node.get("attributes") or {}
        value = attributes.get("properties") or {}
        return value if isinstance(value, dict) else {}

    def node_type(node: dict[str, Any]) -> str:
        return str(properties(node).get("Node Type") or "")

    def effective_rows(node: dict[str, Any]) -> float:
        value = properties(node)
        try:
            rows = float(value.get("Actual Rows") or 0)
            loops = float(value.get("Actual Loops") or 1)
        except (TypeError, ValueError):
            return 0.0
        return rows * loops

    gac_types = [node_type(item) for item in gac_nodes]
    worker_types = [node_type(item) for item in worker_nodes]
    regional_types = [node_type(item) for item in regional_nodes]
    fdw_regions = sorted(
        {
            str((item.get("attributes") or {}).get("region"))
            for item in fdw_dispatches
            if (item.get("attributes") or {}).get("region")
        }
    )
    regional_regions = sorted(
        {
            str((item.get("attributes") or {}).get("region"))
            for item in regional_executions
            if (item.get("attributes") or {}).get("region")
        }
    )
    gac_foreign_rows = sum(
        effective_rows(item) for item in gac_nodes if node_type(item) == "Foreign Scan"
    )
    all_operator_rows = [
        effective_rows(item) for item in [*gac_nodes, *regional_nodes, *worker_nodes]
    ]
    regional_roles = [
        str((item.get("attributes") or {}).get("citus_stage_role") or "")
        for item in regional_nodes
    ]
    worker_relations = [
        str(properties(item).get("Relation Name") or "") for item in worker_nodes
    ]
    worker_execution_ids = {
        str(item.get("id")) for item in worker_executions if item.get("id")
    }
    worker_plan_roots = sum(
        item.get("relation") == "actual_worker_plan"
        and str(item.get("source")) in worker_execution_ids
        and str(item.get("target")) in node_by_id
        for item in edges
    )

    intermediate_summary = (document.get("intermediate_result_graph") or {}).get(
        "summary"
    ) or {}
    try:
        repartition_stage_count = int(
            intermediate_summary.get("repartition_stage_count") or 0
        )
    except (TypeError, ValueError):
        repartition_stage_count = 0

    searchable_values = [
        item.get("attributes") for item in nodes if isinstance(item.get("attributes"), dict)
    ]
    searchable_values.extend(
        [
            (document.get("distributed_stage_view") or {}).get("stages", []),
            (document.get("intermediate_result_graph") or {}).get("nodes", []),
        ]
    )
    semantic_text = "\n".join(iter_scalar_strings(searchable_values)).lower()

    async_execution = (document.get("temporal_execution_view") or {}).get(
        "async_execution"
    ) or {}
    try:
        planner_async_count = int(
            async_execution.get("planner_async_capable_count") or 0
        )
    except (TypeError, ValueError):
        planner_async_count = 0
    fdw_context = async_execution.get("fdw_context") or {}
    async_values: list[bool] = []
    for group_name in ("servers", "foreign_table_overrides"):
        for item in fdw_context.get(group_name, []):
            if isinstance(item, dict) and isinstance(item.get("async_capable"), bool):
                async_values.append(item["async_capable"])

    apac_worker_ids = {
        str(item.get("id"))
        for item in worker_executions
        if (item.get("attributes") or {}).get("region") == "apac"
    }
    apac_plan_roots = sum(
        item.get("relation") == "actual_worker_plan"
        and str(item.get("source")) in apac_worker_ids
        and str(item.get("target")) in node_by_id
        for item in edges
    )

    return {
        "apac_plan_roots": apac_plan_roots,
        "async_explicit_false_count": sum(value is False for value in async_values),
        "async_explicit_true_count": sum(value is True for value in async_values),
        "canonical_node_count": len(nodes),
        "fdw_branch_count": len(fdw_dispatches),
        "fdw_regions": fdw_regions,
        "gac_foreign_rows": gac_foreign_rows,
        "gac_has_finalization": any(is_finalization_type(item) for item in gac_types),
        "gac_has_join": any(is_join_type(item) for item in gac_types),
        "gac_has_materialization": any(
            item in {"CTE Scan", "Materialize"} for item in gac_types
        ),
        "max_operator_rows": max(all_operator_rows, default=0.0),
        "planner_async_count": planner_async_count,
        "query_has_fixed_time_predicate": bool(
            re.search(r"created_at\s*>=\s*timestamptz\s*'[^']+'", query_text, re.I)
        ),
        "recursive_intermediate_present": (
            "recursive" in semantic_text and "intermediate" in semantic_text
        ),
        "recursive_subplan_present": "recursive" in semantic_text,
        "reference_relation_reads": sum(
            bool(re.match(r"^tenants(?:_|$)", item, re.I)) for item in worker_relations
        ),
        "regional_has_finalization": (
            "regional_finalization" in regional_roles
            or any(is_finalization_type(item) for item in regional_types)
        ),
        "regional_statement_count": len(regional_executions),
        "regional_statement_regions": regional_regions,
        "repartition_stage_count": repartition_stage_count,
        "read_intermediate_result_present": "read_intermediate_result" in semantic_text,
        "worker_join_count": sum(is_join_type(item) for item in worker_types),
        "worker_execution_count": len(worker_executions),
        "worker_finalization_count": sum(
            is_finalization_type(item) for item in worker_types
        ),
        "worker_plan_root_count": worker_plan_roots,
        "worker_scan_count": sum("Scan" in item for item in worker_types),
    }


def evaluate_trace_assertion(
    assertion_id: str, facts: dict[str, Any]
) -> dict[str, Any]:
    checks: dict[str, tuple[bool, Any, Any]] = {
        "apac_worker_plans_present": (
            facts["apac_plan_roots"] > 0,
            "> 0 APAC worker plan roots",
            facts["apac_plan_roots"],
        ),
        "async_capable_false": (
            facts["planner_async_count"] == 0
            and facts["async_explicit_false_count"] >= 3,
            "0 async-capable plan nodes and >= 3 explicitly disabled FDW branches",
            {
                "planner_async_count": facts["planner_async_count"],
                "explicit_false_count": facts["async_explicit_false_count"],
            },
        ),
        "async_capable_true": (
            facts["planner_async_count"] > 0
            and facts["async_explicit_true_count"] >= 3,
            "> 0 async-capable plan nodes and >= 3 explicitly enabled FDW branches",
            {
                "planner_async_count": facts["planner_async_count"],
                "explicit_true_count": facts["async_explicit_true_count"],
            },
        ),
        "canonical_graph_present": (
            facts["canonical_node_count"] > 0,
            "> 0 nodes in the canonical operator execution graph",
            facts["canonical_node_count"],
        ),
        "fixed_time_predicate": (
            facts["query_has_fixed_time_predicate"],
            "fixed timestamptz lower bound on created_at",
            facts["query_has_fixed_time_predicate"],
        ),
        "gac_finalization_operator": (
            facts["gac_has_finalization"],
            "Aggregate, Sort, WindowAgg, Unique, or SetOp in the GAC plan",
            facts["gac_has_finalization"],
        ),
        "gac_join_absent": (
            not facts["gac_has_join"],
            "no join operator in the GAC plan",
            facts["gac_has_join"],
        ),
        "gac_join_present": (
            facts["gac_has_join"],
            "> 0 join operators in the GAC plan",
            facts["gac_has_join"],
        ),
        "large_region_to_gac_row_flow": (
            facts["gac_foreign_rows"] >= 100_000,
            ">= 100000 rows emitted by GAC Foreign Scan operators",
            facts["gac_foreign_rows"],
        ),
        "materialized_on_gac": (
            facts["gac_has_materialization"],
            "CTE Scan or Materialize in the GAC plan",
            facts["gac_has_materialization"],
        ),
        "nonempty_input": (
            facts["max_operator_rows"] > 0,
            "> 0 loop-aware rows on at least one observed operator",
            facts["max_operator_rows"],
        ),
        "read_intermediate_result_present": (
            facts["read_intermediate_result_present"],
            "read_intermediate_result(s) in captured plan or statement evidence",
            facts["read_intermediate_result_present"],
        ),
        "recursive_intermediate_result_present": (
            facts["recursive_intermediate_present"],
            "recursive intermediate-result mechanism in captured evidence",
            facts["recursive_intermediate_present"],
        ),
        "recursive_subplan_absent": (
            not facts["recursive_subplan_present"],
            "no recursive subplan mechanism in captured evidence",
            facts["recursive_subplan_present"],
        ),
        "reference_replica_read": (
            facts["reference_relation_reads"] > 0,
            "> 0 worker reads from tenants reference replicas",
            facts["reference_relation_reads"],
        ),
        "regional_finalization_operator": (
            facts["regional_has_finalization"],
            "regional finalization role or finalizing operator",
            facts["regional_has_finalization"],
        ),
        "regional_worker_plan_contains_join": (
            facts["worker_join_count"] > 0,
            "> 0 join operators in regional worker plans",
            facts["worker_join_count"],
        ),
        "repartition_stage_absent": (
            facts["repartition_stage_count"] == 0,
            "0 repartition stages",
            facts["repartition_stage_count"],
        ),
        "repartition_stage_count_equals_zero": (
            facts["repartition_stage_count"] == 0,
            "0 repartition stages",
            facts["repartition_stage_count"],
        ),
        "repartition_stage_present": (
            facts["repartition_stage_count"] > 0,
            "> 0 repartition stages",
            facts["repartition_stage_count"],
        ),
        "three_fdw_branches": (
            facts["fdw_branch_count"] == 3 and len(facts["fdw_regions"]) == 3,
            "3 FDW dispatches covering 3 distinct regions",
            {
                "branch_count": facts["fdw_branch_count"],
                "regions": facts["fdw_regions"],
            },
        ),
        "three_fdw_regions": (
            facts["fdw_branch_count"] >= 3 and len(facts["fdw_regions"]) == 3,
            "at least 3 FDW dispatches covering 3 distinct regions",
            {
                "branch_count": facts["fdw_branch_count"],
                "regions": facts["fdw_regions"],
            },
        ),
        "three_regional_statements": (
            facts["regional_statement_count"] == 3
            and len(facts["regional_statement_regions"]) == 3,
            "3 regional statements covering 3 distinct regions",
            {
                "statement_count": facts["regional_statement_count"],
                "regions": facts["regional_statement_regions"],
            },
        ),
        "two_fdw_branches_one_region": (
            facts["fdw_branch_count"] == 2 and len(facts["fdw_regions"]) == 1,
            "2 distinct FDW branches targeting 1 region",
            {
                "branch_count": facts["fdw_branch_count"],
                "regions": facts["fdw_regions"],
            },
        ),
        "one_fdw_branch_one_region": (
            facts["fdw_branch_count"] == 1 and len(facts["fdw_regions"]) == 1,
            "1 FDW branch targeting 1 region",
            {
                "branch_count": facts["fdw_branch_count"],
                "regions": facts["fdw_regions"],
            },
        ),
        "multiple_worker_executions_present": (
            facts["worker_execution_count"] > 1,
            "> 1 observed worker executions",
            facts["worker_execution_count"],
        ),
        "worker_finalization_operator": (
            facts["worker_finalization_count"] > 0,
            "> 0 finalizing operators in worker plans",
            facts["worker_finalization_count"],
        ),
        "worker_shard_plans_present": (
            facts["worker_execution_count"] > 0
            and facts["worker_plan_root_count"] > 0
            and facts["worker_scan_count"] > 0,
            "worker executions with attached plans containing scan operators",
            {
                "worker_execution_count": facts["worker_execution_count"],
                "worker_plan_root_count": facts["worker_plan_root_count"],
                "worker_scan_count": facts["worker_scan_count"],
            },
        ),
    }
    passed, expected, actual = checks[assertion_id]
    return {
        "assertion_id": assertion_id,
        "status": "passed" if passed else "failed",
        "expected": expected,
        "actual": actual,
    }


def is_join_type(node_type: str) -> bool:
    return "Join" in node_type or node_type == "Nested Loop"


def is_finalization_type(node_type: str) -> bool:
    return (
        "Aggregate" in node_type
        or node_type in {"Sort", "Incremental Sort", "WindowAgg", "Unique", "SetOp"}
    )


def iter_scalar_strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from iter_scalar_strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from iter_scalar_strings(child)


def build_trace_index(result: dict[str, Any]) -> dict[str, Any]:
    traces = []
    for record in result.get("runs", []):
        if not isinstance(record, dict):
            continue
        if (
            record.get("status") != "complete"
            or record.get("trace_validation", {}).get("status") != "passed"
            or record.get("expectation_validation", {}).get("status")
            not in EXPECTATION_RESUME_STATUSES
        ):
            continue
        traces.append(
            {
                "execution_id": record.get("execution_id"),
                "run_id": record.get("run_id"),
                "status": record.get("status"),
                "dataset_snapshot_id": record.get("dataset_snapshot_id"),
                "trace_validation": record.get("trace_validation", {}),
                "expectation_validation": record.get("expectation_validation", {}),
            }
        )
    return {
        "schema_version": "citracer-modern-trace-index-v1",
        "panel_id": result.get("panel_id"),
        "trace_document_schema_version": TRACE_DOCUMENT_SCHEMA_VERSION,
        "traces": traces,
    }


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def format_duration(value: Any) -> str:
    try:
        return f"{float(value) / 1000.0:.2f}s"
    except (TypeError, ValueError):
        return "duration unavailable"


def read_http_error(exc: HTTPError) -> str:
    try:
        return exc.read().decode("utf-8", errors="replace")
    except OSError:
        return str(exc)


if __name__ == "__main__":
    raise SystemExit(main())
