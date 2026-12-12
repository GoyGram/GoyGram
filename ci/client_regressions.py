import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from goygram.client import AppCore


class ClientRegressions(unittest.IsolatedAsyncioTestCase):
    async def test_album_formats_each_mtproto_caption_and_uses_big_input_file(self):
        class App:
            mt = SimpleNamespace(
                resolve_peer=AsyncMock(return_value=b"peer"),
                upload_file=AsyncMock(return_value={"id": 5, "parts": 21, "name": "big.png", "big": True}),
            )
            via = lambda self, chat, via: "mtproto"
            raw_chat = lambda self, chat: chat
            mt_req = AsyncMock(side_effect=[{"photo": {"id": 7, "access_hash": 8, "file_reference": b"ref"}}, {}])

        app = App()
        await AppCore.send_media_group(app, 1, [("photo", b"bytes", "<b>🙂</b>")], parse_mode="HTML")
        req = app.mt_req.await_args.kwargs
        self.assertNotIn("parse_mode", req)
        item = req["multi_media"][0]
        self.assertEqual(item["message"], "🙂")
        self.assertEqual(item["entities"], [{"_":"messageEntityBold","offset":0,"length":2}])
        upload = app.mt_req.await_args_list[0]
        self.assertEqual(upload.args, ("messages.uploadMedia",))
        self.assertEqual(upload.kwargs["media"]["file"], {"_":"inputFileBig","id":5,"parts":21,"name":"big.png"})
        self.assertEqual(item["media"], {"_": "inputMediaPhoto", "id": {"_": "inputPhoto", "id": 7, "access_hash": 8, "file_reference": b"ref"}})

    async def test_bot_album_moves_default_parse_mode_into_each_caption(self):
        class App:
            via = lambda self, chat, via: "bot"
            raw_chat = lambda self, chat: chat
            bot_req = AsyncMock()

        app = App()
        await AppCore.send_media_group(app, 1, [("photo", "file", "<b>Hi</b>"), {"type":"photo","media":"other","caption":"*Hi*","parse_mode":"MarkdownV2"}], parse_mode="HTML")
        req = app.bot_req.await_args.kwargs
        self.assertNotIn("parse_mode", req)
        self.assertEqual([part["parse_mode"] for part in req["media"]], ["HTML", "MarkdownV2"])

    async def test_ask_gets_reply_before_send_returns_and_skips_own_prompt(self):
        from goygram.types.obj import Obj

        app = AppCore.__new__(AppCore)
        app.conversation_waiters = {}

        async def send(chat_id, text, **kw):
            await app._conv_dispatch(Obj("mt", {"kind":"msg","chat_id":chat_id,"from_id":7,"text":text,"is_me":True}, app))
            await app._conv_dispatch(Obj("mt", {"kind":"msg","chat_id":chat_id,"from_id":8,"text":"answer"}, app))
        app.send_msg = send
        result = await app.ask(1, "question", timeout=0.05)
        self.assertIsNotNone(result)
        self.assertEqual(result.text, "answer")
        self.assertFalse(app.conversation_waiters)

    async def test_polling_conflict_does_not_delete_the_webhook(self):
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from aiohttp import web
        from aiohttp.test_utils import TestServer
        from goygram.core.bus import Bus
        from goygram.transports.botapi import BotNet

        requests = []

        async def reply(request):
            requests.append(request.path)
            return web.json_response(
                {"ok": False, "description": "terminated by other getUpdates request"}, status=409
            )

        app = web.Application()
        app.router.add_post("/{endpoint:.*}", reply)
        async with TestServer(app) as server:
            base = str(server.make_url("/")).rstrip("/")
            with TemporaryDirectory() as home, patch.dict(os.environ, {"HOME": home}, clear=True):
                for trust_env in (True, False):
                    with self.subTest(trust_env=trust_env):
                        requests.clear()
                        bot = BotNet("fixture:token", Bus(), base=base, offset_path=Path(home) / "offset", trust_env=trust_env)
                        try:
                            with self.assertRaisesRegex(RuntimeError, "409"):
                                await bot.req("getUpdates")
                        finally:
                            await bot.close()
                        self.assertEqual(requests, ["/botfixture:token/getUpdates"])

    async def test_numeric_mentions_resolve_to_input_users_without_touching_caller_data(self):
        app = AppCore.__new__(AppCore)
        app.mt = object()
        app.api_id = app.api_hash = None
        app.typed_peer = AsyncMock(return_value={"_":"inputUser","user_id":71,"access_hash":92})
        app._mt_rpc = AsyncMock(return_value={"ok":True})
        entity = {"_":"inputMessageEntityMentionName","user_id":71,"offset":0,"length":4}
        await app.mt_req("messages.sendMessage", message="user", entities=[entity])
        self.assertEqual(entity["user_id"], 71)
        self.assertEqual(app._mt_rpc.await_args.kwargs["entities"][0]["user_id"], {"_":"inputUser","user_id":71,"access_hash":92})
        app.typed_peer.assert_awaited_once_with(71, "user")

    async def test_unresolved_numeric_mention_keeps_plain_message_text(self):
        app = AppCore.__new__(AppCore)
        app.mt = object()
        app.api_id = app.api_hash = None
        app.typed_peer = AsyncMock(side_effect=ValueError("access hash unavailable"))
        app._mt_rpc = AsyncMock(return_value={"ok":True})
        await app.mt_req("messages.sendMessage", message='<a href="tg://user?id=71">user</a>', parse_mode="html")
        self.assertEqual(app._mt_rpc.await_args.kwargs["message"], "user")
        self.assertEqual(app._mt_rpc.await_args.kwargs["entities"], [])
