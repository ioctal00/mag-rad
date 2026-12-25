from __future__ import annotations

import math
import re
from typing import Any


_BYTE_MULTIPLIERS = {
    "b": 1,
    "byte": 1,
    "bytes": 1,
    "kb": 1024,
    "kib": 1024,
    "mb": 1024**2,
    "mib": 1024**2,
    "gb": 1024**3,
    "gib": 1024**3,
    "tb": 1024**4,
    "tib": 1024**4,
}


def parse_byte_size(value: Any) -> int | None:
    """Parse PostgreSQL/Citus byte-size text without changing its semantics."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return round(number) if math.isfinite(number) and number >= 0 else None
    match = re.fullmatch(
        r"\s*([0-9]+(?:\.[0-9]+)?)\s*(bytes?|b|kb|kib|mb|mib|gb|gib|tb|tib)\s*",
        str(value).replace(",", ""),
        flags=re.IGNORECASE,
    )
    if match is None:
        return None
    return round(float(match.group(1)) * _BYTE_MULTIPLIERS[match.group(2).lower()])
