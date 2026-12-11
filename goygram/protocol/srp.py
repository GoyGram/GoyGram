from __future__ import annotations

import hashlib
import secrets
from hashlib import sha256
from typing import Any


def _btoi(b: bytes) -> int:
    return int.from_bytes(b, "big")


def _itob(i: int) -> bytes:
    return i.to_bytes(256, "big")


def _compute_password_hash(algo: dict[str, Any], password: str) -> bytes:
    salt1 = bytes(algo["salt1"])
    salt2 = bytes(algo["salt2"])
    hash1 = sha256(salt1 + password.encode() + salt1).digest()
    hash2 = sha256(salt2 + hash1 + salt2).digest()
    hash3 = hashlib.pbkdf2_hmac("sha512", hash2, salt1, 100000)
    return sha256(salt2 + hash3 + salt2).digest()


def compute_password_check(state: dict[str, Any], password: str) -> tuple[int, bytes, bytes]:
    algo = dict(state["current_algo"])
    p_bytes = bytes(algo["p"])
    p = _btoi(p_bytes)
    g = int(algo["g"])
    g_bytes = _itob(g)
    b_bytes = bytes(state["srp_B"])
    b = _btoi(b_bytes)
    srp_id = int(state["srp_id"])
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
