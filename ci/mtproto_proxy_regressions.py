import asyncio
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch

from goygram.transports.mtproto import MTNet, ProxyCfg


class MTProtoProxyRegressions(IsolatedAsyncioTestCase):
    def setUp(self):
        self.net = MTNet("example.test", 443, None)

    async def test_proxy_negotiation_timeout_closes_writer(self):
        for scheme in ("http", "socks5"):
            with self.subTest(scheme=scheme):
                peers = asyncio.Queue()
                server = await asyncio.start_server(lambda r, w: peers.put_nowait((r, w)), "127.0.0.1", 0)
                async with server:
                    proxy = ProxyCfg(scheme, *server.sockets[0].getsockname())
                    with patch.object(self.net, "proxy_cfg", return_value=proxy):
                        task = asyncio.create_task(self.net.boot())
                        try:
                            reader, writer = await asyncio.wait_for(peers.get(), 3)
                            self.addCleanup(writer.close)
                            greeting = reader.readuntil(b"\r\n\r\n") if scheme == "http" else reader.readexactly(3)
                            await asyncio.wait_for(greeting, 3)
                            with self.assertRaises(TimeoutError):
                                await asyncio.wait_for(task, 0.02)
                            self.assertEqual(await asyncio.wait_for(reader.read(), 3), b"")
                        finally:
                            server.close_clients()
                            task.cancel()
                            await asyncio.gather(task, return_exceptions=True)

    async def test_failed_transport_start_closes_link(self):
        link = Mock()
        link.receive.side_effect = ConnectionError("failed to negotiate")
        with patch("goygram.transports.mtproto.rx") as native:
            native._MTConnection.return_value = link
            with self.assertRaisesRegex(ConnectionError, "failed to negotiate"):
                await self.net.boot()
        link.close.assert_called_once()
        self.assertIsNone(self.net.wr)

    async def test_direct_connect_timeout_cancels_open(self):
        link = Mock()
        link.receive.return_value = None
        link.arm.return_value = True
        with (
            patch.object(self.net, "proxy_cfg", return_value=None),
            patch("goygram.transports.mtproto.rx") as native,
        ):
            native._MTConnection.return_value = link
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(self.net.boot(), 0.05)
        link.close.assert_called_once()
        self.assertIsNone(self.net.wr)
