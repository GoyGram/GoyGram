import asyncio
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from goygram.transports.mtproto import MTNet


class MTProtoFrameSizeRegressions(IsolatedAsyncioTestCase):
    def setUp(self):
        self.net = MTNet("loopback", 443, None)
        self.net.auth_key = b"k" * 256

    async def test_sequential_limit_checked_when_split_header_completes(self):
        allowed = self.net.pack(b"abcd")
        next_frame = self.net.pack(b"abcdefgh")
        reader = Mock(spec=asyncio.StreamReader, read=AsyncMock(side_effect=[allowed + next_frame[:2], next_frame[2:4], b""]))
        self.net.rd = reader
        with patch("goygram.transports.mtproto._MAX_FRAME_PAYLOAD", 8, create=True):
            self.assertEqual(await self.net.read_packet(), b"abcd")
            with self.assertRaisesRegex(ConnectionError, "frame length limit"):
                await self.net.read_packet()
        self.assertEqual(reader.read.await_count, 2)

    async def test_native_limit_checked_before_reading_frame_body(self):
        first = self.net.pack(bytes(32))
        next_frame = self.net.pack(bytes(64))
        reader = Mock(spec=asyncio.StreamReader, read=AsyncMock(side_effect=[first + next_frame[:4], b""]))
        decoder = Mock(return_value=(len(first), [], 0))
        self.net.rd = reader
        with (
            patch("goygram.transports.mtproto._MAX_FRAME_PAYLOAD", 64, create=True),
            patch("goygram.transports.mtproto.rx", Mock(mtproto_open_frames=decoder)),
        ):
            await self.net._read_native_batch()
            with self.assertRaisesRegex(ConnectionError, "frame length limit"):
                await self.net._read_native_batch()
        reader.read.assert_awaited_once()
        decoder.assert_called_once()

    async def test_native_waits_for_full_valid_frame_before_decoding(self):
        frame = self.net.pack(bytes(64))
        reader = Mock(spec=asyncio.StreamReader, read=AsyncMock(side_effect=[frame[:3], frame[3:17], frame[17:40], frame[40:]]))
        self.net.rd = reader

        def decode(data, *_args):
            return (len(frame), [], 0) if data == frame else (0, [], 0)

        decoder = Mock(side_effect=decode)
        with (
            patch("goygram.transports.mtproto._MAX_FRAME_PAYLOAD", 68, create=True),
            patch("goygram.transports.mtproto.rx", Mock(mtproto_open_frames=decoder)),
        ):
            await self.net._read_native_batch()
        decoder.assert_called_once()
        self.assertFalse(self.net.buf)
