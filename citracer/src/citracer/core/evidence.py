from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from citracer.core.model import canonical_json


@dataclass(frozen=True)
class OutputPolicy:
    detail_level: str = "compact"
    evidence_ref_limit: int | None = 8
    detail_item_limit: int | None = 50

    def __post_init__(self) -> None:
        if self.detail_level not in {"compact", "full"}:
            raise ValueError("detail_level must be compact or full")
        if self.evidence_ref_limit is not None and self.evidence_ref_limit < 0:
            raise ValueError("evidence_ref_limit cannot be negative")
        if self.detail_item_limit is not None and self.detail_item_limit < 0:
            raise ValueError("detail_item_limit cannot be negative")

    @property
    def embed_artifact_payloads(self) -> bool:
        return self.detail_level == "full"

    @classmethod
    def for_detail_level(cls, detail_level: str) -> OutputPolicy:
        return cls(
            detail_level=detail_level,
            evidence_ref_limit=None if detail_level == "full" else 8,
            detail_item_limit=None if detail_level == "full" else 50,
        )


def evidence_reference_summary(
    references: Iterable[Any], policy: OutputPolicy
) -> dict[str, Any]:
    values = sorted({str(value) for value in references if value is not None})
    limit = policy.evidence_ref_limit
    selected = values if limit is None else values[:limit]
    checksum = hashlib.sha256(canonical_json(values).encode("utf-8")).hexdigest()
    return {
        "evidence_refs": selected,
        "evidence_ref_count": len(values),
        "evidence_refs_sha256": checksum,
        "evidence_refs_truncated": len(selected) < len(values),
    }


def collection_summary(items: Iterable[Any], policy: OutputPolicy) -> dict[str, Any]:
    values = list(items)
    limit = policy.detail_item_limit
    selected = values if limit is None else values[:limit]
    checksum = hashlib.sha256(canonical_json(values).encode("utf-8")).hexdigest()
    return {
        "items": selected,
        "item_count": len(values),
        "items_sha256": checksum,
        "items_truncated": len(selected) < len(values),
    }
