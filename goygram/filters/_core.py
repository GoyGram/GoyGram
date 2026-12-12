# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from operator import eq, ge, le

from goygram.types.obj import Obj


@dataclass
class Filter:
    fn: Callable[[Obj], bool]
    name: str | None = None
    _left: Filter | None = field(default=None, repr=False)
    _right: Filter | None = field(default=None, repr=False)
    _op: str | None = field(default=None, repr=False)
    _async_fn: Callable[[Obj], Awaitable[bool]] | None = field(default=None, repr=False, kw_only=True)

    @property
    def requires_async(self) -> bool:
        return self._async_fn is not None

    async def matches(self, event: Obj) -> bool:
        fn = self._async_fn
        return await fn(event) if fn is not None else self(event)

    def __call__(self, event: Obj) -> bool:
        return bool(self.fn(event))

    def __and__(self, other: FilterLike) -> Filter:
        other = _as_filter(other)
        f = Filter(lambda e: self(e) and other(e), name="and")
        f._left = self
        f._right = other
        f._op = "&"

        async def check(e: Obj) -> bool:
            return await self.matches(e) and await other.matches(e)

        f._async_fn = _async_if(check, self, other)
        return f

    def __or__(self, other: FilterLike) -> Filter:
        other = _as_filter(other)
        f = Filter(lambda e: self(e) or other(e), name="or")
        f._left = self
        f._right = other
        f._op = "|"

        async def check(e: Obj) -> bool:
            return await self.matches(e) or await other.matches(e)

        f._async_fn = _async_if(check, self, other)
        return f

    def __invert__(self) -> Filter:
        f = Filter(lambda e: not self(e), name=f"not({self.name or '?'})")
        f._left = self
        f._op = "~"

        async def check(e: Obj) -> bool:
            return not await self.matches(e)

        f._async_fn = _async_if(check, self)
        return f

    def __xor__(self, other: FilterLike) -> Filter:
        other = _as_filter(other)
        f = Filter(lambda e: self(e) ^ other(e), name="xor")
        f._left = self
        f._right = other
        f._op = "^"

        async def check(e: Obj) -> bool:
            return await self.matches(e) ^ await other.matches(e)

        f._async_fn = _async_if(check, self, other)
        return f

    def __sub__(self, other: FilterLike) -> Filter:
        return self & ~_as_filter(other)

    def __repr__(self) -> str:
        if self.name:
            return f"Filter({self.name})"
        return "Filter(<lambda>)"

    def explain(self, event: Obj) -> str:
        lines: list[str] = []
        ok = self._explain(event, lines, 0)
        lines.append(f"RESULT: {'✓' if ok else '✗'}")
        return "\n".join(lines)

    def _explain(self, event: Obj, lines: list[str], depth: int) -> bool:
        prefix = "  " * depth
        if self._op == "&":
            la = self._left._explain(event, lines, depth) if self._left else False
            lines.append(f"{prefix}{la} & ...")
            rb = self._right._explain(event, lines, depth) if self._right else False
            ok = la and rb
            lines.append(f"{prefix}= {'✓' if ok else '✗'}")
            return ok
        if self._op == "|":
            la = self._left._explain(event, lines, depth) if self._left else False
            lines.append(f"{prefix}{la} | ...")
            rb = self._right._explain(event, lines, depth) if self._right else False
            ok = la or rb
            lines.append(f"{prefix}= {'✓' if ok else '✗'}")
            return ok
        if self._op == "~":
            la = self._left._explain(event, lines, depth) if self._left else False
            ok = not la
            lines.append(f"{prefix}~{la} = {'✓' if ok else '✗'}")
            return ok
        if self._op == "^":
            la = self._left._explain(event, lines, depth) if self._left else False
            lines.append(f"{prefix}{la} ^ ...")
            rb = self._right._explain(event, lines, depth) if self._right else False
            ok = la ^ rb
            lines.append(f"{prefix}= {'✓' if ok else '✗'}")
            return ok
        ok = self(event)
        name = self.name or "custom"
        lines.append(f"{prefix}{name}: {'✓' if ok else '✗'}")
        return ok

    def tree(self, depth: int = 0) -> str:
        prefix = "  " * depth
        if self._op == "&":
            out = f"{prefix}And\n"
            if self._left:
                out += self._left.tree(depth + 1)
            if self._right:
                out += self._right.tree(depth + 1)
            return out
        if self._op == "|":
            out = f"{prefix}Or\n"
            if self._left:
                out += self._left.tree(depth + 1)
            if self._right:
                out += self._right.tree(depth + 1)
            return out
        if self._op == "~":
            out = f"{prefix}Not\n"
            if self._left:
                out += self._left.tree(depth + 1)
            return out
        if self._op == "^":
            out = f"{prefix}Xor\n"
            if self._left:
                out += self._left.tree(depth + 1)
            if self._right:
                out += self._right.tree(depth + 1)
            return out
        return f"{prefix}{self.name or 'custom'}\n"


type FilterLike = Filter | Callable[[Obj], bool]


def _as_filter(value: FilterLike) -> Filter:
    return value if isinstance(value, Filter) else Filter(value)


def _async_if(fn: Callable[[Obj], Awaitable[bool]], *parts: Filter) -> Callable[[Obj], Awaitable[bool]] | None:
    return fn if any(part.requires_async for part in parts) else None


any_filter = Filter(lambda e: True, name="any")


none_filter = Filter(lambda e: False, name="none")


class func(Filter):
    def __init__(self, fn: Callable[[Obj], bool], name: str | None = None):
        super().__init__(fn=fn, name=name or f"func({getattr(fn, '__name__', 'λ')})")


def all_of(*filters: FilterLike) -> Filter:
    if not filters:
        return any_filter
    r = _as_filter(filters[0])
    for f in filters[1:]:
        r = r & f
    r.name = f"all_of({len(filters)})"
    return r


def any_of(*filters: FilterLike) -> Filter:
    if not filters:
        return none_filter
    r = _as_filter(filters[0])
    for f in filters[1:]:
        r = r | f
    r.name = f"any_of({len(filters)})"
    return r


def none_of(*filters: FilterLike) -> Filter:
    return ~any_of(*filters)


def _count_filters(name: str, op: Callable[[int, int], bool], n: int, filters: tuple[Filter, ...]) -> Filter:
    async def check(e: Obj) -> bool:
        total = 0
        for f in filters:
            total += await f.matches(e)
        return op(total, n)

    return Filter(
        lambda e: op(sum(1 for f in filters if f(e)), n),
        name=f"{name}({n},{len(filters)})",
        _async_fn=_async_if(check, *filters),
    )


def at_least(n: int, *filters: Filter) -> Filter:
    return _count_filters("at_least", ge, n, filters)


def at_most(n: int, *filters: Filter) -> Filter:
    return _count_filters("at_most", le, n, filters)


def exactly(n: int, *filters: Filter) -> Filter:
    return _count_filters("exactly", eq, n, filters)


def invert(f: Filter) -> Filter:
    return ~f


def if_(cond: Filter, then_f: Filter, else_f: Filter | None = None) -> Filter:
    ef = else_f or none_filter

    async def check(e: Obj) -> bool:
        return await (then_f if await cond.matches(e) else ef).matches(e)

    return Filter(
        lambda e: then_f(e) if cond(e) else ef(e),
        name="if_(...)",
        _async_fn=_async_if(check, cond, then_f, ef),
    )


def unless(filter_a: Filter, filter_b: Filter) -> Filter:
    return if_(~filter_b, filter_a)
