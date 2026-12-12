# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import re as _re
from collections.abc import Callable, Iterable
from typing import Any, cast

from goygram.types.obj import Obj

from ._core import Filter


def _safe_cmp(a: Any, b: Any, op: str) -> bool:
    try:
        if op == ">":
            return a > b
        if op == "<":
            return a < b
        if op == ">=":
            return a >= b
        return a <= b
    except TypeError:
        return False


class _MagicAttr:
    __slots__ = ("_path",)

    def __init__(self, path: tuple[str | tuple[object], ...] = ()) -> None:
        self._path = path

    def __getattr__(self, name: str) -> "_MagicAttr":
        if name.startswith("_") and name != "_":
            raise AttributeError(name)
        return _MagicAttr(self._path + (name,))

    def __getitem__(self, key: Any) -> "_MagicAttr":
        return _MagicAttr(self._path + ((key,),))

    def _resolve(self, e: Obj) -> Any:
        cur: Any = e
        for step in self._path:
            if isinstance(step, tuple):
                try:
                    cur = cur[step[0]]
                except (KeyError, IndexError, TypeError):
                    return None
            else:
                cur = getattr(cur, step, None)
                if cur is None:
                    return None
        return cur

    def _wrap(self, fn: Callable[[Obj], bool], name: str) -> Filter:
        return Filter(fn=fn, name=name)

    def __eq__(self, other: object) -> Any:
        return self._wrap(
            lambda e: self._resolve(e) == other,
            f"F{'.'.join(str(s) for s in self._path)} == {other!r}",
        )

    def __ne__(self, other: object) -> Any:
        return self._wrap(
            lambda e: self._resolve(e) != other,
            f"F{'.'.join(str(s) for s in self._path)} != {other!r}",
        )

    def __gt__(self, other: Any) -> Filter:
        return self._wrap(
            lambda e: _safe_cmp(self._resolve(e), other, ">"),
            f"F.{'.'.join(str(s) for s in self._path)} > {other!r}",
        )

    def __lt__(self, other: Any) -> Filter:
        return self._wrap(
            lambda e: _safe_cmp(self._resolve(e), other, "<"),
            f"F.{'.'.join(str(s) for s in self._path)} < {other!r}",
        )

    def __ge__(self, other: Any) -> Filter:
        return self._wrap(
            lambda e: _safe_cmp(self._resolve(e), other, ">="),
            f"F.{'.'.join(str(s) for s in self._path)} >= {other!r}",
        )

    def __le__(self, other: Any) -> Filter:
        return self._wrap(
            lambda e: _safe_cmp(self._resolve(e), other, "<="),
            f"F.{'.'.join(str(s) for s in self._path)} <= {other!r}",
        )

    def __invert__(self) -> Filter:
        return self._wrap(
            lambda e: not bool(self._resolve(e)),
            f"~F.{'.'.join(str(s) for s in self._path)}",
        )

    def contains(self, other: Any) -> Filter:
        def chk(e: Obj) -> bool:
            try:
                return other in (self._resolve(e) or "")
            except (TypeError, ValueError):
                return False

        return self._wrap(chk, f"F.{'.'.join(str(s) for s in self._path)}.contains({other!r})")

    def startswith(self, p: str) -> Filter:
        return self._wrap(
            lambda e: isinstance(value := self._resolve(e), str) and value.startswith(p),
            f"F.{'.'.join(str(s) for s in self._path)}.startswith({p!r})",
        )

    def endswith(self, p: str) -> Filter:
        return self._wrap(
            lambda e: isinstance(value := self._resolve(e), str) and value.endswith(p),
            f"F.{'.'.join(str(s) for s in self._path)}.endswith({p!r})",
        )

    def matches(self, pattern: str, flags: int = 0) -> Filter:
        rx = _re.compile(pattern, flags)
        return self._wrap(
            lambda e: isinstance(value := self._resolve(e), str) and rx.search(value) is not None,
            f"F.{'.'.join(str(s) for s in self._path)}.matches({pattern!r})",
        )

    def in_(self, others: Any) -> Filter:
        seq = tuple(cast(Iterable[object], others)) if isinstance(others, (list, tuple, set)) else others
        return self._wrap(
            lambda e: self._resolve(e) in seq,
            f"F.{'.'.join(str(s) for s in self._path)}.in_({others!r})",
        )


F = _MagicAttr()


class filter_data(Filter):
    def __init__(self, **kwargs: Any):
        self._spec = kwargs
        has_async = any(isinstance(v, Filter) and v.requires_async for v in kwargs.values())
        super().__init__(
            fn=self._matches_event,
            name=f"filter_data({kwargs})",
            _async_fn=self._matches_event_async if has_async else None,
        )

    def _matches_event(self, e: Obj) -> bool:
        for k, v in self._spec.items():
            if isinstance(v, Filter):
                if not v(e):
                    return False
            elif getattr(e, k, None) != v:
                return False
        return True

    async def _matches_event_async(self, e: Obj) -> bool:
        for k, v in self._spec.items():
            if isinstance(v, Filter):
                if not await v.matches(e):
                    return False
            elif getattr(e, k, None) != v:
                return False
        return True
