from __future__ import annotations

import json
from typing import Any


def decode_explain_plan_payload(payload: str) -> tuple[dict[str, Any], str | None]:
    """Decode PostgreSQL EXPLAIN JSON, preserving Citus text-only Remote Plan fields."""
    compatibility_adapter: str | None = None
    try:
        decoded = json.loads(payload)
    except json.JSONDecodeError:
        decoded = json.loads(quote_citus_remote_plan_lines(payload))
        compatibility_adapter = "citus_remote_plan_text_v1"

    if isinstance(decoded, list) and decoded and isinstance(decoded[0], dict):
        decoded = decoded[0]
    if not isinstance(decoded, dict):
        raise ValueError("EXPLAIN payload has no plan object")
    return decoded, compatibility_adapter


def quote_citus_remote_plan_lines(payload: str) -> str:
    """Turn Citus's unquoted Remote Plan text lines into a JSON string array."""
    lines = payload.splitlines()
    output: list[str] = []
    index = 0
    repaired = 0
    while index < len(lines):
        line = lines[index]
        if '"Remote Plan": [' not in line:
            output.append(line)
            index += 1
            continue

        output.append(line)
        index += 1
        remote_lines: list[str] = []
        while index < len(lines) and lines[index].strip() not in {"]", "],"}:
            if lines[index].strip():
                remote_lines.append(lines[index].strip())
            index += 1
        if index >= len(lines):
            raise ValueError("unterminated Citus Remote Plan field")

        indent = line[: len(line) - len(line.lstrip())] + "  "
        for position, remote_line in enumerate(remote_lines):
            comma = "," if position + 1 < len(remote_lines) else ""
            output.append(f"{indent}{json.dumps(remote_line)}{comma}")
        output.append(lines[index])
        repaired += 1
        index += 1

    if repaired == 0:
        raise ValueError("no Citus Remote Plan field was found")
    return "\n".join(output)
