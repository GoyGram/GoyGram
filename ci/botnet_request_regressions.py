from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import aiohttp
from aiohttp import web

from goygram.errors import BotAPIError, BotAPITransportError
from goygram.transports.botapi import BotNet
from goygram.types.kbd import KbdBuilder


class BotNetRequestTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.offset = Path(temp.name, "offset")

        async def echo(request):
            if request.match_info["method"] == "badJson":
                return web.Response(text="unparseable", content_type="application/json")
            data = await request.json()
            return web.json_response({"ok": True, "result": data})

        app = web.Application()
        app.router.add_post("/gateway/bot42:TEST/{method}", echo)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.base = f"http://127.0.0.1:{runner.addresses[0][1]}/gateway"

    def bot(self, *, trust_env=False, suffix=""):
        net = BotNet("42:TEST", None, base=self.base + suffix, offset_path=self.offset, trust_env=trust_env)
        self.addAsyncCleanup(net.close)
        return net

    async def test_trailing_base_slashes_and_nested_json_wrappers_on_both_sessions(self):
        keyboard = KbdBuilder().cb("Button", "press")
        payload = {"items": [{"reply_markup": keyboard}]}
        expected = {"items": [{"reply_markup": keyboard.build()}]}
        for trust_env in (False, True):
            with self.subTest(trust_env=trust_env), patch("goygram.transports.botapi._environment_is_direct", return_value=True):
                net = self.bot(trust_env=trust_env, suffix="///")
                self.assertEqual(await net.req("echo", payload), expected)
                if trust_env:
                    self.assertIsNotNone(net._direct_sess)
        plain = {"text": "hi", "flags": [True, None]}
        self.assertIs(self.bot().body(plain)["json"], plain)

    async def test_programming_errors_propagate_while_malformed_response_is_typed(self):
        class Broken:
            def to_dict(self):
                raise ValueError("invalid wrapper here")

        net = self.bot()
        with self.assertRaisesRegex(ValueError, "invalid wrapper here"):
            await net.req("echo", {"wrap": Broken()})
        with self.assertRaises(BotAPIError):
            await net.req("badJson", {})
        with patch("goygram.transports.botapi._botapi_decode_json", side_effect=TypeError("decoder bug")):
            with self.assertRaisesRegex(TypeError, "decoder bug"):
                await net.req("echo", {"text": "ok"})
        with patch.object(aiohttp.ClientSession, "post", side_effect=aiohttp.ClientConnectionError(net.token)):
            with self.assertRaises(BotAPITransportError) as error:
                await net.req("echo", {"text": "ok"})
        self.assertNotIn(net.token, str(error.exception))

    async def test_close_releases_both_sessions_even_if_webhook_cleanup_fails(self):
        with patch("goygram.transports.botapi._environment_is_direct", return_value=True):
            net = self.bot(trust_env=True)
            await net.req("echo", {"text": "ok"})
            direct, owner = net._direct_sess, net.sess
            self.assertFalse(owner.closed or direct.closed)
            with patch.object(net, "stop_webhook", side_effect=RuntimeError("cleanup bug")):
                with self.assertRaisesRegex(RuntimeError, "cleanup bug"):
                    await net.close()
            self.assertTrue(owner.closed and direct.closed)
            self.assertIsNone(net._direct_sess)
            self.assertEqual(await net.req("echo", {"text": "reopened"}), {"text": "reopened"})
            self.assertIsNot(owner, net.sess)
