import unittest

from goygram import ext


class VaultAeadTest(unittest.TestCase):
    def test_public_aes256_gcm_vector(self):
        key, nonce, plain = bytes(32), bytes(12), bytes(16)
        expected = bytes.fromhex("cea7403d4d606b6e074ec5d3baf39d18d0d1c8a799996bf0265b98b5d48ab919")
        self.assertEqual(ext.aes_gcm_encrypt(key, nonce, plain, b""), expected)
        self.assertEqual(ext.aes_gcm_decrypt(key, nonce, expected, b""), plain)

    def test_roundtrips_and_rejects_tampering(self):
        key, nonce, aad = bytes(range(32)), bytes(range(12)), b"vault-header"
        for plain in (b"", b"x", bytes(range(256)) * 256):
            with self.subTest(size=len(plain)):
                blob = ext.aes_gcm_encrypt(key, nonce, plain, aad)
                self.assertEqual(len(blob), len(plain) + 16)
                self.assertEqual(ext.aes_gcm_decrypt(key, nonce, blob, aad), plain)
                wrong_tag = blob[:-1] + bytes([blob[-1] ^ 1])
                with self.assertRaisesRegex(RuntimeError, "AES-GCM decrypt error"):
                    ext.aes_gcm_decrypt(key, nonce, wrong_tag, aad)
                with self.assertRaisesRegex(RuntimeError, "AES-GCM decrypt error"):
                    ext.aes_gcm_decrypt(key, nonce, blob, aad + b"x")
        with self.assertRaisesRegex(RuntimeError, "AES-GCM decrypt error"):
            ext.aes_gcm_decrypt(key, nonce, bytes(15), aad)
        with self.assertRaisesRegex(ValueError, "nonce must be 12 bytes"):
            ext.aes_gcm_encrypt(key, bytes(11), b"", aad)
