import hashlib
import unittest
from hashlib import sha256
from unittest.mock import patch

from goygram.protocol.srp import compute_password_check
from goygram.transports._mtproto_auth import _TELEGRAM_DH_PRIME


def _digest(raw):
    return sha256(raw).digest()


class PasswordProofTest(unittest.TestCase):
    def setUp(self):
        self.prime = _TELEGRAM_DH_PRIME
        self.p_bytes = self.prime.to_bytes(256, "big")
        self.password = "test password"
        self.algo = {"p": self.p_bytes, "g": 3, "salt1": b"first salt", "salt2": b"second salt"}
        self.state = {"current_algo": self.algo, "srp_id": 47}
        first_salt, second_salt = self.algo["salt1"], self.algo["salt2"]
        first = _digest(first_salt + self.password.encode() + first_salt)
        second = _digest(second_salt + first + second_salt)
        derived = hashlib.pbkdf2_hmac("sha512", second, first_salt, 100000)
        self.x = int.from_bytes(_digest(second_salt + derived + second_salt), "big")
        self.v = pow(3, self.x, self.prime)
        self.k = int.from_bytes(_digest(self.p_bytes + (3).to_bytes(256, "big")), "big")
        self.server_exponent = 12345
        self.state["srp_B"] = ((self.k * self.v + pow(3, self.server_exponent, self.prime)) % self.prime).to_bytes(256, "big")

    def test_password_proof_matches_server_computation(self):
        with patch("goygram.protocol.srp.secrets.token_bytes", return_value=bytes(range(256))):
            srp_id, public, proof = compute_password_check(self.state, self.password)
        self.assertEqual(srp_id, 47)
        self.assertEqual(len(public), 256)
        self.assertEqual(hashlib.sha256(public).hexdigest(), "5a6121b88303c209ca550110abaf7a46068b0347e4b7904c3c3b9ea55e8de9cb")
        server_public = self.state["srp_B"]
        u = int.from_bytes(_digest(public + server_public), "big")
        server_secret = pow(int.from_bytes(public, "big") * pow(self.v, u, self.prime), self.server_exponent, self.prime)
        group_hash = bytes(a ^ b for a, b in zip(_digest(self.p_bytes), _digest((3).to_bytes(256, "big"))))
        expected = _digest(
            group_hash + _digest(self.algo["salt1"]) + _digest(self.algo["salt2"])
            + public + server_public + _digest(server_secret.to_bytes(256, "big"))
        )
        self.assertEqual(proof, expected)

    def test_short_server_public_value_is_canonically_padded(self):
        server_public = (self.k * self.v + pow(3, 2227, self.prime)) % self.prime
        short = server_public.to_bytes(255, "big")
        self.assertNotEqual(short[0], 0)
        with patch("goygram.protocol.srp.secrets.token_bytes", return_value=bytes(range(256))):
            self.assertEqual(
                compute_password_check({**self.state, "srp_B": short}, self.password),
                compute_password_check({**self.state, "srp_B": b"\0" + short}, self.password),
            )

    def test_rejects_invalid_group_and_server_public_value_before_password_hash(self):
        with patch("goygram.protocol.srp._compute_password_hash") as password_hash:
            for field, value in (
                ("p", self.p_bytes[1:]), ("p", (1 << 2047).to_bytes(256, "big")),
                ("p", 256), ("g", True), ("g", 1), ("g", 2), ("g", "3"),
            ):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    compute_password_check({**self.state, "current_algo": {**self.algo, field: value}}, self.password)
            for value in (b"", bytes(256), self.p_bytes, bytes(257), 256):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    compute_password_check({**self.state, "srp_B": value}, self.password)
        password_hash.assert_not_called()
