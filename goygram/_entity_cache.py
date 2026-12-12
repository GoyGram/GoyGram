from __future__ import annotations

from collections import OrderedDict
from time import monotonic
from typing import Any, cast

type EntityKey = tuple[str, int | str]


class EntityCache:
    __slots__ = ("_capacity", "_ttl", "_entries")

    def __init__(self, *, capacity: int = 1024, ttl: float = 300.0) -> None:
        if capacity < 1 or not 0 < ttl < float("inf"):
            raise ValueError("entity cache requires a positive capacity and finite positive TTL")
        self._capacity = capacity
        self._ttl = ttl
        self._entries: OrderedDict[EntityKey, tuple[float, Any]] = OrderedDict()

    def get(self, key: EntityKey) -> Any:
        entry = self._entries.get(key)
        if entry is None:
            return None
        if monotonic() >= entry[0]:
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        return entry[1]

    def put(self, key: EntityKey, value: Any) -> None:
        if value is None or isinstance(value, dict) and cast(dict[object, object], value).get("ok") is False:
            self._entries.pop(key, None)
            return
        self._entries[key] = (monotonic() + self._ttl, value)
        self._entries.move_to_end(key)
        if len(self._entries) > self._capacity:
            self._entries.popitem(last=False)

    def __len__(self) -> int:
        return len(self._entries)
