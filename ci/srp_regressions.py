import hashlib
import unittest
from unittest.mock import patch

from goygram.protocol.srp import compute_password_check
from goygram.transports import _mtproto_auth as mtproto


class PasswordProofTest(unittest.TestCase):
    def test_password_proof_remains_wire_compatible(self):
        prime = mtproto._TELEGRAM_DH_PRIME
        algo = {"p": prime.to_bytes(256, "big"), "g": 3, "salt1": b"first salt", "salt2": b"second salt"}
        state = {"current_algo": algo, "srp_B": pow(3, 12345, prime).to_bytes(256, "big"), "srp_id": 47}
        with patch("goygram.protocol.srp.secrets.token_bytes", return_value=bytes(range(256))):
            srp_id, public, proof = compute_password_check(state, "test password")
        self.assertEqual(srp_id, 47)
        self.assertEqual(len(public), 256)
        self.assertEqual(hashlib.sha256(public).hexdigest(), "5a6121b88303c209ca550110abaf7a46068b0347e4b7904c3c3b9ea55e8de9cb")
        self.assertEqual(proof.hex(), "5f849856baa6b5c6e9f301c0eadd1636547d4f2e58bee0ff2335e2992921af2d")
