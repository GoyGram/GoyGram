import unittest
from unittest.mock import Mock, patch

from goygram.protocol import tl_core as tl
from goygram.transports import _mtproto_tl_fallback as fallback
from goygram.transports.mtproto import MTNet


class TLFallbackTests(unittest.TestCase):
    def test_tl_offsets_and_truncated_padding(self):
        encoded = tl.tl_bytes(b"ok")
        self.assertEqual(fallback.tl_bytes_at(b"tag!" + encoded, 4), (b"ok", 8))
        for payload, offset in ((encoded[:-1], 0), (encoded, -1), (encoded, len(encoded))):
            with self.subTest(payload=payload, offset=offset):
                with self.assertRaises(ValueError):
                    fallback.tl_bytes_at(payload, offset)

    def test_user_layout_and_truncated_known_field(self):
        uid = (1 << 62) + 7
        prefix = tl.u32(0xB1B8CC83) + tl.i32(0b1011) + tl.i32(0) + tl.i64(uid)
        self.assertEqual(fallback.parse_user_obj(prefix + tl.i64(-9) + tl.tl_str("Sam") + tl.tl_str("sample")),
                         {"id": uid, "access_hash": -9, "first_name": "Sam", "username": "sample"})
        self.assertIsNone(fallback.parse_user_obj(prefix + tl.i64(-9) + tl.tl_str("Sam") + tl.tl_str("sample")[:-1]))
        self.assertEqual(fallback.parse_user_obj(tl.u32(0xD3BC4B7A) + tl.i64(uid)), {"id": uid})
        self.assertIsNone(fallback.parse_user_obj(tl.u32(0xD3BC4B7A) + tl.i64(-1)))
        status_only = tl.u32(0xB1B8CC83) + tl.i32(1 << 6) + tl.i32(0) + tl.i64(uid) + tl.u32(0x09D05049)
        self.assertEqual(fallback.parse_user_obj(status_only), {"id": uid})

    def test_vector_skip_consumes_only_a_bounded_known_value(self):
        value = tl.u32(tl.VECTOR_ID) + tl.i32(1) + tl.u32(0x997275B5)
        wrapped = tl.u32(tl.VECTOR_ID) + tl.i32(1) + value
        self.assertEqual(fallback.skip_tl_object(wrapped + value, 0), len(wrapped))
        with patch.object(fallback, "_MAX_TL_SKIP_DEPTH", 2):
            self.assertEqual(fallback.skip_tl_object(wrapped + value, 0), len(wrapped + value))
        short = wrapped[:-2]
        self.assertEqual(fallback.skip_tl_object(short, 0), len(short))

    def test_auth_and_password_prefix_truncation_does_not_leak(self):
        app = Mock(spec=MTNet, auth_key=b"test")
        user = tl.u32(0xD3BC4B7A) + tl.i64(7)
        auth = tl.u32(0x2EA2C0D4) + tl.i32(4) + tl.tl_bytes(b"x") + user
        self.assertEqual(MTNet._parse_auth_result(app, auth), {"ok": True, "auth_key": b"test", "user": {"id": 7}})
        self.assertIsNone(MTNet._parse_auth_result(app, auth[:-1]))
        self.assertIsNone(MTNet._parse_auth_result(app, auth[:9]))
        prefix = tl.u32(0x957B50FB) + tl.i32(12) + tl.u32(0x3A912D4A)
        password = prefix + tl.tl_bytes(b"a") + tl.tl_bytes(b"b") + tl.i32(2) + tl.tl_bytes(b"prime") + tl.tl_bytes(b"pub") + tl.i64(9) + tl.tl_str("hint")
        expected = MTNet._parse_account_password(app, password)
        self.assertIsNotNone(expected)
        self.assertEqual(expected["srp_id"], 9)
        self.assertEqual(expected["hint"], "hint")
        for clipped in (prefix, password[:-1]):
            self.assertIsNone(MTNet._parse_account_password(app, clipped))


    def test_login_token_keeps_checked_prefix_reads(self):
        app = Mock(spec=MTNet)
        packet = tl.u32(0x629F1980) + tl.i32(42) + tl.tl_bytes(b"token")
        self.assertEqual(MTNet._parse_login_token(app, packet), {
            "ok": True, "type": "loginToken", "expires": 42, "token": b"token",
        })
        self.assertIsNone(MTNet._parse_login_token(app, packet[:-1]))
        self.assertIsNone(MTNet._parse_login_token(app, tl.u32(0x390D5C5E)))


class LegacyTLHelperTests(unittest.TestCase):
    def test_factorize_has_explicit_small_input_boundary(self):
        for val in (-2, 0, 1, 2):
            with self.subTest(val=val), self.assertRaisesRegex(ValueError, "pq"):
                tl.factorize(val)
        self.assertEqual(tl.factorize(6), (2, 3))

    def test_legacy_rsa_padding_keeps_format_at_supported_boundary(self):
        import hashlib

        modulus = (1 << 2048) - 159
        payload = b"x" * 235
        self.assertEqual(tl.rsa_pad_encrypt(payload, modulus, 1), b"\x00" + hashlib.sha1(payload).digest() + payload)
        with patch.object(tl, "sha1", side_effect=AssertionError("invalid length hashed")):
            with self.assertRaisesRegex(ValueError, "235"):
                tl.rsa_pad_encrypt(payload + b"x", modulus, 1)
