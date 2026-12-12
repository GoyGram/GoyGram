from __future__ import annotations

import logging
from typing import Any

from goygram.protocol.tl_core import VECTOR_ID, Reader

log = logging.getLogger("goygram.mtproto")

_MAX_TL_SKIP_DEPTH = 64
_MAX_TL_VECTOR_ITEMS = 1_000_000
_USER_EMPTY = 0xD3BC4B7A
_USER_FLAGS2 = frozenset((0x020B1422, 0xB1B8CC83, 0x8F97C628, 0x31774388))
_USER_LEGACY = frozenset((0x5C0D0A2A, 0xD8576E2A, 0x07FE4AB4, 0x2E13F2C3, 0xEBE8E785))
_USER_TEXT_FIELDS = ("first_name", "last_name", "username", "phone")


def tl_bytes_at(b: bytes, p: int) -> tuple[bytes, int]:
    reader = Reader(b)
    reader.p = p
    value = reader.tl_bytes()
    return value, reader.p


def _skip_object(reader: Reader, remaining: int) -> None:
    if remaining <= 0:
        raise ValueError("TL object nesting limit exceeded")
    cid = reader.u32()
    if cid == VECTOR_ID:
        count = reader.i32()
        if not 0 <= count <= min(_MAX_TL_VECTOR_ITEMS, (len(reader.b) - reader.p) // 4):
            raise ValueError("invalid TL vector count")
        for _ in range(count):
            _skip_object(reader, remaining - 1)
    elif cid in (0x997275B5, 0xBC799737):
        return
    elif cid == 0x2144CA19:
        reader.i32()
        reader.tl_bytes()
    elif cid == _USER_EMPTY:
        reader.i64()
    else:
        raise ValueError("cannot skip unsupported TL object")


def skip_tl_object(b: bytes, p: int) -> int:
    reader = Reader(b)
    reader.p = p
    try:
        _skip_object(reader, _MAX_TL_SKIP_DEPTH)
    except ValueError:
        return len(b)
    return reader.p


def parse_user_obj(b: bytes) -> dict[str, Any] | None:
    if len(b) < 4:
        return None
    cid = int.from_bytes(b[:4], "little")
    if cid == _USER_EMPTY or cid in _USER_FLAGS2 or cid in _USER_LEGACY:
        return parse_user_obj_v4(b, cid)
    log.warning("Unsupported user constructor 0x%08x, raw_length=%s", cid, len(b))
    return None


def _parse_user_prefix(b: bytes, cid: int, *, with_flags2: bool, known_layout: bool) -> dict[str, Any]:
    reader = Reader(b)
    if reader.u32() != cid:
        raise ValueError("unexpected user constructor")
    if cid == _USER_EMPTY:
        user_id = reader.i64()
        if user_id <= 0:
            raise ValueError("invalid user id")
        return {"id": user_id}
    flags = reader.u32()
    if with_flags2:
        reader.u32()
    user_id = reader.i64()
    if user_id <= 0 or (not known_layout and user_id > 10**12):
        raise ValueError("invalid user id")
    out: dict[str, Any] = {"id": user_id}
    if flags & 1:
        out["access_hash"] = reader.i64()
    for bit, name in enumerate(_USER_TEXT_FIELDS, start=1):
        if flags & (1 << bit):
            text = reader.tl_bytes().decode("utf-8", errors="ignore")
            if text:
                out[name] = text
    return out


def parse_user_obj_v4(b: bytes, cid: int) -> dict[str, Any] | None:
    if cid == _USER_EMPTY or cid in _USER_FLAGS2:
        try:
            return _parse_user_prefix(b, cid, with_flags2=cid in _USER_FLAGS2, known_layout=True)
        except ValueError:
            pass
    elif cid in _USER_LEGACY:
        for with_flags2 in (True, False):
            try:
                return _parse_user_prefix(b, cid, with_flags2=with_flags2, known_layout=False)
            except ValueError:
                continue
    log.warning("User parse failed for cid=0x%08x, raw_length=%s", cid, len(b))
    return None
