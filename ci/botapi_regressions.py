import base64
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web
from goygram import GoyGram
from goygram.errors import FloodWaitError
from goygram.transports.botapi import BotNet


class BotAPITests(unittest.IsolatedAsyncioTestCase):
    async def make_fixture(self, handler):
        app = web.Application()
        app.router.add_post("/bot1:test/getMe", handler)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        return f"http://127.0.0.1:{port}"

    def test_direct_probe_still_observes_mixed_case_environment_changes(self):
        import sys

        from goygram.transports import botapi

        if sys.platform != "linux":
            self.skipTest("direct probe is Linux-only")
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {"HOME": home}, clear=True):
            self.assertTrue(botapi._environment_is_direct())
            os.environ["nO_PrOxY"] = "example.org"
            self.assertTrue(botapi._environment_is_direct())
            os.environ["HtTpS_PrOxY"] = "http://127.0.0.1:2"
            self.assertFalse(botapi._environment_is_direct())
            del os.environ["HtTpS_PrOxY"]
            self.assertTrue(botapi._environment_is_direct())
            (Path(home) / ".netrc").touch()
            self.assertFalse(botapi._environment_is_direct())

    async def test_netrc_and_proxy_trust_remain_default_and_can_be_disabled(self):
        async def auth_echo(request):
            return web.json_response({"ok": True, "result": request.headers.get("Authorization", "")})

        base = await self.make_fixture(auth_echo)
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "netrc"
            path.write_text("machine 127.0.0.1 login test-user password test-pass\n")
            path.chmod(0o600)
            with patch.dict(os.environ, {"NETRC": str(path), "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}):
                keep = BotNet("1:test", None, base=base, offset_path=Path(work) / "offset")
                direct = BotNet("1:test", None, base=base, offset_path=Path(work) / "offset", trust_env=False)
                try:
                    expected = "Basic " + base64.b64encode(b"test-user:test-pass").decode()
                    self.assertEqual(await keep.req("getMe"), expected)
                    self.assertEqual(await direct.req("getMe"), "")
                    self.assertTrue(keep.sess.trust_env)
                    self.assertFalse(direct.sess.trust_env)
                finally:
                    await keep.close()
                    await direct.close()

    async def test_proxy_can_be_selected_or_ignored_on_same_loopback(self):
        async def endpoint(request):
            return web.json_response({"ok": True, "result": "direct"})

        async def forward(request):
            self.assertEqual(await request.json(), {})
            return web.json_response({"ok": True, "result": "proxy"})

        base = await self.make_fixture(endpoint)
        proxy = await self.make_fixture(forward)
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "offset"
            netrc = Path(work) / "netrc"
            netrc.touch(mode=0o600)
            env = {"NETRC": str(netrc), "HTTP_PROXY": proxy, "http_proxy": proxy, "NO_PROXY": "", "no_proxy": ""}
            with patch.dict(os.environ, env):
                proxy_app = GoyGram(bot_token="1:test", bot_base=base, bot_offset_path=str(path))
                direct_app = GoyGram(bot_token="1:test", bot_base=base, bot_offset_path=str(path), bot_trust_env=False)
                proxy_bot, direct_bot = proxy_app.core.bot, direct_app.core.bot
                try:
                    self.assertEqual(await proxy_bot.req("getMe"), "proxy")
                    self.assertEqual(await direct_bot.req("getMe"), "direct")
                finally:
                    await proxy_bot.close()
                    await direct_bot.close()

    async def test_direct_mode_preserves_flood_retries(self):
        requests = 0

        async def wait(request):
            nonlocal requests
            self.assertEqual(await request.json(), {})
            requests += 1
            return web.json_response({"ok": False, "parameters": {"retry_after": 7}}, status=429)

        base = await self.make_fixture(wait)
        with tempfile.TemporaryDirectory() as work:
            bot = BotNet("1:test", None, base=base, offset_path=Path(work) / "offset", trust_env=False)
            try:
                with patch("goygram.transports.botapi.asyncio.sleep", new_callable=AsyncMock) as sleep:
                    with self.assertRaises(FloodWaitError) as err:
                        await bot.req("getMe")
                self.assertEqual(err.exception.seconds, 7)
                self.assertEqual(requests, 6)
                self.assertEqual([item.args for item in sleep.await_args_list], [(7,)] * 5)
            finally:
                await bot.close()

    async def test_default_route_follows_environment_changes_between_requests(self):
        async def endpoint(request):
            return web.json_response({"ok": True, "result": request.headers.get("Authorization", "direct")})

        async def proxy_handler(request):
            return web.json_response({"ok": True, "result": "proxy"})

        base = await self.make_fixture(endpoint)
        proxy = await self.make_fixture(proxy_handler)
        from sys import platform
        if platform != "linux":
            self.skipTest("Linux environment detection")
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, {"HOME": work}, clear=True):
            bot = BotNet("1:test", None, base=base, offset_path=Path(work) / "offset")
            try:
                self.assertEqual(await bot.req("getMe"), "direct")
                self.assertTrue(bot.sess.trust_env)
                self.assertIsNotNone(bot._direct_sess)
                os.environ["HtTp_PrOxY"] = proxy
                self.assertEqual(await bot.req("getMe"), "proxy")
                os.environ["NO_PROXY"] = "127.0.0.1"
                self.assertEqual(await bot.req("getMe"), "direct")
                netrc = Path(work) / ".netrc"
                netrc.write_text("machine 127.0.0.1 login test-user password test-pass\n")
                netrc.chmod(0o600)
                expected = "Basic " + base64.b64encode(b"test-user:test-pass").decode()
                self.assertEqual(await bot.req("getMe"), expected)
                netrc.unlink()
                self.assertEqual(await bot.req("getMe"), "direct")
            finally:
                await bot.close()

    async def test_direct_redirect_fails_closed_if_environment_changes(self):
        from aiohttp import ClientConnectionError
        from sys import platform
        if platform != "linux":
            self.skipTest("Linux environment detection")
        redirected = 0

        async def destination(request):
            nonlocal redirected
            redirected += 1
            return web.json_response({"ok": True, "result": "arrived"})

        target = await self.make_fixture(destination)

        async def redirect(request):
            if request.query.get("static") is None:
                os.environ["HTTP_PROXY"] = "http://127.0.0.1:1"
            raise web.HTTPTemporaryRedirect(location=target + "/bot1:test/getMe")

        base = await self.make_fixture(redirect)
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, {"HOME": work}, clear=True):
            bot = BotNet("1:test", None, base=base, offset_path=Path(work) / "offset")
            try:
                self.assertEqual(await bot.req("getMe?static=1"), "arrived")
                self.assertEqual(redirected, 1)
                with self.assertRaisesRegex(ClientConnectionError, "environment changed"):
                    await bot.req("getMe")
                self.assertEqual(redirected, 1)
            finally:
                await bot.close()
