from __future__ import annotations

import json
import re
from typing import Any

from citracer.agent.citus_json import decode_explain_plan_payload

WORKER_APPLICATION_RE = re.compile(r"^citus_internal gpid=(?P<global_pid>\d+)$")
LOG_PID_RE = re.compile(r"\[(?P<pid>\d+)\]")
LOG_APPLICATION_RE = re.compile(r"\[app=(?P<application_name>[^]]*)\]")
PLAN_MARKER_RE = re.compile(r"duration:\s+(?P<duration_ms>[\d.]+)\s+ms\s+plan:\s*$")
LOG_EPOCH_RE = re.compile(r"\[epoch=(?P<epoch>\d+(?:\.\d+)?)\]")


def extract_auto_explain_documents(log_text: str) -> list[dict[str, Any]]:
    lines = log_text.splitlines()
    documents: list[dict[str, Any]] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        marker_match = PLAN_MARKER_RE.search(line)
        if marker_match is None:
            index += 1
            continue
        pid_match = LOG_PID_RE.search(line)
        application_match = LOG_APPLICATION_RE.search(line)
        epoch_match = LOG_EPOCH_RE.search(line)
        application_name = (
            application_match.group("application_name") if application_match else None
        )
        worker_match = WORKER_APPLICATION_RE.fullmatch(application_name or "")
        payload_lines: list[str] = []
        index += 1
        started = False
        while index < len(lines):
            candidate = lines[index]
            stripped = candidate.strip()
            if started and PLAN_MARKER_RE.search(candidate):
                break
            if not started and not stripped.startswith(("{", "[")):
                index += 1
                continue
            started = True
            payload_lines.append(candidate)
            index += 1
            payload = decode_auto_explain_payload(payload_lines)
            if payload is None:
                continue
            duration_ms = float(marker_match.group("duration_ms"))
            completed_at = float(epoch_match.group("epoch")) if epoch_match else None
            documents.append(
                {
                    "pid": int(pid_match.group("pid")) if pid_match else None,
                    "application_name": application_name,
                    "global_pid": int(worker_match.group("global_pid")) if worker_match else None,
                    "duration_ms": duration_ms,
                    "completed_at_unix": completed_at,
                    "started_at_unix": (
                        completed_at - duration_ms / 1000.0 if completed_at is not None else None
                    ),
                    "timing_source": (
                        "auto_explain_log_epoch_and_duration"
                        if completed_at is not None
                        else "auto_explain_duration_only"
                    ),
                    "capture_source": "postgres_auto_explain",
                    "plan": payload,
                }
            )
            break
    return documents


def select_documents(
    documents: list[dict[str, Any]],
    *,
    mode: str,
    trace_tokens: tuple[str, ...],
) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    for document in documents:
        application_name = str(document.get("application_name") or "")
        plan = document.get("plan")
        query_text = str(plan.get("Query Text") or "") if isinstance(plan, dict) else ""
        if mode == "worker" and document.get("global_pid") is not None:
            document["correlation_method"] = "citus_global_pid"
            selected.append(document)
        elif mode in {"gac", "regional"}:
            matched_by_application = any(
                application_name.startswith(token) for token in trace_tokens
            )
            matched_by_query = any(token in query_text for token in trace_tokens)
            if matched_by_application or matched_by_query:
                document["correlation_method"] = (
                    "application_name" if matched_by_application else "query_text_trace_token"
                )
                selected.append(document)
        elif mode == "all":
            document["correlation_method"] = "capture_window"
            selected.append(document)
    return selected


def decode_auto_explain_payload(lines: list[str]) -> dict[str, Any] | None:
    try:
        payload, _ = decode_explain_plan_payload("\n".join(lines))
    except (ValueError, json.JSONDecodeError):
        return None
    return payload
