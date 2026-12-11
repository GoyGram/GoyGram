from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import unittest

from goygram import ext


class BulkCryptoTests(unittest.TestCase):
    def test_large_native_calls_in_two_threads_preserve_results(self):
        payload = bytes(range(256)) * 257
        barrier = Barrier(2, timeout=10)

        def round_trip(n):
            key = bytes([n]) * 32
            nonce = bytes([n]) * 12
            iv = bytes([n + 2]) * 32
            with ext.AesGcmContext(key) as context:
                barrier.wait()
                ciphertext = context.encrypt(nonce, payload, b"loopback test")
                self.assertEqual(context.decrypt(nonce, ciphertext, b"loopback test"), payload)
                with self.assertRaises(RuntimeError):
                    context.decrypt(nonce, ciphertext, b"different AAD")
            ige = ext.aes_ige_enc(payload, key, iv)
            self.assertEqual(ext.aes_ige_dec(ige, key, iv), payload)

        with ThreadPoolExecutor(2) as pool:
            list(pool.map(round_trip, (1, 2)))
