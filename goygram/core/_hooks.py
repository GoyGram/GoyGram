from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any, Self, SupportsIndex, cast, overload


class HookList[T](list[T]):
    __slots__ = ("snapshot",)
    snapshot: tuple[T, ...]

    def __init__(self, items: Iterable[T] = ()) -> None:
        super().__init__(items)
        self.snapshot = tuple(self)

    def append(self, value: T, /) -> None:
        super().append(value)
        self.snapshot = (*self.snapshot, value)

    def clear(self) -> None:
        super().clear()
        self.snapshot = ()

    def extend(self, iterable: Iterable[T], /) -> None:
        try:
            super().extend(iterable)
        finally:
            self.snapshot = tuple(self)

    def insert(self, index: SupportsIndex, value: T, /) -> None:
        super().insert(index, value)
        self.snapshot = tuple(self)

    def pop(self, index: SupportsIndex = -1, /) -> T:
        value = super().pop(index)
        self.snapshot = tuple(self)
        return value

    def remove(self, value: T, /) -> None:
        super().remove(value)
        self.snapshot = tuple(self)

    def reverse(self) -> None:
        super().reverse()
        self.snapshot = tuple(self)

    def sort(self, *, key: Callable[[T], Any] | None = None, reverse: bool = False) -> None:
        try:
            super().sort(key=cast("Callable[[T], Any]", key), reverse=reverse)
        finally:
            self.snapshot = tuple(self)

    @overload
    def __setitem__(self, key: SupportsIndex, value: T, /) -> None: ...

    @overload
    def __setitem__(self, key: slice, value: Iterable[T], /) -> None: ...

    def __setitem__(self, key: SupportsIndex | slice, value: T | Iterable[T], /) -> None:
        if isinstance(key, slice):
            super().__setitem__(key, cast(Iterable[T], value))
        else:
            super().__setitem__(key, cast("T", value))
        self.snapshot = tuple(self)

    def __delitem__(self, key: SupportsIndex | slice, /) -> None:
        super().__delitem__(key)
        self.snapshot = tuple(self)

    def __iadd__(self, value: Iterable[T], /) -> Self:
        self.extend(value)
        return self

    def __imul__(self, count: SupportsIndex, /) -> Self:
        super().__imul__(count)
        self.snapshot = tuple(self)
        return self
