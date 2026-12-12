from __future__ import annotations

from bisect import bisect_left as _bisect_left
import re as _re
from typing import Any, cast


def human_size(n: Any) -> str:
    try:
        v = float(n)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(v) < 1024 or unit == "TB":
            return f"{v:.1f} {unit}" if unit != "B" else f"{int(v)} B"
        v /= 1024
    return f"{v:.1f} TB"


def human_duration(seconds: Any) -> str:
    try:
        s = int(seconds)
    except (TypeError, ValueError, OverflowError):
        return "?"
    sign = "-" if s < 0 else ""
    s = abs(s)
    if s < 60:
        return f"{sign}{s}s"
    m, sec = divmod(s, 60)
    if m < 60:
        return f"{sign}{m}m {sec}s"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{sign}{h}h {m}m"
    d, h = divmod(h, 24)
    return f"{sign}{d}d {h}h"


def chunk_text(text: str, size: int = 4096, tail: str = "\n\n") -> list[str]:
    if size <= 0:
        raise ValueError("size must be positive")
    out: list[str] = []
    start = 0
    end = len(text)
    while start < end:
        stop = min(start + size, end)
        if stop < end:
            lower = start + size // 2
            split = text.rfind("\n", lower, stop)
            if split < 0:
                split = max(text.rfind(" ", lower, stop), text.rfind("\t", lower, stop))
            if split >= start:
                stop = split + 1
        out.append(text[start:stop])
        start = stop
    return out


def md5(s: str) -> str:
    import hashlib

    return hashlib.md5(s.encode()).hexdigest()


def now_ts() -> int:
    import time

    return int(time.time())


def plural_ru(n: int, one: str, few: str, many: str) -> str:
    n = abs(n) % 100
    if 11 <= n <= 14:
        return many
    d = n % 10
    if d == 1:
        return one
    if 2 <= d <= 4:
        return few
    return many


def json_dumps(obj: Any, indent: int | None = 2) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False, indent=indent)


def progress_bar(done: int, total: int, width: int = 10) -> str:
    width = max(0, width)
    if total <= 0:
        return "[" + " " * width + "]"
    done = max(0, min(done, total))
    filled = int((2 * width * done + total) // (2 * total))
    return "[" + "#" * filled + " " * (width - filled) + "]"


def b64e(s: str | bytes) -> str:
    import base64

    if isinstance(s, str):
        s = s.encode()
    return base64.b64encode(s).decode()


def b64d(s: str) -> bytes:
    import base64

    data = b"".join(s.encode("ascii").split())
    if b"=" not in data:
        data += b"=" * (-len(data) % 4)
    return base64.b64decode(data, validate=True)


def rand_id() -> int:
    import secrets

    return secrets.randbits(63)


def len_s(s: Any) -> int:
    return len(str(s)) if s is not None else 0


def extract_sent_message(result: Any) -> dict[str, Any] | None:
    if result is None:
        return None
    if not isinstance(result, dict):
        obj_id = getattr(result, "message_id", None) or getattr(result, "id", None)
        if obj_id is not None:
            return {"id": obj_id, "message_id": obj_id}
        return None
    result = cast(dict[str, Any], result)
    inner = result.get("result") if isinstance(result.get("result"), dict) else result
    if not isinstance(inner, dict):
        return None
    inner = cast(dict[str, Any], inner)
    updates: list[object] = inner.get("updates") or []
    for upd in updates:
        msg = cast(dict[str, object], upd).get("message") if isinstance(upd, dict) else None
        if isinstance(msg, dict):
            msg = cast(dict[str, Any], msg)
            if msg.get("id") is not None:
                return msg
    if inner.get("_") == "updateShortSentMessage":
        return dict(inner)
    if inner.get("id") is not None or inner.get("message_id") is not None:
        return inner
    if result.get("id") is not None:
        return result
    return None


_NON_BMP = _re.compile("[\U00010000-\U0010ffff]")


def u16_length(s: str) -> int:
    return len(s) if s.isascii() else len(s.encode("utf-16-le", "surrogatepass")) // 2


def fix_utf16_entities(plain: str, ents: list[dict[str, Any]]) -> None:
    if not ents or plain.isascii():
        return
    if len(ents) <= 2:
        for entity in ents:
            start = entity["offset"]
            end = start + entity["length"]
            entity["offset"] = u16_length(plain[:start]) if start else 0
            entity["length"] = u16_length(plain[start:end])
        return
    n = len(plain)
    extra = u16_length(plain) - n
    if not extra:
        return
    if extra * 16 < n:
        astral = [match.start() for match in _NON_BMP.finditer(plain)]
        for entity in ents:
            start = entity["offset"]
            end = start + entity["length"]
            before = _bisect_left(astral, start)
            entity["offset"] += before
            entity["length"] += _bisect_left(astral, end, before) - before
        return
    try:
        from goygram.ext import utf16_fix_entities

        utf16_fix_entities(plain, ents)
        return
    except (ImportError, UnicodeEncodeError):
        pass
    m = [0] * (n + 1)
    u = 0
    i = 0
    while i < n:
        m[i] = u
        u += 1 + (ord(plain[i]) > 0xFFFF)
        i += 1
    m[n] = u
    for e in ents:
        o = e["offset"]
        ln = e["length"]
        e["offset"] = m[o]
        e["length"] = m[o + ln] - m[o]


def finish_entities(plain: str, entities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for entity in entities:
        start = entity["offset"]
        end = start + entity["length"]
        while end > start and plain[end - 1].isspace():
            end -= 1
        if end > start:
            entity["length"] = end - start
            kept.append(entity)
    fix_utf16_entities(plain, kept)
    return kept
