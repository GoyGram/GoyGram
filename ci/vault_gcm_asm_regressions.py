from concurrent.futures import ThreadPoolExecutor
import unittest

from goygram import ext


class BulkAESGCM(unittest.TestCase):
    def test_bulk_matches_existing_api_at_dispatch_boundary(self):
        key = bytes(range(32))
        aad = b"local GCM fixture"
        with (
            ext.AesGcmContext(key, bulk=False) as portable,
            ext.AesGcmContext(key) as automatic,
            ext.AesGcmContext(key, bulk=True) as bulk,
        ):
            for size in (0, 65535, 65536, 65537):
                with self.subTest(size=size):
                    nonce = size.to_bytes(12, "big")
                    data = (bytes(range(256)) * ((size + 255) // 256))[:size]
                    sealed = portable.encrypt(nonce, data, aad)
                    self.assertEqual(automatic.encrypt(nonce, data, aad), sealed)
                    self.assertEqual(automatic.decrypt(nonce, sealed, aad), data)
                    self.assertEqual(bulk.encrypt(nonce, data, aad), sealed)
                    self.assertEqual(ext.aes_gcm_encrypt(key, nonce, data, aad), sealed)
                    self.assertEqual(bulk.decrypt(nonce, sealed, aad), data)
                    self.assertEqual(ext.aes_gcm_decrypt(key, nonce, sealed, aad), data)
                    invalid = sealed[:-1] + bytes([sealed[-1] ^ 1])
                    with self.assertRaises(RuntimeError):
                        bulk.decrypt(nonce, invalid, aad)
                    with self.assertRaises(RuntimeError):
                        ext.aes_gcm_decrypt(key, nonce, sealed, aad + b" changed")

        with self.assertRaises(RuntimeError):
            bulk.encrypt(bytes(12), b"closed", b"")

    def test_shared_bulk_context_keeps_concurrent_operations_independent(self):
        key = bytes(range(32))
        with ext.AesGcmContext(key, bulk=True) as bulk, ThreadPoolExecutor(4) as pool:
            def roundtrip(i):
                nonce = i.to_bytes(12, "big")
                plain = bytes([i]) * 65536
                aad = f"worker {i}".encode()
                sealed = bulk.encrypt(nonce, plain, aad)
                return bulk.decrypt(nonce, sealed, aad) == plain

            self.assertTrue(all(pool.map(roundtrip, range(1, 17))))
