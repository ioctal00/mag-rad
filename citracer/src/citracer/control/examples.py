from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from citracer.trace.document import prepare_trace_document

EXAMPLE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


@dataclass(frozen=True)
class TraceExample:
    example_id: str
    title: str
    description: str
    trace_path: Path
    sql_path: Path | None
    tags: tuple[str, ...]
    facts: dict[str, Any]
    pair_id: str | None = None
    pair_title: str | None = None
    pair_role: str | None = None

    def summary(self) -> dict[str, Any]:
        summary = {
            "example_id": self.example_id,
            "title": self.title,
            "description": self.description,
            "tags": list(self.tags),
            "facts": self.facts,
            "sql": self.sql_path.read_text(encoding="utf-8") if self.sql_path else None,
            "trace_size_bytes": self.trace_path.stat().st_size,
        }
        if self.pair_id:
            summary.update(
                {
                    "pair_id": self.pair_id,
                    "pair_title": self.pair_title,
                    "pair_role": self.pair_role,
                }
            )
        return summary

    def trace(self) -> dict[str, Any]:
        value = json.loads(self.trace_path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or not str(value.get("schema_version", "")).startswith(
            "citracer-trace-document-"
        ):
            raise ValueError(f"example {self.example_id!r} is not a Citracer trace document")
        return prepare_trace_document(value)


@dataclass(frozen=True)
class QueryTemplate:
    template_id: str
    title: str
    description: str
    sql_path: Path
    category: str
    target_roles: tuple[str, ...]
    tags: tuple[str, ...]
    expected_behavior: str
    runtime_class: str
    recommended: bool

    def summary(self) -> dict[str, Any]:
        return {
            "template_id": self.template_id,
            "title": self.title,
            "description": self.description,
            "sql": self.sql_path.read_text(encoding="utf-8"),
            "category": self.category,
            "target_roles": list(self.target_roles),
            "tags": list(self.tags),
            "expected_behavior": self.expected_behavior,
            "runtime_class": self.runtime_class,
            "recommended": self.recommended,
        }


class TraceExampleCatalog:
    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._examples, self._templates = self._load(path) if path else ((), ())

    def list(self) -> list[dict[str, Any]]:
        return [example.summary() for example in self._examples]

    def get(self, example_id: str) -> TraceExample:
        if not EXAMPLE_ID_RE.fullmatch(example_id):
            raise ValueError("invalid example ID")
        for example in self._examples:
            if example.example_id == example_id:
                return example
        raise KeyError(f"unknown trace example: {example_id}")

    def list_templates(self) -> list[dict[str, Any]]:
        return [template.summary() for template in self._templates]

    def __len__(self) -> int:
        return len(self._examples)

    @staticmethod
    def _load(path: Path) -> tuple[tuple[TraceExample, ...], tuple[QueryTemplate, ...]]:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("schema_version") != "citracer-trace-catalog-v1":
            raise ValueError("trace catalog must use citracer-trace-catalog-v1")
        items = raw.get("examples")
        if not isinstance(items, list):
            raise ValueError("trace catalog examples must be a list")
        examples: list[TraceExample] = []
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("trace catalog entries must be objects")
            example_id = str(item.get("example_id") or "")
            if not EXAMPLE_ID_RE.fullmatch(example_id):
                raise ValueError(f"invalid example ID: {example_id!r}")
            trace_path = _catalog_path(path, item.get("trace_path"), suffix=".json")
            sql_path = (
                _catalog_path(path, item.get("sql_path"), suffix=".sql")
                if item.get("sql_path")
                else None
            )
            facts = item.get("facts") or {}
            if not isinstance(facts, dict):
                raise ValueError(f"facts for {example_id!r} must be an object")
            pair_id = str(item.get("pair_id") or "") or None
            pair_title = str(item.get("pair_title") or "") or None
            pair_role = str(item.get("pair_role") or "") or None
            if pair_id and not EXAMPLE_ID_RE.fullmatch(pair_id):
                raise ValueError(f"invalid pair ID for {example_id!r}: {pair_id!r}")
            if any((pair_id, pair_title, pair_role)) and not all((pair_id, pair_title, pair_role)):
                raise ValueError(
                    f"pair_id, pair_title and pair_role must be provided together for {example_id!r}"
                )
            if pair_role not in {None, "before", "after"}:
                raise ValueError(f"invalid pair role for {example_id!r}: {pair_role!r}")
            examples.append(
                TraceExample(
                    example_id=example_id,
                    title=str(item.get("title") or example_id),
                    description=str(item.get("description") or ""),
                    trace_path=trace_path,
                    sql_path=sql_path,
                    tags=tuple(str(tag) for tag in item.get("tags", [])),
                    facts=facts,
                    pair_id=pair_id,
                    pair_title=pair_title,
                    pair_role=pair_role,
                )
            )
        if len({item.example_id for item in examples}) != len(examples):
            raise ValueError("trace catalog contains duplicate example IDs")
        _validate_example_pairs(examples)
        templates_raw = raw.get("query_templates", [])
        if not isinstance(templates_raw, list):
            raise ValueError("trace catalog query_templates must be a list")
        templates: list[QueryTemplate] = []
        for item in templates_raw:
            if not isinstance(item, dict):
                raise ValueError("query template entries must be objects")
            template_id = str(item.get("template_id") or "")
            if not EXAMPLE_ID_RE.fullmatch(template_id):
                raise ValueError(f"invalid query template ID: {template_id!r}")
            templates.append(
                QueryTemplate(
                    template_id=template_id,
                    title=str(item.get("title") or template_id),
                    description=str(item.get("description") or ""),
                    sql_path=_catalog_path(path, item.get("sql_path"), suffix=".sql"),
                    category=str(item.get("category") or "other"),
                    target_roles=tuple(str(role) for role in item.get("target_roles", ["gac"])),
                    tags=tuple(str(tag) for tag in item.get("tags", [])),
                    expected_behavior=str(item.get("expected_behavior") or ""),
                    runtime_class=str(item.get("runtime_class") or "unknown"),
                    recommended=bool(item.get("recommended", False)),
                )
            )
        if len({item.template_id for item in templates}) != len(templates):
            raise ValueError("trace catalog contains duplicate query template IDs")
        if sum(item.recommended for item in templates) > 1:
            raise ValueError("trace catalog may define only one recommended query template")
        return tuple(examples), tuple(templates)


def _catalog_path(catalog: Path, value: Any, *, suffix: str) -> Path:
    candidate = (catalog.parent / str(value or "")).resolve()
    if candidate.suffix.lower() != suffix or not candidate.is_file():
        raise ValueError(f"trace catalog file is missing or has the wrong type: {candidate}")
    return candidate


def _validate_example_pairs(examples: list[TraceExample]) -> None:
    pairs: dict[str, list[TraceExample]] = {}
    for example in examples:
        if example.pair_id:
            pairs.setdefault(example.pair_id, []).append(example)
    for pair_id, members in pairs.items():
        roles = [member.pair_role for member in members]
        titles = {member.pair_title for member in members}
        if sorted(roles) != ["after", "before"]:
            raise ValueError(f"trace pair {pair_id!r} must contain one before and one after example")
        if len(titles) != 1:
            raise ValueError(f"trace pair {pair_id!r} must use one pair title")
