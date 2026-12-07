from __future__ import annotations

import hashlib
import re
from functools import lru_cache
from typing import Any

from citracer.core.model import digest

TRACE_APPLICATION_PREFIX = "citracer-trace:"

_DECLARE_CURSOR_RE = re.compile(
    r"^declare\s+[A-Za-z_][A-Za-z_0-9]*\s+cursor\s+for\s+",
    re.IGNORECASE,
)
_DOLLAR_TAG_RE = re.compile(r"\$[A-Za-z_][A-Za-z_0-9]*\$|\$\$")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z_0-9$]*")
_SQL_SCAN_RE = re.compile(
    r"--[^\n]*\n?"
    r"|/\*[\s\S]*?(?:\*/|$)"
    r"|'(?:''|[^'])*(?:'|$)"
    r'|"(?:""|[^"])*(?:"|$)'
    r"|\$[A-Za-z_][A-Za-z_0-9]*\$|\$\$"
    r"|\s+"
    r"|[^'\"$\-\s/]+"
    r"|."
)


@lru_cache(maxsize=4096)
def _normalize_sql_cached(raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    text = _DECLARE_CURSOR_RE.sub("", text, count=1)
    output: list[str] = []
    pos = 0
    length = len(text)
    pending_space = False
    match_fn = _SQL_SCAN_RE.match
    while pos < length:
        match = match_fn(text, pos)
        assert match is not None
        tok = match.group(0)
        pos = match.end()
        first = tok[0]
        if first.isspace():
            pending_space = True
            continue
        if first == "-" and len(tok) >= 2 and tok[1] == "-":
            pending_space = True
            continue
        if first == "/" and len(tok) >= 2 and tok[1] == "*":
            pending_space = True
            continue
        if first == "'" or first == '"':
            if pending_space and output and output[-1] != " ":
                output.append(" ")
            pending_space = False
            output.append(tok)
            continue
        if first == "$" and len(tok) >= 2 and tok[-1] == "$":
            if pending_space and output and output[-1] != " ":
                output.append(" ")
            pending_space = False
            output.append(tok)
            end = text.find(tok, pos)
            if end < 0:
                output.append(text[pos:])
                break
            output.append(text[pos : end + len(tok)])
            pos = end + len(tok)
            continue
        if pending_space and output and output[-1] != " ":
            output.append(" ")
        pending_space = False
        output.append(tok.lower())
    return "".join(output).strip().rstrip(";").rstrip()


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
    tokens: list[tuple[str, int]] = []
    text = str(sql or "")
    index = 0
    depth = 0
    quote: str | None = None
    dollar_tag: str | None = None
    while index < len(text):
        if dollar_tag is not None:
            if text.startswith(dollar_tag, index):
                index += len(dollar_tag)
                dollar_tag = None
            else:
                index += 1
            continue
        char = text[index]
        if quote is not None:
            if char == quote:
                if index + 1 < len(text) and text[index + 1] == quote:
                    index += 2
                    continue
                quote = None
            index += 1
            continue
        if text.startswith("--", index):
            newline = text.find("\n", index + 2)
            index = len(text) if newline < 0 else newline + 1
            continue
        if text.startswith("/*", index):
            end = text.find("*/", index + 2)
            index = len(text) if end < 0 else end + 2
            continue
        if char in ("'", '"'):
            quote = char
            index += 1
            continue
        if char == "$":
            match = _DOLLAR_TAG_RE.match(text, index)
            if match:
                dollar_tag = match.group(0)
                index += len(dollar_tag)
                continue
        if char == "(":
            depth += 1
            index += 1
            continue
        if char == ")":
            depth = max(0, depth - 1)
            index += 1
            continue
        if char.isalpha() or char == "_":
            match = _IDENT_RE.match(text, index)
            if match:
                tokens.append((match.group(0).lower(), depth))
                index += len(match.group(0))
                continue
        index += 1
    return any(
        token == "order"
        and token_depth == 0
        and next_token == "by"
        and next_depth == 0
        for (token, token_depth), (next_token, next_depth) in zip(tokens, tokens[1:])
    )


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
