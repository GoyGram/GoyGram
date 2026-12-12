from __future__ import annotations

import logging
import struct
from collections.abc import Callable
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


def parse_phone_code_hash(result: bytes) -> str | None:
    try:
        reader = Reader(result)
        cid = reader.u32()
        if cid == 0xF8827EBF:
            _ = reader.tl_bytes()
            return reader.tl_string()
        if cid == 0xD7CEF980:
            _ = reader.tl_bytes()
            return reader.tl_string()
        if cid != 0x5E002502:
            return None
        flags = reader.u32()
        sent_code_type = reader.u32()

        if sent_code_type in {0x3DBB5986, 0xC000BBA2, 0x5353E5A7}:
            _ = reader.i32()
        elif sent_code_type == 0xAB03C6D9:
            _ = reader.tl_string()
        elif sent_code_type == 0x82006484:
            _ = reader.tl_bytes()
            _ = reader.i32()
        elif sent_code_type == 0xF450F59B:
            type_flags = reader.u32()
            if type_flags & (1 << 0) or type_flags & (1 << 1):
                pass
            _ = reader.tl_string()
            _ = reader.i32()
            if type_flags & (1 << 3):
                _ = reader.i32()
            if type_flags & (1 << 4):
                _ = reader.i32()
        elif sent_code_type == 0xA5491DEA:
            _ = reader.u32()
        elif sent_code_type == 0xD9565C39:
            _ = reader.tl_string()
            _ = reader.i32()
        elif sent_code_type == 0x9FD736:
            type_flags = reader.u32()
            if type_flags & (1 << 0):
                _ = reader.tl_bytes()
            if type_flags & (1 << 2):
                _ = reader.i64()
                _ = reader.tl_bytes()
            if type_flags & (1 << 1):
                _ = reader.tl_string()
                _ = reader.i32()
            _ = reader.i32()
        elif sent_code_type in {0xA416AC81, 0xB37794AF}:
            type_flags = reader.u32()
            if type_flags & 1:
                _ = reader.tl_string()
        else:
            return None
        if flags & (1 << 1):
            _ = reader.u32()
        if flags & (1 << 2):
            _ = reader.i32()
        return reader.tl_string()
    except (IndexError, struct.error, UnicodeError, ValueError):
        return None


def parse_auth_result(result: bytes, auth_key: bytes | None) -> dict[str, Any] | None:
    reader = Reader(result)
    try:
        cid = reader.u32()
        if cid not in (0x44747E9A, 0x2EA2C0D4):
            return None
        flags = reader.u32()
        if cid == 0x44747E9A:
            if flags & 1:
                reader.u32()
            return {"ok": True, "auth_key": auth_key or b""}
        if flags & (1 << 1):
            reader.i32()
        if flags & 1:
            reader.i32()
        if flags & (1 << 2):
            reader.tl_bytes()
        user = parse_user_obj(result[reader.p :])
        if user is None:
            return None
        return {"ok": True, "auth_key": auth_key or b"", "user": user}
    except ValueError:
        return None


def parse_account_password(result: bytes) -> dict[str, Any] | None:
    reader = Reader(result)
    try:
        if reader.u32() != 0x957B50FB:
            return None
        flags = reader.u32()
        out: dict[str, Any] = {
            "ok": True,
            "has_recovery": bool(flags & 1),
            "has_secure_values": bool(flags & (1 << 1)),
            "has_password": bool(flags & (1 << 2)),
        }
        if flags & (1 << 2):
            algo_cid = reader.u32()
            if algo_cid != 0x3A912D4A:
                return {
                    "ok": False,
                    "error": f"UNSUPPORTED_PASSWORD_ALGO_{algo_cid:x}",
                    "error_message": f"UNSUPPORTED_PASSWORD_ALGO_{algo_cid:x}",
                }
            salt1 = reader.tl_bytes()
            salt2 = reader.tl_bytes()
            g = reader.i32()
            prime = reader.tl_bytes()
            out["current_algo"] = {"salt1": salt1, "salt2": salt2, "g": g, "p": prime}
            out["srp_B"] = reader.tl_bytes()
            out["srp_id"] = reader.i64()
        if flags & (1 << 3):
            out["hint"] = reader.tl_bytes().decode("utf-8", errors="ignore")
        return out
    except ValueError:
        return None


def parse_login_token(result: bytes, parse_auth: Callable[[bytes], dict[str, Any] | None]) -> dict[str, Any] | None:
    reader = Reader(result)
    try:
        cid = reader.u32()
        if cid == 0x629F1980:
            expires = reader.i32()
            return {"ok": True, "type": "loginToken", "expires": expires, "token": reader.tl_bytes()}
        if cid == 0x068E9916:
            dc_id = reader.i32()
            return {"ok": True, "type": "loginTokenMigrateTo", "dc_id": dc_id, "token": reader.tl_bytes()}
        if cid == 0x390D5C5E:
            if len(result) - reader.p < 4:
                return None
            auth_bytes = result[reader.p :]
            parsed = parse_auth(auth_bytes)
            if parsed:
                parsed["type"] = "loginTokenSuccess"
                return parsed
            return {"ok": True, "type": "loginTokenSuccess", "raw": auth_bytes.hex()}
    except ValueError:
        return None
    return None
