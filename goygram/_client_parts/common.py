from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast


def find_ctor(payload: Any, ctor: str) -> dict[str, Any] | None:
    if isinstance(payload, dict):
        payload = cast(dict[str, Any], payload)
        if payload.get("_") == ctor:
            return payload
        for v in payload.values():
            found = find_ctor(v, ctor)
            if found is not None:
                return found
    elif isinstance(payload, (list, tuple)):
        for item in cast(Sequence[object], payload):
            found = find_ctor(item, ctor)
            if found is not None:
                return found
    return None


def is_filter(obj: object) -> bool:
    from goygram.filters import Filter

    return isinstance(obj, Filter)
