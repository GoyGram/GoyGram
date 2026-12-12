import asyncio
import ipaddress
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from goygram.transports.mtproto import MTNet, ProxyCfg


class MTProtoProxyRegressions(IsolatedAsyncioTestCase):
    def setUp(self):
        self.net = MTNet("example.test", 443, None)
        self.writer = Mock(spec=asyncio.StreamWriter)
        self.reader = asyncio.StreamReader()

    async def test_http_connect_keeps_coalesced_tunnel_data_and_brackets_ipv6(self):
        self.reader.feed_data(b"HTTP/1.1 204 Tunnel Established\r\nVia: test\r\n\r\npayload")
        px = ProxyCfg("http", "proxy.test", 8080, None, None)
        await self.net.http_connect_handshake(self.reader, self.writer, px, "2001:db8::1", 443)
        sent = self.writer.write.call_args.args[0]
        self.assertTrue(sent.startswith(b"CONNECT [2001:db8::1]:443 HTTP/1.1\r\nHost: [2001:db8::1]:443\r\n"))
        self.assertEqual(await self.reader.readexactly(7), b"payload")

    async def test_http_invalid_authority_does_not_send_any_bytes(self):
        self.reader.feed_eof()
        px = ProxyCfg("http", "proxy.test", 8080, None, None)
        for host, port in (("https://example.test", 443), ("example.test/path", 443), ("example.test", 0)):
            with self.subTest(host=host, port=port), self.assertRaisesRegex(ValueError, "proxy destination"):
                await self.net.http_connect_handshake(self.reader, self.writer, px, host, port)
        self.writer.write.assert_not_called()

    async def test_http_headers_have_end_marker_and_own_size_limit(self):
        self.reader.feed_data(b"HTTP/1.1 200 OK\r\n")
        self.reader.feed_eof()
        with self.assertRaisesRegex(ConnectionError, "closed connection"):
            await self.net._read_http_headers(self.reader)
        self.reader = asyncio.StreamReader()
        self.reader.feed_data(b"HTTP/1.1 200 OK\r\nVia: test\r\n\r\n")
        with self.assertRaisesRegex(ConnectionError, "headers are too large"):
            await self.net._read_http_headers(self.reader, limit=20)

    async def test_socks_target_uses_standard_address_types(self):
        px = ProxyCfg("socks5", "proxy.test", 1080, None, None)
        targets = (
            ("192.0.2.1", b"\x01" + ipaddress.ip_address("192.0.2.1").packed),
            ("[2001:db8::1]", b"\x04" + ipaddress.ip_address("2001:db8::1").packed),
            ("bücher.example", b"\x03\x15xn--bcher-kva.example"),
        )
        for host, encoded_address in targets:
            with self.subTest(host=host):
                self.writer.reset_mock()
                reader = asyncio.StreamReader()
                reader.feed_data(b"\x05\x00\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x50ready")
                await self.net.socks5_handshake(reader, self.writer, px, host, 443)
                self.assertEqual(self.writer.write.call_args.args[0], b"\x05\x01\x00" + encoded_address + b"\x01\xbb")
                self.assertEqual(await reader.readexactly(5), b"ready")

    async def test_proxy_negotiation_timeout_closes_writer(self):
        for scheme in ("http", "socks5"):
            with (
                self.subTest(scheme=scheme),
                patch("goygram.transports.mtproto.asyncio.open_connection", AsyncMock(return_value=(self.reader, self.writer))),
                patch("goygram.transports.mtproto._PROXY_NEGOTIATION_TIMEOUT", 0.01, create=True),
            ):
                self.writer.reset_mock()
                px = ProxyCfg(scheme, "proxy.test", 8080, None, None)
                with self.assertRaises(TimeoutError):
                    await asyncio.wait_for(self.net.open_via_proxy(px), 0.1)
                self.writer.close.assert_called_once()
                self.writer.wait_closed.assert_awaited_once()

    async def test_failed_transport_start_aborts_a_stuck_writer(self):
        async def stall():
            await asyncio.Future()

        self.writer.drain.side_effect = stall
        self.writer.wait_closed.side_effect = stall
        with (
            patch.object(self.net, "proxy_cfg", return_value=None),
            patch("goygram.transports.mtproto.asyncio.open_connection", AsyncMock(return_value=(self.reader, self.writer))),
            patch("goygram.transports.mtproto._TCP_CONNECT_TIMEOUT", 0.01, create=True),
            patch("goygram.transports.mtproto._SOCKET_CLOSE_TIMEOUT", 0.01, create=True),
        ):
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(self.net.boot(), 0.1)
        self.writer.close.assert_called_once()
        self.writer.transport.abort.assert_called_once()
        self.assertIsNone(self.net.rd)
        self.assertIsNone(self.net.wr)

    async def test_direct_connect_timeout_cancels_open(self):
        open_cancelled = asyncio.Event()

        async def stuck_open(*_args, **_kwargs):
            try:
                await asyncio.Future()
            finally:
                open_cancelled.set()

        with (
            patch.object(self.net, "proxy_cfg", return_value=None),
            patch("goygram.transports.mtproto.asyncio.open_connection", side_effect=stuck_open),
            patch("goygram.transports.mtproto._TCP_CONNECT_TIMEOUT", 0.01, create=True),
            patch("goygram.transports.mtproto.asyncio.timeout", wraps=asyncio.timeout) as timeouts,
        ):
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(self.net.boot(), 0.1)
        self.assertTrue(open_cancelled.is_set())
        timeouts.assert_called_once_with(0.01)
        self.assertIsNone(self.net.wr)
