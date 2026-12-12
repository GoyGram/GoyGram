from __future__ import annotations

import hashlib
import secrets
from functools import lru_cache
from hashlib import sha256
from typing import Any, cast


def _btoi(b: bytes) -> int:
    return int.from_bytes(b, "big")


def _itob(i: int) -> bytes:
    return i.to_bytes(256, "big")


@lru_cache(maxsize=16)
def _validate_group(modulus: int, generator: int) -> None:
    from goygram.transports._mtproto_auth import validate_dh_group

    try:
        validate_dh_group(modulus, generator)
    except RuntimeError as exc:
        raise ValueError("Invalid SRP group") from exc


def _compute_password_hash(algo: dict[str, Any], password: str) -> bytes:
    salt1 = bytes(algo["salt1"])
    salt2 = bytes(algo["salt2"])
    hash1 = sha256(salt1 + password.encode() + salt1).digest()
    hash2 = sha256(salt2 + hash1 + salt2).digest()
    hash3 = hashlib.pbkdf2_hmac("sha512", hash2, salt1, 100000)
    return sha256(salt2 + hash3 + salt2).digest()


def compute_password_check(state: dict[str, Any], password: str) -> tuple[int, bytes, bytes]:
    raw_algo = state.get("current_algo")
    if not isinstance(raw_algo, dict):
        raise ValueError("Invalid SRP algorithm parameters")
    algo = cast(dict[str, Any], raw_algo)
    raw_p = algo.get("p")
    if not isinstance(raw_p, (bytes, bytearray)) or len(raw_p) != 256:
        raise ValueError("Invalid SRP modulus length")
    p_bytes = bytes(raw_p)
    p = _btoi(p_bytes)
    if not (1 << 2047) < p < (1 << 2048):
        raise ValueError("Invalid SRP modulus")
    g = algo.get("g")
    if type(g) is not int:
        raise ValueError("Invalid SRP generator")
    raw_b = state.get("srp_B")
    if not isinstance(raw_b, (bytes, bytearray)) or not 248 <= len(raw_b) <= 256:
        raise ValueError("Invalid SRP server public value length")
    b = _btoi(bytes(raw_b))
    if not 0 < b < p:
        raise ValueError("Invalid SRP server public value")
    srp_id = state.get("srp_id")
    if type(srp_id) is not int or not -(1 << 63) <= srp_id < (1 << 63):
        raise ValueError("Invalid SRP ID")
    if not all(isinstance(algo.get(salt), (bytes, bytearray)) for salt in ("salt1", "salt2")):
        raise ValueError("Invalid SRP salt")
    _validate_group(p, g)
    g_bytes, b_bytes = _itob(g), _itob(b)
    x_bytes = _compute_password_hash(algo, password)
    x = _btoi(x_bytes)
    g_x = pow(g, x, p)
    k = _btoi(sha256(p_bytes + g_bytes).digest())
    kg_x = (k * g_x) % p
    while True:
        a_bytes = secrets.token_bytes(256)
        a = _btoi(a_bytes)
        a_pub = pow(g, a, p)
        a_pub_bytes = _itob(a_pub)
        u = _btoi(sha256(a_pub_bytes + b_bytes).digest())
        if u > 0:
            break
    g_b = (b - kg_x) % p
    s = pow(g_b, a + (u * x), p)
    k_bytes = sha256(_itob(s)).digest()
    m1_bytes = sha256(
        bytes(a ^ b for a, b in zip(sha256(p_bytes).digest(), sha256(g_bytes).digest()))
        + sha256(bytes(algo["salt1"])).digest()
        + sha256(bytes(algo["salt2"])).digest()
        + a_pub_bytes
        + b_bytes
        + k_bytes
    ).digest()
    return srp_id, a_pub_bytes, m1_bytes
