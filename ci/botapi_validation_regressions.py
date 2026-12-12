import sys
import tempfile
import unittest
from pathlib import Path

from aiohttp import web

from goygram.api.methods import BotAPI
from goygram.transports.botapi import BotNet


class BotAPIValidationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        app = web.Application()

        async def endpoint(request):
            payload = await request.post() if request.content_type == "multipart/form-data" else await request.json()
            payload = {k: v.file.read() if isinstance(v, web.FileField) else v for k, v in payload.items()}
            self.calls.append((request.match_info["method"], payload))
            return web.json_response({"ok": True, "result": True})

        app.router.add_post("/bot1:test/{method}", endpoint)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.offset = Path(tmp.name) / "offset"

    def net(self, **options):
        net = BotNet("1:test", None, base=self.base, offset_path=self.offset, trust_env=False, **options)
        self.addAsyncCleanup(net.close)
        return net

    async def test_default_path_retains_original_request_method(self):
        module = "goygram.transports._botapi_validation"
        original = sys.modules.pop(module, None)
        try:
            net = self.net()
            self.assertIs(net.req.__func__, BotNet.req)
            self.assertTrue(await BotAPI(net).send_message(text="example", parse_mde="HTML"))
            self.assertNotIn(module, sys.modules)
        finally:
            if original is not None:
                sys.modules[module] = original

    async def test_known_method_rejects_typo_and_wrong_primitive_before_http(self):
        api = BotAPI(self.net(dev_validate=True))
        with self.assertRaisesRegex(ValueError, "parse_mde"):
            await api.send_message(chat_id=1, text="example", parse_mde="HTML")
        with self.assertRaisesRegex(TypeError, "chat_id.*Integer or String"):
            await api.send_message(chat_id=True, text="example")
        with self.assertRaisesRegex(ValueError, "text"):
            await api.send_message(chat_id=1)
        self.assertEqual(self.calls, [])
        self.assertIsNone(api.net.sess)

    async def test_case_insensitive_method_and_future_dynamic_method(self):
        net = self.net(dev_validate=True)
        self.assertTrue(await net.req("SENDMESSAGE", {"chat_id": "@group", "text": "example"}))
        self.assertTrue(await BotAPI(net).send_future_method(new_param=123))
        self.assertEqual([m for m, _ in self.calls], ["SENDMESSAGE", "sendFutureMethod"])

    async def test_multipart_uploads_and_structured_values(self):
        api = BotAPI(self.net(dev_validate=True))
        self.assertTrue(await api.send_photo(chat_id=1, photo=("image.dat", b"abc", "application/octet-stream")))
        self.assertEqual(self.calls[-1][1]["photo"], b"abc")
        self.assertTrue(await api.send_media_group(chat_id=1, media=[{"type": "photo", "media": b"photo"}]))
        self.assertIn("attach://file0", self.calls[-1][1]["media"])
        with self.assertRaisesRegex(TypeError, "reaction.*Array"):
            await api.set_message_reaction(chat_id=1, message_id=1, reaction={})

    async def test_named_upload_attachment_is_not_a_parameter_typo(self):
        api = BotAPI(self.net(dev_validate=True))
        self.assertTrue(await api.send_photo(chat_id=1, photo="attach://picture", picture=b"abc"))
        self.assertEqual(self.calls[-1][1]["picture"], b"abc")
        with self.assertRaisesRegex(ValueError, "unreferenced"):
            await api.send_photo(chat_id=1, photo="attach://picture", unreferenced=b"abc")

    async def test_required_and_optional_fields_and_deprecated_method_alias(self):
        net = self.net(dev_validate=True)
        self.assertTrue(await net.req("getMe"))
        with self.assertRaisesRegex(ValueError, "thing"):
            await net.req("getMe", {"thing": 1})
        with self.assertRaisesRegex(TypeError, "chat_id"):
            await net.req("getChatMembersCount", {"chat_id": []})
        self.assertTrue(await net.req("sendMessage", {"text": "example", "parse_mode": None}))
