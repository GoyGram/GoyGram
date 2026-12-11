import unittest

from goygram import ext
from goygram.transports._mtproto_auth import _TELEGRAM_DH_PRIME


class NativeHandshakeTest(unittest.TestCase):
    def test_native_factorization_handles_general_pq_values(self):
        for first, second in ((17, 43), (65521, 104729), (4294967279, 4294967291)):
            self.assertEqual(ext.mtproto_factor_pq(first * second), (first, second))
        for invalid in (0, 1, 27, 4294967291):
            with self.assertRaises(ValueError):
                ext.mtproto_factor_pq(invalid)

    def test_native_dh_matches_independent_peer_arithmetic(self):
        prime = _TELEGRAM_DH_PRIME
        peer_secret = int.from_bytes(bytes(range(256)), "big")
        peer = pow(3, peer_secret, prime).to_bytes(256, "big")
        modulus = prime.to_bytes(256, "big")
        public, shared = ext.mtproto_dh_exchange(modulus, peer, 3)
        self.assertEqual((len(public), len(shared)), (256, 256))
        self.assertEqual(shared, pow(int.from_bytes(public, "big"), peer_secret, prime).to_bytes(256, "big"))

    def test_native_dh_rejects_invalid_public_values(self):
        prime = _TELEGRAM_DH_PRIME
        modulus = prime.to_bytes(256, "big")
        for value in (0, 1, 2, prime - 1, prime):
            with self.assertRaises(RuntimeError):
                ext.mtproto_dh_exchange(modulus, value.to_bytes(256, "big"), 3)
        with self.assertRaises(ValueError):
            ext.mtproto_dh_exchange(modulus, b"\x01", 3)
        residue = pow(3, int.from_bytes(bytes(range(256)), "big"), prime)
        nonresidue = (prime - residue).to_bytes(256, "big")
        with self.assertRaisesRegex(RuntimeError, "subgroup"):
            ext.mtproto_dh_exchange(modulus, nonresidue, 3)
