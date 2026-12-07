from __future__ import annotations

import re

DOLLAR_QUOTE_RE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$")


def one_sql_statement(value: str) -> str:
    statements = split_sql_statements(value)
    if len(statements) != 1:
        raise ValueError(
            "the trace API requires exactly one SQL statement; "
            f"received {len(statements)}"
        )
    return statements[0]


def split_sql_statements(value: str) -> list[str]:
    statements: list[str] = []
    start = 0
    index = 0
    state = "plain"
    dollar_tag = ""
    block_depth = 0
    while index < len(value):
        if state == "plain":
            if value.startswith("--", index):
                state = "line_comment"
                index += 2
                continue
            if value.startswith("/*", index):
                state = "block_comment"
                block_depth = 1
                index += 2
                continue
            if value[index] == "'":
                state = "single_quote"
                index += 1
                continue
            if value[index] == '"':
                state = "double_quote"
                index += 1
                continue
            if value[index] == "$":
                match = DOLLAR_QUOTE_RE.match(value, index)
                if match is not None:
                    dollar_tag = match.group(0)
                    state = "dollar_quote"
                    index = match.end()
                    continue
            if value[index] == ";":
                append_statement(statements, value[start:index])
                start = index + 1
            index += 1
            continue
        if state == "line_comment":
            if value[index] in "\r\n":
                state = "plain"
            index += 1
            continue
        if state == "block_comment":
            if value.startswith("/*", index):
                block_depth += 1
                index += 2
            elif value.startswith("*/", index):
                block_depth -= 1
                index += 2
                if block_depth == 0:
                    state = "plain"
            else:
                index += 1
            continue
        if state == "single_quote":
            if value[index] == "\\" and index + 1 < len(value):
                index += 2
            elif value[index] == "'" and value.startswith("''", index):
                index += 2
            elif value[index] == "'":
                state = "plain"
                index += 1
            else:
                index += 1
            continue
        if state == "double_quote":
            if value[index] == '"' and value.startswith('""', index):
                index += 2
            elif value[index] == '"':
                state = "plain"
                index += 1
            else:
                index += 1
            continue
        if state == "dollar_quote":
            closing = value.find(dollar_tag, index)
            if closing < 0:
                index = len(value)
            else:
                index = closing + len(dollar_tag)
                state = "plain"
    if state in {"single_quote", "double_quote", "dollar_quote", "block_comment"}:
        raise ValueError("SQL contains an unterminated quoted value or comment")
    append_statement(statements, value[start:])
    return statements


def append_statement(statements: list[str], value: str) -> None:
    candidate = value.strip()
    if candidate:
        statements.append(candidate)
