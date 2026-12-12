import asyncio
import os
from pathlib import Path
import socket
import stat
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web

from goygram.transports.botapi import BotNet


class BotAPILifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.folder = Path(home.name)
        self.calls = []
        self.response = None
        app = web.Application()

        async def handle(request):
            self.calls.append(request.match_info["method"])
            payload = await request.json()
            if self.response is not None:
                return self.response(payload)
            return web.json_response({"ok": True, "result": True})

        app.router.add_post("/bot1:test/{method}", handle)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.base = f"http://127.0.0.1:{runner.addresses[0][1]}"

    def bot(self, **options):
        options.setdefault("offset_path", self.folder / "polling.offset")
        bot = BotNet("1:test", AsyncMock(), base=self.base, trust_env=False, **options)
        self.addAsyncCleanup(bot.close)
        return bot

    def webhook(self, **options):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        return self.bot(webhook_url="https://example.org/update", webhook_port=port, **options)

    async def test_graceful_close_keeps_webhook_unless_opted_in(self):
        bot = self.webhook()
        await bot.start_webhook()
        await bot.close()
        self.assertEqual(self.calls, ["setWebhook"])
        self.assertIsNone(bot.web_runner)
        explicit = self.webhook()
        await explicit.start_webhook()
        await explicit.stop_webhook()
        self.assertEqual(self.calls[-2:], ["setWebhook", "deleteWebhook"])
        legacy = self.webhook(webhook_delete_on_close=True)
        await legacy.start_webhook()
        await legacy.close()
        self.assertEqual(self.calls[-2:], ["setWebhook", "deleteWebhook"])

    async def test_typed_errors_do_not_echo_token(self):
        bot = self.bot()
        for status, cls in (
            (400, "BotAPIBadRequestError"),
            (401, "BotAPIUnauthorizedError"),
            (403, "BotAPIForbiddenError"),
            (404, "BotAPINotFoundError"),
            (502, "BotAPIError"),
            (200, "BotAPIForbiddenError"),
        ):
            with self.subTest(status=status):
                code = 403 if status == 200 else status
                self.response = lambda _: web.json_response(
                    {"ok": False, "error_code": code, "description": "oops 1:test and 1%3Atest"},
                    status=status,
                )
                with self.assertRaises(RuntimeError) as raised:
                    await bot.req("getMe")
                failure = raised.exception
                self.assertEqual(type(failure).__name__, cls)
                self.assertEqual(failure.code, code)
                self.assertNotIn("1:test", repr(failure))
                self.assertNotIn("1%3Atest", repr(failure))

    async def test_outgoing_request_does_not_log_payload(self):
        bot = self.bot()
        with self.assertNoLogs("goygram.botapi", level="DEBUG"):
            await bot.req("sendMessage", {"text": "1:test"})

    async def test_transport_and_malformed_json_errors_are_sanitized(self):
        bot = self.bot()
        self.response = lambda _: web.json_response(["1:test"])
        with self.assertRaises(RuntimeError) as raised:
            await bot.req("getMe")
        self.assertNotIn("1:test", str(raised.exception))
        bot.base = "not-a-url/bot1:test"
        with self.assertRaises(RuntimeError) as raised:
            await bot.req("getMe")
        self.assertNotIn("1:test", repr(raised.exception))
        self.assertIsNone(raised.exception.__context__)

    async def test_polling_persists_in_worker_and_waits_for_write_on_cancel(self):
        bot = self.bot()
        sent = False

        def response(_):
            nonlocal sent
            if sent:
                return web.json_response({"ok": True, "result": []})
            sent = True
            return web.json_response({"ok": True, "result": [{"update_id": 3}, {"update_id": 4}]})

        self.response = response
        running = asyncio.get_running_loop()
        started = asyncio.Event()
        release = threading.Event()
        original = bot._save_offset
        loop_thread = threading.get_ident()
        writes = []

        def slow_write(offset):
            writes.append((offset, threading.get_ident()))
            running.call_soon_threadsafe(started.set)
            if threading.get_ident() != loop_thread:
                release.wait(3)
            original(offset)

        with patch.object(bot, "_save_offset", slow_write):
            poller = asyncio.create_task(bot.spin())
            await asyncio.wait_for(started.wait(), 2)
            try:
                self.assertNotEqual(writes[0][1], loop_thread)
                poller.cancel()
                await asyncio.sleep(0)
                self.assertFalse(poller.done())
            finally:
                release.set()
                poller.cancel()
                try:
                    await asyncio.wait_for(poller, 4)
                except asyncio.CancelledError:
                    pass
        self.assertEqual(self.folder.joinpath("polling.offset").read_text(), "4")
        self.assertEqual([event[0] for event in writes], [4])

    async def test_close_waits_for_an_in_flight_offset_write(self):
        bot = self.bot()
        self.response = lambda _: web.json_response({"ok": True, "result": [{"update_id": 5}, {"update_id": 6}]})
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release = threading.Event()
        original = bot._save_offset
        writes = []

        def slow_write(offset):
            writes.append(offset)
            loop.call_soon_threadsafe(started.set)
            release.wait(3)
            original(offset)

        with patch.object(bot, "_save_offset", slow_write):
            poller = asyncio.create_task(bot.spin())
            await asyncio.wait_for(started.wait(), 2)
            closer = asyncio.create_task(bot.close())
            try:
                await asyncio.sleep(0)
                self.assertFalse(closer.done())
            finally:
                release.set()
                await asyncio.wait_for(asyncio.gather(closer, poller), 4)
        self.assertEqual(writes, [6])
        self.assertEqual(bot.offset_path.read_text(), "6")
        self.assertTrue(bot.sess.closed)

    @unittest.skipUnless(os.name == "posix", "POSIX directory permissions")
    def test_default_offsets_directory_is_private_and_explicit_folder_is_unchanged(self):
        parent = self.folder / ".goygram"
        directory = parent / "offsets"
        directory.mkdir(parents=True)
        parent.chmod(0o755)
        directory.chmod(0o755)
        replace = os.replace
        temp_modes = []

        def verify_atomic_write(source, destination):
            temp_modes.append(stat.S_IMODE(Path(source).stat().st_mode))
            replace(source, destination)

        with patch.object(Path, "home", return_value=self.folder):
            bot = self.bot(offset_path=None)
            with patch("goygram.transports.botapi.os.replace", verify_atomic_write):
                bot._save_offset(123)
        self.assertEqual(temp_modes, [0o600])
        self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(bot.offset_path.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(bot.offset_path.stat().st_mode), 0o600)
        explicit = self.folder / "shared"
        explicit.mkdir()
        explicit.chmod(0o755)
        bot = self.bot(offset_path=explicit / "offset")
        bot._save_offset(456)
        self.assertEqual(stat.S_IMODE(explicit.stat().st_mode), 0o755)

    def test_failed_atomic_replace_keeps_previous_offset_without_temp_files(self):
        bot = self.bot()
        bot._save_offset(99)
        with patch("goygram.transports.botapi.os.replace", side_effect=OSError("replace failed")):
            with self.assertRaisesRegex(OSError, "replace failed"):
                bot._save_offset(123)
        self.assertEqual(list(self.folder.iterdir()), [bot.offset_path])
        self.assertEqual(bot.offset_path.read_text(), "99")

    @unittest.skipUnless(os.name == "posix", "POSIX symlinks")
    def test_default_offsets_directory_does_not_follow_symlinks(self):
        real = self.folder / "other"
        real.mkdir()
        hidden = self.folder / ".goygram"
        hidden.mkdir(mode=0o700)
        hidden.joinpath("offsets").symlink_to(real, target_is_directory=True)
        with patch.object(Path, "home", return_value=self.folder), self.assertRaises(PermissionError):
            bot = self.bot(offset_path=None)
            bot._save_offset(123)
        self.assertEqual(list(real.iterdir()), [])
