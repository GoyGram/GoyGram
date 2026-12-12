import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from goygram.client import AppCore, _DialogIter, _HistoryIter, _SearchIter


class ClientIteratorsRegressions(unittest.IsolatedAsyncioTestCase):
    def app(self, *pages):
        app = AppCore.__new__(AppCore)
        app.mt = SimpleNamespace(resolve_peer=AsyncMock(side_effect=lambda peer: {"peer": peer}))
        app.mt_req = AsyncMock(side_effect=pages)
        app.raw_chat = lambda chat: chat
        app.via = lambda chat, via: via or "mt"
        return app

    async def test_history_limits_and_offsets_across_pages(self):
        app = self.app({"result": {"messages": [{"id": 8}, {"id": 7}]}}, {"messages": [{"id": 6}]})
        it = app.iter_history(12, limit=3, batch=2)
        self.assertIsInstance(it, _HistoryIter)
        self.assertEqual([message["id"] async for message in it], [8, 7, 6])
        requests = app.mt_req.await_args_list
        self.assertEqual([(req.kwargs["offset_id"], req.kwargs["limit"]) for req in requests], [(0, 2), (7, 1)])
        self.assertEqual([req.args for req in requests], [("messages.getHistory",)] * 2)
        with self.assertRaisesRegex(RuntimeError, "requires the mtproto transport"):
            await anext(app.iter_history(12, via="bot"))

    async def test_search_limits_offsets_and_sender_filter_across_pages(self):
        app = self.app({"result": {"messages": [{"id": 5}]}}, {"messages": [{"id": 3}]})
        it = app.iter_search(12, "hello", limit=2, batch=1, from_user=22)
        self.assertIsInstance(it, _SearchIter)
        self.assertEqual([message["id"] async for message in it], [5, 3])
        requests = app.mt_req.await_args_list
        self.assertEqual([req.args for req in requests], [("messages.search",)] * 2)
        self.assertEqual([(req.kwargs["offset_id"], req.kwargs["from_id"], req.kwargs["q"]) for req in requests],
                         [(0, {"peer": 22}, "hello"), (5, {"peer": 22}, "hello")])

    async def test_dialogs_keeps_peer_date_and_folder_cursor(self):
        peer = {"channel_id": 5}
        app = self.app({"result": {"dialogs": [{"peer": peer, "top_message": 9}],
                                   "messages": [{"id": 9, "peer_id": peer, "date": 200}]}},
                       {"dialogs": [{"peer": {"chat_id": 3}, "top_message": 4}]})
        it = app.iter_dialogs(limit=2, batch=1, folder=2)
        self.assertIsInstance(it, _DialogIter)
        self.assertEqual([dialog["top_message"] async for dialog in it], [9, 4])
        requests = app.mt_req.await_args_list
        self.assertEqual([req.args for req in requests], [("messages.getDialogs",)] * 2)
        self.assertEqual(requests[0].kwargs["offset_peer"], {"_": "inputPeerEmpty"})
        self.assertEqual(requests[1].kwargs["offset_peer"], {"peer": -1000000000005})
        self.assertEqual(requests[1].kwargs["offset_date"], 200)
        self.assertEqual(requests[1].kwargs["offset_id"], 9)
        self.assertEqual(requests[1].kwargs["folder_id"], 2)
        self.assertTrue(requests[1].kwargs["exclude_pinned"])

    async def test_old_iterator_monkeypatch_names_still_dispatch(self):
        app = self.app()
        for symbol, method, args in (
            ("_HistoryIter", app.iter_history, (12,)),
            ("_SearchIter", app.iter_search, (12, "q")),
            ("_DialogIter", app.iter_dialogs, ()),
        ):
            with self.subTest(symbol=symbol), patch(f"goygram._client_core.{symbol}") as factory:
                self.assertIs(method(*args), factory.return_value)
                self.assertIs(factory.call_args.args[0], app)

    async def test_repeated_or_forward_message_cursor_stops_permanently(self):
        for method, args in (("iter_history", (12,)), ("iter_search", (12, "q"))):
            with self.subTest(method=method):
                app = self.app({"messages": [{"id": 8}, {"id": 7}]}, {"messages": [{"id": 8}, {"id": 7}]})
                it = getattr(app, method)(*args, batch=2)
                self.assertEqual([row["id"] async for row in it], [8, 7])
                with self.assertRaises(StopAsyncIteration):
                    await anext(it)
                self.assertEqual(app.mt_req.await_count, 2)

    async def test_short_sliced_history_can_continue(self):
        app = self.app(
            {"result": {"_": "messages.messagesSlice", "messages": [{"id": 9}]}},
            {"result": {"_": "messages.messages", "messages": [{"id": 7}]}},
        )
        self.assertEqual([row["id"] async for row in app.iter_history(12, batch=5)], [9, 7])
        self.assertEqual(app.mt_req.await_count, 2)

    async def test_repeated_dialog_cursor_stops_without_dropping_first_page(self):
        peer = {"user_id": 42}
        data = {
            "_": "messages.dialogsSlice",
            "dialogs": [{"peer": peer, "top_message": 8}],
            "messages": [{"peer_id": peer, "id": 8, "date": 99}],
        }
        app = self.app({"result": data}, {"result": data})
        self.assertEqual([row["top_message"] async for row in app.iter_dialogs(batch=1)], [8])
        self.assertEqual(app.mt_req.await_count, 2)
