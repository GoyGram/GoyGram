# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations
import struct
import time
from hashlib import sha256

VECTOR_ID = 0x1CB5C415


def i32(v: int) -> bytes:
    return struct.pack("<i", v)


def u32(v: int) -> bytes:
    return struct.pack("<I", v)


def i64(v: int) -> bytes:
    return struct.pack("<q", v)


def pad4(n: int) -> int:
    return -n % 4


def tl_bytes(b: bytes) -> bytes:
    n = len(b)
    if n < 254:
        x = bytes([n]) + b
    else:
        x = b"\xfe" + n.to_bytes(3, "little") + b
    return x + (b"\x00" * pad4(len(x)))


def tl_str(s: str) -> bytes:
    return tl_bytes(s.encode())


class Reader:
    def __init__(self, b: bytes):
        self.b = b
        self.p = 0

    def take(self, n: int) -> bytes:
        if self.p < 0 or n < 0 or n > len(self.b) - self.p:
            raise ValueError("unexpected eof or invalid length")
        x = self.b[self.p : self.p + n]
        self.p += n
        return x

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def i32(self) -> int:
        return struct.unpack("<i", self.take(4))[0]

    def i64(self) -> int:
        return struct.unpack("<q", self.take(8))[0]

    def tl_bytes(self) -> bytes:
        n0 = self.take(1)[0]
        if n0 == 255:
            raise ValueError("invalid TL bytes length")
        if n0 == 254:
            n = int.from_bytes(self.take(3), "little")
            head = 4
        else:
            n = n0
            head = 1
        d = self.take(n)
        self.take(pad4(head + n))
        return d

    def tl_string(self) -> str:
        b = self.tl_bytes()
        return b.decode("utf-8", errors="replace")


class MsgIdGen:
    def __init__(self) -> None:
        self._last = 0
        self._adjustment = 0

    def next(self) -> int:
        candidate = (int(time.time() * 4294967296) + self._adjustment) & ~3
        if candidate & 0xFFFFFFFF == 0:
            candidate += 4
        self._last = max(candidate, self._last + 4)
        if self._last & 0xFFFFFFFF == 0:
            self._last += 4
        return self._last

    def synchronize(self, server_msg_id: int) -> bool:
        self._adjustment = server_msg_id - int(time.time() * 4294967296)
        return (server_msg_id & ~3) < self._last

    def new_session(self) -> None:
        self._last = 0


def kdf_msg(auth_key: bytes, msg_key: bytes, to_server: bool = True) -> tuple[bytes, bytes]:
    x = 0 if to_server else 8
    a = sha256(msg_key + auth_key[x : x + 36]).digest()
    b = sha256(auth_key[40 + x : 76 + x] + msg_key).digest()
    return a[:8] + b[8:24] + a[24:32], b[:8] + a[8:24] + b[24:32]


def build_msg_container(messages: list[tuple[int, int, bytes]]) -> bytes:
    raw = struct.pack("<I", 0x73F1F8DC) + struct.pack("<i", len(messages))
    for msg_id, seqno, body in messages:
        raw += struct.pack("<q", msg_id) + struct.pack("<i", seqno) + struct.pack("<i", len(body)) + body
    return raw
