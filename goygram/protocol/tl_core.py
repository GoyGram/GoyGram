# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations
import struct
import secrets
import time
from dataclasses import dataclass
from hashlib import sha1, sha256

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


@dataclass
class IntermediateTransport:
    def pack(self, payload: bytes) -> bytes:
        return len(payload).to_bytes(4, "little") + payload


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


class MTMessage:
    @staticmethod
    def unencrypted(msg_id: int, body: bytes) -> bytes:
        return i64(0) + i64(msg_id) + i32(len(body)) + body


class MTCodec:
    REQ_PQ_MULTI = 0xBE7E8EF1
    REQ_DH_PARAMS = 0xD712E4BE
    SET_CLIENT_DH_PARAMS = 0xF5045F1F
    P_Q_INNER_DATA = 0x83C95AEC
    CLIENT_DH_INNER = 0x6643B654

    def req_pq_multi(self, nonce: bytes) -> bytes:
        return u32(self.REQ_PQ_MULTI) + nonce

    def req_dh_params(
        self, *, nonce: bytes, server_nonce: bytes, p: bytes, q: bytes, fp: int, encrypted_data: bytes
    ) -> bytes:
        return (
            u32(self.REQ_DH_PARAMS)
            + nonce
            + server_nonce
            + tl_bytes(p)
            + tl_bytes(q)
            + i64(fp)
            + tl_bytes(encrypted_data)
        )

    def set_client_dh_params(self, *, nonce: bytes, server_nonce: bytes, encrypted_data: bytes) -> bytes:
        return u32(self.SET_CLIENT_DH_PARAMS) + nonce + server_nonce + tl_bytes(encrypted_data)

    def p_q_inner_data(
        self, *, pq: bytes, p: bytes, q: bytes, nonce: bytes, server_nonce: bytes, new_nonce: bytes
    ) -> bytes:
        return u32(self.P_Q_INNER_DATA) + tl_bytes(pq) + tl_bytes(p) + tl_bytes(q) + nonce + server_nonce + new_nonce

    def client_dh_inner(self, *, nonce: bytes, server_nonce: bytes, retry_id: int, g_b: bytes) -> bytes:
        return u32(self.CLIENT_DH_INNER) + nonce + server_nonce + i64(retry_id) + tl_bytes(g_b)


def factorize(pq: int) -> tuple[int, int]:
    if pq <= 2:
        raise ValueError("pq must be greater than 2")
    if pq % 2 == 0:
        return 2, pq // 2
    from math import gcd

    for c in range(1, 100):
        x = secrets.randbelow(pq - 2) + 2
        y = x
        d = 1
        while d == 1:
            x = (x * x + c) % pq
            y = (y * y + c) % pq
            y = (y * y + c) % pq
            d = gcd(abs(x - y), pq)
        if d != pq:
            return (min(d, pq // d), max(d, pq // d))
    raise ValueError("cant factorize pq")


def kdf(new_nonce: bytes, server_nonce: bytes) -> tuple[bytes, bytes]:
    a = sha1(new_nonce + server_nonce).digest()
    b = sha1(server_nonce + new_nonce).digest()
    c = sha1(new_nonce + new_nonce).digest()
    key = a + b[:12]
    iv = b[12:20] + c + new_nonce[:4]
    return key, iv


def kdf_msg(auth_key: bytes, msg_key: bytes, to_server: bool = True) -> tuple[bytes, bytes]:
    x = 0 if to_server else 8
    a = sha256(msg_key + auth_key[x : x + 36]).digest()
    b = sha256(auth_key[40 + x : 76 + x] + msg_key).digest()
    return a[:8] + b[8:24] + a[24:32], b[:8] + a[8:24] + b[24:32]


def rsa_pad_encrypt(data: bytes, n: int, e: int) -> bytes:
    if len(data) > 235:
        raise ValueError("legacy RSA payload exceeds 235 bytes")
    d = sha1(data).digest() + data
    d += secrets.token_bytes(255 - len(d))
    return pow(int.from_bytes(d, "big"), e, n).to_bytes(256, "big")


def build_msg_container(messages: list[tuple[int, int, bytes]]) -> bytes:
    raw = struct.pack("<I", 0x73F1F8DC) + struct.pack("<i", len(messages))
    for msg_id, seqno, body in messages:
        raw += struct.pack("<q", msg_id) + struct.pack("<i", seqno) + struct.pack("<i", len(body)) + body
    return raw
