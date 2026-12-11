import hashlib
import unittest
from unittest.mock import patch

from goygram.transports import mtproto


class DhGroupTest(unittest.TestCase):
    def test_public_telegram_group_has_the_exact_published_modulus(self):
        prime = mtproto._TELEGRAM_DH_PRIME
        self.assertEqual(prime.bit_length(), 2048)
        self.assertEqual(hashlib.sha256(prime.to_bytes(256, "big")).hexdigest(),
                         "02f85e7687fc6f33ba678226a963b3c8a191b47c890cf30debe17c1d623b5af1")
        with patch.object(mtproto, "_is_prime", side_effect=AssertionError("rechecking known prime")):
            mtproto._check_dh_prime(prime)
        mtproto._check_dh_g(prime, 3)
        with self.assertRaisesRegex(RuntimeError, "quadratic residue"):
            mtproto._check_dh_g(prime, 2)
        with self.assertRaisesRegex(RuntimeError, "not within"):
            mtproto._check_dh_g_a(prime, 1)

    def test_unknown_group_runs_both_prime_checks(self):
        prime = mtproto._TELEGRAM_DH_PRIME - 2
        with patch.object(mtproto, "_is_prime", side_effect=[True, False]) as is_prime:
            with self.assertRaisesRegex(RuntimeError, "not a safe prime"):
                mtproto._check_dh_prime(prime)
        self.assertEqual([entry.args for entry in is_prime.call_args_list], [(prime,), ((prime - 1) // 2,)])

    def test_composite_group_and_wrong_width_still_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "not a 2048-bit number"):
            mtproto._check_dh_prime(23)
        composite = 3 * ((1 << 2046) | 1)
        with self.assertRaisesRegex(RuntimeError, "not prime"):
            mtproto._check_dh_prime(composite)
