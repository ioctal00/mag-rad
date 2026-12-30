from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

CATALOG_SCHEMA_VERSION = "citracer-trace-catalog-v1"
INDEX_SCHEMA_VERSION = "citracer-modern-trace-index-v1"
TRACE_SCHEMA_VERSION = "citracer-trace-document-v5"

_ACRONYMS = {
    "apac": "APAC",
    "fdw": "FDW",
    "gac": "GAC",
    "sql": "SQL",
}

_SAFE_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def build_latest_trace_catalog(
    campaign_root: Path,
    panel_path: Path,
    *,
    base_catalog_path: Path | None = None,
) -> dict[str, Any]:
    """Compose a catalog from the newest valid trace for each panel execution."""
    panel = _load_object(panel_path)
    execution_ids = {
        str(item["execution_id"]) for item in _object_list(panel, "executions")
    }
    selected: dict[str, tuple[int, dict[str, Any], Path]] = {}

    for index_path in campaign_root.glob("*/captures/modern-trace-index.json"):
        try:
            index = _load_object(index_path)
            indexed_traces = _object_list(index, "traces")
        except (OSError, json.JSONDecodeError, ValueError):
            continue
        if index.get("schema_version") != INDEX_SCHEMA_VERSION:
            continue
        if index.get("trace_document_schema_version") != TRACE_SCHEMA_VERSION:
            continue
        rank = index_path.stat().st_mtime_ns
        for trace in indexed_traces:
            execution_id = str(trace.get("execution_id") or "")
            if execution_id not in execution_ids or not _is_valid_trace(trace):
                continue
            candidate = (rank, trace, index_path.resolve())
            if execution_id not in selected or rank > selected[execution_id][0]:
                selected[execution_id] = candidate

    missing = sorted(execution_ids - set(selected))
    if missing:
        raise ValueError(
            "campaign corpus has no valid trace for panel executions: "
            + ", ".join(missing)
        )

    traces = {execution_id: item[1] for execution_id, item in selected.items()}
    sources = sorted({item[2] for item in selected.values()}, key=str)
    return _build_trace_catalog(
        traces,
        panel,
        source={
            "kind": "composite_campaign_trace_indexes",
            "panel_id": str(panel.get("panel_id") or ""),
            "trace_indexes": [str(path) for path in sources],
        },
        base_catalog_path=base_catalog_path,
    )


def build_trace_catalog(
    index_path: Path,
    panel_path: Path,
    *,
    base_catalog_path: Path | None = None,
) -> dict[str, Any]:
    index = _load_object(index_path)
    panel = _load_object(panel_path)
    if index.get("schema_version") != INDEX_SCHEMA_VERSION:
        raise ValueError(f"trace index must use {INDEX_SCHEMA_VERSION}")
    if index.get("trace_document_schema_version") != TRACE_SCHEMA_VERSION:
        raise ValueError(f"trace index must reference {TRACE_SCHEMA_VERSION}")

    traces = {
        str(item["execution_id"]): item for item in _object_list(index, "traces")
    }
    return _build_trace_catalog(
        traces,
        panel,
        source={
            "kind": "campaign_trace_index",
            "panel_id": str(panel.get("panel_id") or index.get("panel_id") or ""),
            "trace_index": str(index_path.resolve()),
        },
        base_catalog_path=base_catalog_path,
    )


def relocate_trace_catalog(
    catalog: dict[str, Any],
    *,
    local_source_root: Path,
    installed_source_root: Path,
    run_store_root: Path,
) -> dict[str, Any]:
    """Point a locally built catalog at an existing controller installation."""
    local_root = local_source_root.resolve()
    installed_root = installed_source_root
    run_root = run_store_root
    relocated = deepcopy(catalog)

    for template in _object_list(relocated, "query_templates"):
        local_path = Path(str(template.get("sql_path") or "")).resolve()
        try:
            relative_path = local_path.relative_to(local_root)
        except ValueError as exc:
            raise ValueError(
                f"query template is outside the local source root: {local_path}"
            ) from exc
        template["sql_path"] = str(installed_root / relative_path)

    for example in _object_list(relocated, "examples"):
        local_trace_path = Path(str(example.get("trace_path") or "")).resolve()
        document = _load_object(local_trace_path)
        run_id = str(document.get("trace_token") or "")
        if not _SAFE_RUN_ID.fullmatch(run_id):
            raise ValueError(f"trace has an unsafe or missing trace_token: {local_trace_path}")
        remote_run = run_root / run_id
        example["trace_path"] = str(remote_run / "trace" / "trace-document.json")
        example["sql_path"] = str(remote_run / "query.sql")

    source = relocated.setdefault("source", {})
    if not isinstance(source, dict):
        raise ValueError("catalog source must be an object")
    source["deployment"] = {
        "run_store_root": str(run_root),
        "source_root": str(installed_root),
    }
    return relocated


def _build_trace_catalog(
    traces: dict[str, dict[str, Any]],
    panel: dict[str, Any],
    *,
    source: dict[str, Any],
    base_catalog_path: Path | None,
) -> dict[str, Any]:
    executions = {
        str(item["execution_id"]): item for item in _object_list(panel, "executions")
    }
    missing = sorted(set(executions) - set(traces))
    if missing:
        raise ValueError(f"trace index is missing panel executions: {', '.join(missing)}")

    pair_by_execution: dict[str, dict[str, str]] = {}
    for comparison in _object_list(panel, "comparisons"):
        pair_id = str(comparison["comparison_id"])
        pair_title = _display_title(pair_id)
        for role in ("before", "after"):
            execution_id = str(comparison[f"{role}_execution_id"])
            pair_by_execution[execution_id] = {
                "pair_id": pair_id,
                "pair_title": pair_title,
                "pair_role": role,
            }

    examples: list[dict[str, Any]] = []
    for execution_id, execution in executions.items():
        trace = traces[execution_id]
        validation = trace.get("trace_validation")
        if not _is_valid_trace(trace) or not isinstance(validation, dict):
            raise ValueError(f"execution {execution_id} is not a complete trace")
        trace_path = Path(str(validation.get("path") or "")).expanduser().resolve()
        query_path = trace_path.parents[1] / "query.sql"

        expectation = trace.get("expectation_validation")
        expectation_status = (
            str(expectation.get("status") or "not_declared")
            if isinstance(expectation, dict)
            else "not_declared"
        )
        label = str(execution.get("label") or execution_id)
        description = f"{label[:1].upper() + label[1:]}. Collector validation is complete."
        if expectation_status == "unsupported":
            description += " The requested planner mechanism was not produced by this Citus run."

        tags = _unique_strings(
            [
                str(execution.get("phase") or ""),
                str(execution.get("logical_question_id") or ""),
                str(execution.get("query_variant_id") or ""),
                expectation_status,
                "campaign",
            ]
        )
        example: dict[str, Any] = {
            "example_id": execution_id,
            "title": label[:1].upper() + label[1:],
            "description": description,
            "trace_path": str(trace_path),
            "sql_path": str(query_path),
            "tags": tags,
            "facts": {
                "phase": str(execution.get("phase") or "unknown"),
                "evidence": "complete",
                "scenario_checks": expectation_status,
                "trace_schema": TRACE_SCHEMA_VERSION,
            },
        }
        example.update(pair_by_execution.get(execution_id, {}))
        examples.append(example)

    return {
        "schema_version": CATALOG_SCHEMA_VERSION,
        "source": source,
        "query_templates": _absolute_query_templates(base_catalog_path),
        "examples": examples,
    }


def _is_valid_trace(trace: dict[str, Any]) -> bool:
    validation = trace.get("trace_validation")
    if trace.get("status") != "complete" or not isinstance(validation, dict):
        return False
    if validation.get("status") != "passed":
        return False
    trace_path = Path(str(validation.get("path") or "")).expanduser().resolve()
    if not trace_path.is_file():
        return False
    query_path = trace_path.parents[1] / "query.sql"
    if not query_path.is_file():
        return False
    try:
        document = _load_object(trace_path)
    except (OSError, json.JSONDecodeError, ValueError):
        return False
    return document.get("schema_version") == TRACE_SCHEMA_VERSION


def write_trace_catalog(catalog: dict[str, Any], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")


def _absolute_query_templates(base_catalog_path: Path | None) -> list[dict[str, Any]]:
    if base_catalog_path is None:
        return []
    catalog = _load_object(base_catalog_path)
    templates = _object_list(catalog, "query_templates")
    result: list[dict[str, Any]] = []
    for template in templates:
        item = dict(template)
        sql_path = (base_catalog_path.parent / str(item.get("sql_path") or "")).resolve()
        if not sql_path.is_file():
            raise ValueError(f"query template SQL is missing: {sql_path}")
        item["sql_path"] = str(sql_path)
        result.append(item)
    return result


def _load_object(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected a JSON object in {path}")
    return value


def _object_list(value: dict[str, Any], key: str) -> list[dict[str, Any]]:
    items = value.get(key)
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise ValueError(f"{key} must be a list of objects")
    return items


def _display_title(value: str) -> str:
    words = re.split(r"[-_]+", value)
    return " ".join(_ACRONYMS.get(word.lower(), word.capitalize()) for word in words)


def _unique_strings(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))
