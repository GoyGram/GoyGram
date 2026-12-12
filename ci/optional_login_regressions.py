import asyncio
import builtins
from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web

from goygram import GoyGram
from goygram._security import login_qr


def without_optional_import(name, *args, **kwargs):
    if name.partition(".")[0] in {"rich", "qrcode"}:
        raise ModuleNotFoundError(name)
    return real_import(name, *args, **kwargs)


real_import = builtins.__import__


class OptionalLoginRegressions(unittest.IsolatedAsyncioTestCase):
    async def test_qr_without_extras_prints_a_telegram_login_link(self):
        output = StringIO()
        mt = SimpleNamespace(qr_update_ev=asyncio.Event())
        replies = [{"ok": True, "type": "loginToken", "token": b"fixture", "expires": 0}, {"ok": False}]
        with patch("builtins.__import__", side_effect=without_optional_import), patch.object(
            login_qr, "mt_req_with_migrate", new=AsyncMock(side_effect=replies)
        ), redirect_stdout(output):
            self.assertIsNone(await login_qr.mt_qr_auth_flow(SimpleNamespace(mt=mt), None, "sample", 1, "hash"))
        self.assertIn("tg://login?token=Zml4dHVyZQ", output.getvalue())
        self.assertIn("goygram[login]", output.getvalue())

    async def test_bot_api_does_not_import_terminal_extras(self):
        request_paths = []

        async def get_me(request):
            request_paths.append(request.path)
            return web.json_response({"ok": True, "result": {"id": 42, "is_bot": True, "first_name": "Fixture"}})

        endpoint = web.Application()
        endpoint.router.add_post("/bot42:TEST/getMe", get_me)
        runner = web.AppRunner(endpoint)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        with patch("builtins.__import__", side_effect=without_optional_import):
            app = GoyGram(bot_token="42:TEST", bot_base=f"http://127.0.0.1:{port}", bot_trust_env=False)
            self.addAsyncCleanup(app.core.bot.close)
            self.assertEqual((await app.get_me())["id"], 42)
        self.assertEqual(request_paths, ["/bot42:TEST/getMe"])
