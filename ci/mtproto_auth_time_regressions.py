import hashlib
import unittest
from unittest.mock import AsyncMock, Mock, patch

from goygram import ext
from goygram.core.bus import Bus
from goygram.protocol.tl_core import MTMessage, Reader, i32, i64, kdf, tl_bytes, u32
from goygram.transports import _mtproto_auth as auth
from goygram.transports.mtproto import MTNet


class FreshAuthTimeTests(unittest.IsolatedAsyncioTestCase):
    async def perform_exchange(self, confirmation_ok, authenticated_time):
        nonce = b"N" * 16
        server_nonce = b"S" * 16
        new_nonce = b"T" * 32
        public = b"p" * 256
        auth_key = b"k" * 256
        prime = auth._TELEGRAM_DH_PRIME
        user_time = Mock()
        random_padding = []
        stage = 0
        temp_key, temp_iv = kdf(new_nonce, server_nonce)

        class Crypto:
            mtproto_factor_pq = staticmethod(lambda pq: (3, 5))
            mtproto_dh_exchange = staticmethod(lambda *args: (public, auth_key))
            aes_ige_enc = staticmethod(ext.aes_ige_enc)
            aes_ige_dec = staticmethod(ext.aes_ige_dec)

        def sampled_random(size):
            if not random_padding:
                random_padding.append(size)
                return nonce
            if len(random_padding) == 1:
                random_padding.append(size)
                return new_nonce
            random_padding.append(size)
            return b"r" * size

        async def invoke(data):
            nonlocal stage
            req = Reader(data)
            constructor = req.u32()
            self.assertEqual(req.take(16), nonce)
            user_time.assert_not_called()
            stage += 1
            if stage == 1:
                self.assertEqual(constructor, 0xBE7E8EF1)
                body = u32(0x05162463) + nonce + server_nonce + tl_bytes(b"\x0f") + u32(0x1CB5C415) + i32(1) + i64(19)
            elif stage == 2:
                self.assertEqual(constructor, 0xD712E4BE)
                answer = (
                    u32(0xB5890DBA) + nonce + server_nonce + i32(3)
                    + tl_bytes(prime.to_bytes(256, "big")) + tl_bytes((prime // 2).to_bytes(256, "big")) + i32(authenticated_time)
                )
                clear = hashlib.sha1(answer).digest() + answer
                clear += b"a" * (-len(clear) % 16)
                body = u32(0xD0E8075C) + nonce + server_nonce + tl_bytes(ext.aes_ige_enc(clear, temp_key, temp_iv))
            else:
                self.assertEqual(constructor, 0xF5045F1F)
                self.assertEqual(req.take(16), server_nonce)
                clear = ext.aes_ige_dec(req.tl_bytes(), temp_key, temp_iv)
                reader = Reader(clear[20:])
                self.assertEqual(reader.u32(), 0x6643B654)
                self.assertEqual(reader.take(16), nonce)
                self.assertEqual(reader.take(16), server_nonce)
                self.assertEqual(reader.i64(), 0)
                self.assertEqual(reader.tl_bytes(), public)
                self.assertEqual(clear[:20], hashlib.sha1(clear[20:20 + reader.p]).digest())
                padding = (-20 - reader.p) % 16
                self.assertGreater(padding, 0)
                self.assertEqual(clear[20 + reader.p:], b"r" * padding)
                confirmation = auth._new_nonce_hash(new_nonce, auth_key, 1) if confirmation_ok else b"x" * 16
                body = u32(0x3BCBF734) + nonce + server_nonce + confirmation
            return MTMessage.unencrypted(17 + stage * 4, body)

        with (
            patch.object(auth.secrets, "token_bytes", side_effect=sampled_random),
            patch.object(auth, "rsa_pad_encrypt", return_value=b"R" * 256),
            patch.object(auth, "monotonic_ns", side_effect=[1_000_000_000, 1_250_000_000]),
        ):
            if confirmation_ok:
                result = await auth.exchange_auth_key(invoke, Crypto(), {19: 1}, on_server_time=user_time)
                self.assertEqual(result, (auth_key, bytes(a ^ b for a, b in zip(new_nonce[:8], server_nonce[:8]))))
                if authenticated_time > 0:
                    user_time.assert_called_once_with((authenticated_time << 32) + (1 << 30))
                else:
                    user_time.assert_not_called()
            else:
                with self.assertRaisesRegex(RuntimeError, "new_nonce_hash"):
                    await auth.exchange_auth_key(invoke, Crypto(), {19: 1}, on_server_time=user_time)
                user_time.assert_not_called()
        self.assertEqual(stage, 3)
        self.assertEqual(random_padding[:2], [16, 32])
        self.assertEqual(len(random_padding), 3)

    async def test_authenticated_time_is_returned_only_after_confirmation_and_padding_is_random(self):
        await self.perform_exchange(True, 1_700_000_000)
        await self.perform_exchange(False, 1_700_000_000)
        await self.perform_exchange(True, 0)

    async def test_seed_can_move_behind_unencrypted_ids_without_affecting_stored_key(self):
        mt = MTNet("127.0.0.1", 1, Bus())

        async def exchange(*args, on_server_time):
            self.assertEqual(mt.msg_ids.next() >> 32, 1_700_000_900)
            on_server_time((1_700_000_000 << 32) + (1 << 30))
            return b"k" * 256, b"s" * 8

        with (
            patch.object(mt, "boot", AsyncMock()),
            patch("goygram.transports.mtproto.exchange_auth_key", AsyncMock(side_effect=exchange)) as negotiate,
            patch("goygram.protocol.tl_core.time.time", return_value=1_700_000_900),
        ):
            await mt.ensure_auth_key()
            first = mt.msg_ids.next()
            self.assertEqual(first >> 32, 1_700_000_000)
            self.assertEqual(first % 4, 0)
            self.assertEqual(mt.server_salt, b"s" * 8)
            await mt.ensure_auth_key()
            self.assertGreater(mt.msg_ids.next(), first)
            negotiate.assert_awaited_once()
