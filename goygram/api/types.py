# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations
from functools import lru_cache
from collections.abc import Sequence
from typing import Any, cast

_ATOM = {type(None), bool, int, float, str, bytes, bytearray, memoryview}


def is_hidden_bot_method(name: str) -> bool:
    return name.replace("_", "").casefold() in {"senddice", "mtsenddice", "itermembers"}


@lru_cache(maxsize=4096)
def camel(name: str) -> str:
    if "_" not in name:
        return name
    p = name.split("_")
    return p[0] + "".join(x[:1].upper() + x[1:] for x in p[1:])


@lru_cache(maxsize=4096)
def mtname(name: str) -> str:
    if name.startswith("mt_"):
        name = name[3:]
    if "." in name:
        return name
    p = name.split("_")
    if len(p) < 2:
        return name
    return p[0] + "." + p[1] + "".join(x[:1].upper() + x[1:] for x in p[2:])


def dump(v: object) -> Any:
    t = type(v)
    if t in _ATOM:
        return v
    if t is dict:
        return {k: dump(x) for k, x in cast("dict[object, object]", v).items() if x is not None}
    if t is list or t is tuple:
        return [dump(x) for x in cast("Sequence[object]", v)]
    fn = getattr(t, "to_dict", None)
    if fn is not None:
        return dump(fn(v))
    return v


__all__ = ["camel", "dump", "mtname"]
