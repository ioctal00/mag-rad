from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any

PROTOCOL_VERSION = "citracer-node-agent-v1"
IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


@dataclass(frozen=True)
class CollectorRequest:
    name: str
    options: dict[str, Any]


@dataclass(frozen=True)
class CaptureRequest:
    capture_id: str
    trace_tokens: tuple[str, ...]
    collectors: tuple[CollectorRequest, ...]
    ttl_seconds: float


def parse_capture_request(value: Any, *, max_ttl_seconds: float) -> CaptureRequest:
    if not isinstance(value, dict):
        raise ValueError("capture request must be an object")
    unknown = set(value) - {"capture_id", "trace_tokens", "collectors", "ttl_seconds"}
    if unknown:
        raise ValueError(f"unknown capture request fields: {sorted(unknown)}")

    capture_id = str(value.get("capture_id") or f"capture-{uuid.uuid4().hex}")
    validate_identifier(capture_id, "capture_id")

    raw_tokens = value.get("trace_tokens", [])
    if not isinstance(raw_tokens, list) or len(raw_tokens) > 32:
        raise ValueError("trace_tokens must be a list with at most 32 items")
    trace_tokens = tuple(str(item) for item in raw_tokens)
    for token in trace_tokens:
        validate_identifier(token, "trace token")

    raw_collectors = value.get("collectors")
    if not isinstance(raw_collectors, list) or not raw_collectors:
        raise ValueError("collectors must be a non-empty list")
    if len(raw_collectors) > 16:
        raise ValueError("at most 16 collectors may be requested")
    collectors: list[CollectorRequest] = []
    seen: set[str] = set()
    for raw in raw_collectors:
        if not isinstance(raw, dict) or set(raw) - {"name", "options"}:
            raise ValueError("each collector must contain only name and options")
        name = str(raw.get("name") or "")
        validate_identifier(name, "collector name")
        if name in seen:
            raise ValueError(f"collector requested more than once: {name}")
        options = raw.get("options", {})
        if not isinstance(options, dict):
            raise ValueError(f"collector options must be an object: {name}")
        seen.add(name)
        collectors.append(CollectorRequest(name=name, options=dict(options)))

    ttl = float(value.get("ttl_seconds", min(max_ttl_seconds, 900.0)))
    if not 1.0 <= ttl <= max_ttl_seconds:
        raise ValueError(f"ttl_seconds must be between 1 and {max_ttl_seconds:g}")
    return CaptureRequest(capture_id, trace_tokens, tuple(collectors), ttl)


def validate_identifier(value: str, label: str) -> str:
    if not IDENTIFIER_RE.fullmatch(value):
        raise ValueError(f"invalid {label}: {value!r}")
    return value
