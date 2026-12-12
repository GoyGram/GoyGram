from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("goygram.mtproto")


def tl_bytes_at(b:bytes, p:int)->tuple[bytes,int]:
    n0 = b[p]
    p += 1
    if n0 == 254:
        n = int.from_bytes(b[p:p+3], "little")
        p += 3
        head = 4
    else:
        n = n0
        head = 1
    d = b[p:p+n]
    p += n
    pad = (4 - ((head + n) % 4)) % 4
    p += pad
    return d, p


def skip_tl_object(b:bytes, p:int)->int:
    if p + 4 > len(b):
        return len(b)
    cid = int.from_bytes(b[p:p+4], "little")
    p += 4
    if cid == 0x1cb5c415:
        if p + 4 > len(b):
            return len(b)
        cnt = int.from_bytes(b[p:p+4], "little", signed=True)
        p += 4
        for _ in range(max(cnt, 0)):
            p = skip_tl_object(b, p)
        return p
    if cid in {0x997275b5, 0xbc799737}:
        return p
    if cid == 0x2144ca19:
        p += 4
        _, p = tl_bytes_at(b, p)
        return p
    if cid in {0x31774388, 0xd3bc4b7a, 0x44747e9a}:
        flags = int.from_bytes(b[p:p+4], "little", signed=True); p += 4
        p += 8
        _, p = tl_bytes_at(b, p)
        _, p = tl_bytes_at(b, p)
        if flags & (1 << 1):
            _, p = tl_bytes_at(b, p)
        if flags & (1 << 4):
            _, p = tl_bytes_at(b, p)
        _, p = tl_bytes_at(b, p)
        if flags & (1 << 0):
            p += 4
        _, p = tl_bytes_at(b, p)
        _, p = tl_bytes_at(b, p)
        _, p = tl_bytes_at(b, p)
        p += 4
        if flags & (1 << 2):
            p += 4
        if flags & (1 << 3):
            p += 4
        if flags & (1 << 5):
            p += 4
        if flags & (1 << 6):
            p += 4
        return p
    return len(b)


def parse_user_obj(b:bytes)->dict[str,Any]|None:
    if len(b) < 12:
        return None
    cid = int.from_bytes(b[:4], "little")

    if cid in {0x020b1422, 0xb1b8cc83, 0x8f97c628, 0x5c0d0a2a, 0xd8576e2a, 0x7fe4ab4, 0x2e13f2c3, 0xebe8e785, 0x31774388, 0xd3bc4b7a}:
        return parse_user_obj_v4(b, cid)
    log.warning("Unsupported user constructor 0x%08x, raw_length=%s", cid, len(b))
    return None


def parse_user_obj_v4(b:bytes, cid:int)->dict[str,Any]|None:
    def _try_parse(with_flags2:bool)->dict[str,Any]|None:
        try:
            p = 4
            if with_flags2:
                flags = int.from_bytes(b[p:p+4], "little", signed=True); p += 4
                _flags2 = int.from_bytes(b[p:p+4], "little", signed=True); p += 4
            else:
                flags = int.from_bytes(b[p:p+4], "little", signed=True); p += 4
            user_id = int.from_bytes(b[p:p+8], "little", signed=False); p += 8
            if user_id == 0 or user_id > 10**12:
                return None
            access_hash = None
            if flags & (1 << 0):
                access_hash = int.from_bytes(b[p:p+8], "little", signed=True); p += 8
            first_name = None
            if flags & (1 << 1):
                raw, p = tl_bytes_at(b, p)
                first_name = raw.decode("utf-8", errors="ignore")
            last_name = None
            if flags & (1 << 2):
                raw, p = tl_bytes_at(b, p)
                last_name = raw.decode("utf-8", errors="ignore")
            username = None
            if flags & (1 << 3) or flags & (1 << 6):
                raw, p = tl_bytes_at(b, p)
                username = raw.decode("utf-8", errors="ignore")
            phone = None
            if flags & (1 << 4):
                raw, p = tl_bytes_at(b, p)
                phone = raw.decode("utf-8", errors="ignore")
            out: dict[str, Any] = {"id": user_id}
            if access_hash is not None:
                out["access_hash"] = access_hash
            if first_name:
                out["first_name"] = first_name
            if last_name:
                out["last_name"] = last_name
            if username:
                out["username"] = username
            if phone:
                out["phone"] = phone
            return out
        except Exception:
            return None
    try:
        result = _try_parse(True)
        if result is None:
            result = _try_parse(False)
        if result is None:
            log.warning("User parse: both modes failed for cid=0x%08x, raw_length=%s", cid, len(b))
        return result
    except Exception:
        log.warning("User parse exception for cid=0x%08x, raw_length=%s", cid, len(b))
        return None
