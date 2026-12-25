from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator
from functools import lru_cache
from typing import Any

from citracer.core.model import digest

TRACE_APPLICATION_PREFIX = "citracer-trace:"

_DECLARE_CURSOR_RE = re.compile(
    r"^declare\s+[A-Za-z_][A-Za-z_0-9]*\s+cursor\s+for\s+",
    re.IGNORECASE,
)
_SQL_SCAN_RE = re.compile(
    r"(?P<gap>\s+|--[^\r\n]*)"
    r"|(?P<comment>/\*)"
    r"|(?P<escape>[Ee]'(?:''|\\[\s\S]|[^'\\])*(?:'|$))"
    r"""|(?P<quoted>'(?:''|[^'])*(?:'|$)|"(?:""|[^"])*(?:"|$))"""
    r"|(?P<dollar>\$(?:[^\W\d]\w*)?\$)"
    r"|(?P<word>[^\W\d][\w$]*)"
    r"|(?P<other>.)"
)
_COMMENT_BOUNDARY = re.compile(r"/\*|\*/")


def _sql_tokens(text: str) -> Iterator[tuple[str, str]]:
    """Scan layout and quotes using PostgreSQL's standard_conforming_strings=on."""
    pos = 0
    while pos < len(text):
        match = _SQL_SCAN_RE.match(text, pos)
        assert match is not None and match.lastgroup is not None
        pos = match.end()
        kind, token = match.lastgroup, match.group()
        if kind == "comment":
            depth = 1
            for boundary in _COMMENT_BOUNDARY.finditer(text, pos):
                depth += 1 if boundary.group() == "/*" else -1
                if depth == 0:
                    pos = boundary.end()
                    break
            else:
                pos = len(text)
            yield "gap", " "
        elif kind == "dollar":
            end = text.find(token, pos)
            pos = len(text) if end < 0 else end + len(token)
            yield "quoted", text[match.start():pos]
        elif kind == "escape":
            yield "quoted", "e" + token[1:]
        else:
            yield kind, token.lower() if kind == "word" else token


@lru_cache(maxsize=4096)
def _normalize_sql_cached(raw: str) -> str:
    text = _DECLARE_CURSOR_RE.sub("", raw.strip(), count=1)
    output: list[str] = []
    pending_space = False
    for kind, value in _sql_tokens(text):
        if kind == "gap":
            pending_space = True
            continue
        if pending_space and output:
            output.append(" ")
        pending_space = False
        output.append(value)
    return "".join(output).rstrip(";").rstrip()


def normalize_sql(sql: Any) -> str:
    """Normalize layout and comments while preserving quoted SQL values."""
    if not sql:
        return ""
    text = sql if type(sql) is str else str(sql)
    return _normalize_sql_cached(text)


def sql_hash(sql: Any) -> str:
    normalized = normalize_sql(sql)
    return digest(normalized) if normalized else ""


def has_top_level_order_by(sql: Any) -> bool:
    """Return whether the outer SQL statement contains an ORDER BY clause."""
    depth = 0
    after_order = False
    for kind, value in _sql_tokens(str(sql or "")):
        if kind == "gap":
            continue
        if value == "(":
            depth += 1
        elif value == ")":
            depth = max(0, depth - 1)
        if after_order and value == "by":
            return True
        after_order = depth == 0 and value == "order"
    return False


@lru_cache(maxsize=512)
def trace_application_name(trace_token: str) -> str:
    """Return a fixed-size marker that postgres_fdw can propagate safely."""
    marker = hashlib.sha256(trace_token.encode("utf-8")).hexdigest()[:32]
    return f"{TRACE_APPLICATION_PREFIX}{marker}"


def trace_identity_matches(value: Any, trace_token: str) -> bool:
    if not value:
        return False
    identity = value if type(value) is str else str(value)
    return (
        identity == trace_token
        or identity.startswith(trace_token + "-")
        or identity == trace_application_name(trace_token)
    )
