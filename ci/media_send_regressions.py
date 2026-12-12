import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import web

from goygram import GoyGram
from goygram.client import AppCore


class MediaSendTests(unittest.IsolatedAsyncioTestCase):
    def _mock_mt_app(self):
        with patch.object(AppCore, "_init_tl_schema"):
            return GoyGram(mt_host="127.0.0.1", mt_port=9999)

    async def test_bot_album_encodes_local_attachments_and_does_not_mutate_input(self):
        seen = {}

        async def endpoint(request):
            for name, value in (await request.post()).items():
                seen[name] = (value.filename, value.file.read()) if isinstance(value, web.FileField) else value
            return web.json_response({"ok": True, "result": [{"message_id": 1}]})

        site_app = web.Application()
        site_app.router.add_post("/bot1:test/sendMediaGroup", endpoint)
        runner = web.AppRunner(site_app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "one.jpg"
            path.write_bytes(b"first photo")
            second = Path(folder) / "two.jpg"
            second.write_bytes(b"second photo")
            app = GoyGram(bot_token="1:test", bot_base=f"http://127.0.0.1:{runner.addresses[0][1]}", bot_trust_env=False, dev_validate=True)
            self.addAsyncCleanup(app.core.bot.close)
            original = {"type": "photo", "media": path, "caption": "<b>Hi</b>"}
            await app.send_media_group(1, [original, ("photo", str(second)), ("photo", "cached_file_id"), ("photo", "https://example.org/image.jpg")], parse_mode="HTML", reply_to=5)
            self.assertEqual(original, {"type": "photo", "media": path, "caption": "<b>Hi</b>"})
            media = json.loads(seen["media"])
            for item, expected in zip(media, [("one.jpg", b"first photo"), ("two.jpg", b"second photo")]):
                self.assertTrue(item["media"].startswith("attach://"))
                self.assertEqual(seen[item["media"][9:]], expected)
            self.assertEqual(media[0]["parse_mode"], "HTML")
            self.assertEqual(media[2]["media"], "cached_file_id")
            self.assertEqual(media[3]["media"], "https://example.org/image.jpg")
            self.assertEqual(json.loads(seen["reply_parameters"]), {"message_id": 5})

    async def test_mt_single_media_formats_caption_and_reply_and_preserves_explicit_entities(self):
        app = self._mock_mt_app()
        core = app.core
        rpc = AsyncMock(return_value={})
        source = {"_": "inputMediaEmpty"}
        with patch.object(core, "_mt_rpc", rpc), patch.object(core.mt, "resolve_peer", AsyncMock(return_value={"_": "inputPeerSelf"})):
            await app.send_photo(1, source, "<b>😀</b> &amp; X", parse_mode="HTML", reply_to=42)
            params = rpc.call_args.kwargs
            self.assertEqual(params["message"], "😀 & X")
            self.assertEqual(params["entities"], [{"_": "messageEntityBold", "offset": 0, "length": 2}])
            self.assertEqual(params["reply_to"], {"_": "inputReplyToMessage", "reply_to_msg_id": 42})
            explicit = [{"_": "messageEntityItalic", "offset": 0, "length": 3}]
            await app.send_photo(1, source, "raw", parse_mode="HTML", caption_entities=explicit)
            params = rpc.call_args.kwargs
            self.assertEqual(params["entities"], explicit)
            self.assertNotIn("caption_entities", params)
            self.assertNotIn("parse_mode", params)

    async def test_mt_single_local_video_probe_runs_off_loop(self):
        app = self._mock_mt_app()
        core = app.core
        rpc = AsyncMock(return_value={})
        called_from = []

        def probe(path):
            called_from.append((Path(path).name, threading.get_ident()))
            return 11

        on_loop = threading.get_ident()
        upload = AsyncMock(return_value={"id": 1, "parts": 1, "name": "test.mp4"})
        with patch.object(core, "_mt_rpc", rpc), patch.object(core.mt, "resolve_peer", AsyncMock(return_value={"_": "inputPeerSelf"})), patch.object(core.mt, "upload_file", upload), patch("goygram.sugar.media_duration", probe):
            await app.send_video(1, Path("test.mp4"), "caption")
        self.assertEqual(called_from[0][0], "test.mp4")
        self.assertNotEqual(called_from[0][1], on_loop)
        self.assertEqual(rpc.call_args.kwargs["media"]["attributes"][-1]["duration"], 11)

    async def test_mt_album_resolves_uploaded_media_before_sending(self):
        app = self._mock_mt_app()
        core = app.core
        peer = {"_": "inputPeerSelf"}
        old = {"_": "inputMediaDocument", "id": {"_": "inputDocument", "id": 3, "access_hash": 6, "file_reference": b"old"}}
        response = {"_": "messageMediaPhoto", "photo": {"_": "photo", "id": 9, "access_hash": 8, "file_reference": b"ref"}}
        rpc = AsyncMock(side_effect=[response, {"_": "updatesTooLong"}])
        upload = AsyncMock(return_value={"id": 1, "parts": 1, "name": "test.jpg"})
        with patch.object(core, "_mt_rpc", rpc), patch.object(core.mt, "resolve_peer", AsyncMock(return_value=peer)), patch.object(core.mt, "upload_file", upload):
            await app.send_media_group(1, [("photo", b"image", "<i>😀</i>"), ("document", old)], parse_mode="HTML", reply_to=5)
        upload.assert_awaited_once()
        first, last = rpc.call_args_list
        self.assertEqual(first.args, ("messages.uploadMedia",))
        self.assertEqual(first.kwargs["media"]["_"], "inputMediaUploadedPhoto")
        self.assertEqual(last.args, ("messages.sendMultiMedia",))
        photo, document = last.kwargs["multi_media"]
        self.assertEqual(photo["media"], {"_": "inputMediaPhoto", "id": {"_": "inputPhoto", "id": 9, "access_hash": 8, "file_reference": b"ref"}})
        self.assertEqual(photo["message"], "😀")
        self.assertEqual(photo["entities"], [{"_": "messageEntityItalic", "offset": 0, "length": 2}])
        self.assertEqual(document["media"], old)
        self.assertEqual(last.kwargs["reply_to"], {"_": "inputReplyToMessage", "reply_to_msg_id": 5})
