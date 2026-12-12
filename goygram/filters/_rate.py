# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import time as _time
from collections import OrderedDict, deque
from typing import Any, Literal

from goygram.types.obj import Obj

from ._core import Filter, FilterLike
from ._event import event_int


def _async_inner(inner: FilterLike | None) -> Filter | None:
    return inner if isinstance(inner, Filter) and inner.requires_async else None


class once(Filter):
    def __init__(self, inner: FilterLike | None = None):
        self._ok = False
        self._inner = inner
        self._async_inner = _async_inner(inner)
        super().__init__(
            fn=self._matches_event,
            name="once",
            _async_fn=self._matches_event_async if self._async_inner is not None else None,
        )

    def _matches_event(self, e: Obj) -> bool:
        if self._ok:
            return False
        ok = self._inner(e) if self._inner else True
        if ok:
            self._ok = True
        return ok

    async def _matches_event_async(self, e: Obj) -> bool:
        inner = self._async_inner
        if inner is None:
            return self._matches_event(e)
        if self._ok or not await inner.matches(e) or self._ok:
            return False
        self._ok = True
        return True


class limit(Filter):
    def __init__(self, n: int, inner: FilterLike | None = None):
        self._max = n
        self._cnt = 0
        self._inner = inner
        self._async_inner = _async_inner(inner)
        super().__init__(
            fn=self._matches_event,
            name=f"limit({n})",
            _async_fn=self._matches_event_async if self._async_inner is not None else None,
        )

    def _matches_event(self, e: Obj) -> bool:
        if self._cnt >= self._max:
            return False
        ok = self._inner(e) if self._inner else True
        if ok:
            self._cnt += 1
        return ok

    async def _matches_event_async(self, e: Obj) -> bool:
        inner = self._async_inner
        if inner is None:
            return self._matches_event(e)
        if self._cnt >= self._max or not await inner.matches(e) or self._cnt >= self._max:
            return False
        self._cnt += 1
        return True


class every_n(Filter):
    def __init__(self, n: int, inner: FilterLike | None = None):
        if type(n) is not int or n < 1:
            raise ValueError("every_n requires an integer n >= 1")
        self._n = n
        self._cnt = 0
        self._inner = inner
        self._async_inner = _async_inner(inner)
        super().__init__(
            fn=self._matches_event,
            name=f"every_n({n})",
            _async_fn=self._matches_event_async if self._async_inner is not None else None,
        )

    def _matches_event(self, e: Obj) -> bool:
        ok = self._inner(e) if self._inner else True
        if not ok:
            return False
        self._cnt = (self._cnt + 1) % self._n
        return not self._cnt

    async def _matches_event_async(self, e: Obj) -> bool:
        inner = self._async_inner
        if inner is None:
            return self._matches_event(e)
        if not await inner.matches(e):
            return False
        self._cnt = (self._cnt + 1) % self._n
        return not self._cnt


_MAX_RATE_KEYS = 4096


_RATE_PRUNE_LIMIT = 16


class _RateBuckets[T](OrderedDict[str, tuple[float, T]]):
    _sweep_at = float("inf")

    def __init__(self, overflow: Literal["reject", "evict"]) -> None:
        super().__init__()
        if overflow not in ("reject", "evict"):
            raise ValueError("rate overflow must be 'reject' or 'evict'")
        self.evict = overflow == "evict"

    def age(self, now: float, *, inclusive: bool = False) -> None:
        if now < self._sweep_at or (now == self._sweep_at and not inclusive):
            return
        for _ in range(_RATE_PRUNE_LIMIT):
            if not self:
                self._sweep_at = float("inf")
                return
            first = next(iter(self))
            expires = self[first][0]
            if now < expires or (now == expires and not inclusive):
                self._sweep_at = expires
                return
            self.popitem(last=False)

    def remember(self, key: str, expires: float, value: T) -> bool:
        if len(self) >= _MAX_RATE_KEYS and key not in self:
            if not self.evict or not self:
                return False
            self.popitem(last=False)
        if not self:
            self._sweep_at = expires
        self[key] = (expires, value)
        self.move_to_end(key)
        return True


class cooldown(Filter):
    """At capacity, reject new keys unless overflow="evict" forgets the oldest limit."""

    def __init__(
        self,
        seconds: float,
        inner: FilterLike | None = None,
        key: str = "chat_id",
        *,
        overflow: Literal["reject", "evict"] = "reject",
    ):
        self._secs = seconds
        self._last = _RateBuckets[None](overflow)
        self._inner = inner
        self._async_inner = _async_inner(inner)
        self._key = key
        super().__init__(
            fn=self._matches_event,
            name=f"cooldown({seconds}s)",
            _async_fn=self._matches_event_async if self._async_inner is not None else None,
        )

    def _ready(self, key: str, now: float) -> bool:
        if self._secs <= 0:
            return True
        self._last.age(now, inclusive=True)
        previous = self._last.get(key)
        return now >= previous[0] if previous is not None else len(self._last) < _MAX_RATE_KEYS or self._last.evict

    def _matches_event(self, e: Obj) -> bool:
        key = str(getattr(e, self._key, "__g__"))
        now = _time.monotonic()
        if not self._ready(key, now) or (self._inner is not None and not self._inner(e)):
            return False
        return self._secs <= 0 or self._last.remember(key, now + self._secs, None)

    async def _matches_event_async(self, e: Obj) -> bool:
        inner = self._async_inner
        if inner is None:
            return self._matches_event(e)
        key = str(getattr(e, self._key, "__g__"))
        if not self._ready(key, _time.monotonic()) or not await inner.matches(e):
            return False
        now = _time.monotonic()
        return self._ready(key, now) and (self._secs <= 0 or self._last.remember(key, now + self._secs, None))


class throttled(Filter):
    """At capacity, reject new keys unless overflow="evict" forgets the oldest limit."""

    def __init__(
        self,
        rate: int,
        per: float,
        inner: FilterLike | None = None,
        key: str = "chat_id",
        *,
        overflow: Literal["reject", "evict"] = "reject",
    ):
        self._rate = rate
        self._per = per
        self._win = _RateBuckets[deque[float]](overflow)
        self._inner = inner
        self._async_inner = _async_inner(inner)
        self._key = key
        super().__init__(
            fn=self._matches_event,
            name=f"throttled({rate}/{per}s)",
            _async_fn=self._matches_event_async if self._async_inner is not None else None,
        )

    def _ready(self, key: str, now: float) -> bool:
        if self._rate <= 0:
            return False
        self._win.age(now)
        previous = self._win.get(key)
        if previous is None:
            return len(self._win) < _MAX_RATE_KEYS or self._win.evict
        ts = previous[1]
        cutoff = now - self._per
        while ts and ts[0] < cutoff:
            ts.popleft()
        return len(ts) < self._rate

    def _record(self, key: str, now: float) -> bool:
        previous = self._win.get(key)
        ts = previous[1] if previous is not None else deque[float]()
        ts.append(now)
        return self._win.remember(key, now + self._per, ts)

    def _matches_event(self, e: Obj) -> bool:
        key = str(getattr(e, self._key, "__g__"))
        now = _time.monotonic()
        if not self._ready(key, now) or (self._inner is not None and not self._inner(e)):
            return False
        return self._record(key, now)

    async def _matches_event_async(self, e: Obj) -> bool:
        inner = self._async_inner
        if inner is None:
            return self._matches_event(e)
        key = str(getattr(e, self._key, "__g__"))
        if not self._ready(key, _time.monotonic()) or not await inner.matches(e):
            return False
        now = _time.monotonic()
        return self._ready(key, now) and self._record(key, now)


class edited_recently(Filter):
    def __init__(self, within: float = 300.0):
        def chk(e: Obj) -> bool:
            raw: dict[str, Any] | None = getattr(e, "raw", {})
            if not isinstance(raw, dict):
                return False
            d = raw.get("edit_date")
            o = raw.get("date")
            edited = event_int(d)
            original = event_int(o)
            return edited is not None and original is not None and 0 <= edited - original <= within

        super().__init__(fn=chk, name=f"edited_recently({within})")


class time_window(Filter):
    def __init__(self, start_hour: int, end_hour: int, tz: int = 0):
        def chk(e: Obj) -> bool:
            import time as _t

            h = (_t.gmtime().tm_hour + tz) % 24
            if start_hour <= end_hour:
                return start_hour <= h < end_hour
            return h >= start_hour or h < end_hour

        super().__init__(fn=chk, name=f"time_window({start_hour}-{end_hour})")


class weekday(Filter):
    def __init__(self, *days: int):
        ds = set(days)

        def chk(e: Obj) -> bool:
            import time as _t

            return _t.gmtime().tm_wday in ds

        super().__init__(fn=chk, name=f"weekday({days})")


class random_chance(Filter):
    def __init__(self, p: float):
        def chk(e: Obj) -> bool:
            import random as _r

            return _r.random() < p

        super().__init__(fn=chk, name=f"random_chance({p})")
