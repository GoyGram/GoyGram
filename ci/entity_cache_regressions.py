import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from goygram.client import AppCfg, AppCore


class EntityCacheRegressions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = AppCore(AppCfg())
        self.app.bot = object()
        self.app.mt = SimpleNamespace(resolve_peer=AsyncMock(return_value=b"peer"))
        self.app.bot_req = AsyncMock()
        self.app.mt_req = AsyncMock()
        self.app.typed_peer = AsyncMock(return_value={"_": "inputUser", "user_id": 7, "access_hash": 1})

    async def test_chat_cache_keeps_bot_and_mtproto_pairs_separate(self):
        bot = {"id": 7, "title": "Bot view"}
        mt = {"ok": True, "result": {"_": "messages.peerDialogs"}}
        self.app.bot_req.return_value = bot
        self.app.mt_req.return_value = mt

        self.assertIs(await self.app.get_chat(7, via="api"), bot)
        self.assertIs(await self.app.get_chat(7, via="mtproto"), mt)
        self.assertIs(await self.app.get_chat("bot:7"), bot)
        self.assertIs(await self.app.get_chat("mt:7"), mt)
        self.app.bot_req.assert_awaited_once_with("getChat", chat_id=7)
        self.app.mt_req.assert_awaited_once_with("messages.getPeerDialogs", peers=[{"_": "inputDialogPeer", "peer": b"peer"}])

    async def test_user_shapes_refresh_and_empty_success(self):
        mt = {"_": "user", "id": 7}
        self.app.mt_req.return_value = {"ok": True, "result": [mt]}
        self.app.bot_req.side_effect = [{}, {"id": 7, "first_name": "new"}]

        self.assertEqual(await self.app.get_user(7, via="bot"), {})
        self.assertEqual(await self.app.get_user(7, via="bot"), {})
        self.assertIs(await self.app.get_user("mt:7"), mt)
        self.assertIs(await self.app.get_user(7, via="mtproto"), mt)
        self.assertEqual(await self.app.get_user("bot:7", refresh=True), {"id": 7, "first_name": "new"})
        self.assertEqual(await self.app.get_user(7, via="api"), {"id": 7, "first_name": "new"})
        self.assertEqual(self.app.bot_req.await_count, 2)
        self.app.mt_req.assert_awaited_once_with("users.getUsers", id=[{"_": "inputUser", "user_id": 7, "access_hash": 1}])

    async def test_none_keeps_retry_behavior(self):
        self.app.bot_req.side_effect = [None, {"id": 7}]
        self.assertIsNone(await self.app.get_user(7))
        self.assertEqual(await self.app.get_user(7), {"id": 7})

    async def test_lru_and_ttl(self):
        from goygram._entity_cache import EntityCache

        now = 100.0
        self.app.chat_cache = EntityCache(capacity=2, ttl=10)
        self.app.bot_req.side_effect = lambda method, chat_id: {"id": chat_id}
        with patch("goygram._entity_cache.monotonic", side_effect=lambda: now):
            await self.app.get_chat(1)
            await self.app.get_chat(2)
            await self.app.get_chat(1)
            await self.app.get_chat(3)
            self.assertEqual(len(self.app.chat_cache), 2)
            await self.app.get_chat(1)
            self.assertEqual([c.kwargs["chat_id"] for c in self.app.bot_req.await_args_list], [1, 2, 3])
            now = 107.0
            await self.app.get_chat(2)
            now = 110.0
            await self.app.get_chat(1)
            self.assertEqual([c.kwargs["chat_id"] for c in self.app.bot_req.await_args_list], [1, 2, 3, 2, 1])

    async def test_failed_mt_request_is_not_kept_as_cached_entity(self):
        error = {"ok": False, "error": "TEMPORARY"}
        result = {"ok": True, "result": {"_": "messages.peerDialogs"}}
        self.app.mt_req.side_effect = [error, result]
        self.assertIs(await self.app.get_chat("mt:7"), error)
        self.assertIs(await self.app.get_chat("mt:7"), result)
        self.assertIs(await self.app.get_chat("mt:7"), result)
        self.assertEqual(self.app.mt_req.await_count, 2)

    async def test_bot_entity_reads_through_public_loopback_api(self):
        from aiohttp import web
        from aiohttp.test_utils import TestServer

        calls = []

        async def receive(request):
            payload = await request.json()
            self.assertEqual(payload["chat_id"], 7)
            calls.append(request.path)
            return web.json_response({"ok": True, "result": {"id": 7, "title": str(len(calls))}})

        server = web.Application()
        server.router.add_post("/botfixture:token/getChat", receive)
        async with TestServer(server) as fixture:
            from goygram import GoyGram

            app = GoyGram(bot_token="fixture:token", bot_base=str(fixture.make_url("/")).rstrip("/"), bot_trust_env=False)
            try:
                self.assertEqual((await app.get_chat(7, via="api"))["title"], "1")
                self.assertEqual((await app.get_chat("bot:7"))["title"], "1")
                self.assertEqual((await app.get_chat(7, via="bot", refresh=True))["title"], "2")
                self.assertEqual(len(calls), 2)
            finally:
                await app.core.bot.close()
