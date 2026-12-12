from enum import StrEnum
from time import time
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from goygram.core.fsm import FSMEngine, StateItem
from goygram.filters import state, state_any, text
from goygram.types.obj import Obj


class Store:
    def __init__(self):
        self.items = {}
        self.calls = []

    async def get(self, key):
        self.calls.append(("get", key))
        return self.items.get(key)

    async def set(self, key, value):
        self.calls.append(("set", key))
        self.items[key] = value

    async def update_data(self, key, data):
        self.calls.append(("update_data", key))
        value = self.items.get(key)
        if value is None or value.expiry <= time():
            return None
        data = {**value.data, **data}
        self.items[key] = StateItem(value.state, data, value.expiry)
        return data

    async def clear(self, key):
        self.calls.append(("clear", key))
        self.items.pop(key, None)


class Mode(StrEnum):
    MENU = "menu"
    EDIT = "edit"


class FSMTests(IsolatedAsyncioTestCase):
    async def test_default_sync_and_async_filters_compose(self):
        fsm = FSMEngine()
        app = SimpleNamespace(fsm=fsm)
        event = Obj("bot", {"chat_id": 1, "from_id": 2, "text": "yes"}, app)
        fsm.set(1, 2, Mode.MENU, {"n": 1})
        self.assertEqual(fsm.get(1, 2), "menu")
        self.assertTrue(state(Mode.MENU)(event))
        self.assertTrue(await (text & state(Mode.MENU)).matches(event))
        self.assertEqual(await fsm.aupdate_data(1, 2, {"n": 2}), {"n": 2})
        await fsm.aclear(1, 2)
        self.assertIsNone(fsm.get(1, 2))

    async def test_opt_in_store_is_pointwise_and_persists(self):
        store = Store()
        fsm = FSMEngine(storage=store)
        await fsm.aset("1", "2", Mode.MENU, {"n": 1})
        self.assertEqual(await fsm.aupdate_data(1, 2, {"extra": True}), {"n": 1, "extra": True})
        await fsm.stop()
        fsm = FSMEngine(storage=store)
        self.assertEqual(await fsm.aget(1, 2), "menu")
        await fsm.aset(1, 2, Mode.EDIT)
        self.assertEqual(await fsm.aget_data(1, 2), {"n": 1, "extra": True})
        app = SimpleNamespace(fsm=fsm)
        event = Obj("mt", {"chat_id": 1, "from_id": 2, "text": "yes"}, app)
        self.assertTrue(await (text & ~state(Mode.MENU) & state_any(Mode.EDIT)).matches(event))
        self.assertFalse(await (state(Mode.MENU) | ~state_any(Mode.EDIT)).matches(event))
        await fsm.aclear(1, 2)
        self.assertIsNone(await fsm.aget(1, 2))
        self.assertEqual({key for _, key in store.calls}, {(1, 2)})

    async def test_memory_does_not_build_snapshot_without_listener(self):
        fsm = FSMEngine()
        fsm.snapshot = lambda: self.fail("unneeded whole-table snapshot")
        fsm.set(1, 2, Mode.MENU)
        fsm.clear(1, 2)


class UITests(IsolatedAsyncioTestCase):
    async def test_one_message_bound_to_owner_transport_and_revision_after_restart(self):
        from goygram.ui import Back, Flow, Paginator, Screen, Select, Toggle

        for transport, response in (
            ("bot", {"message_id": 42, "chat": {"id": -77}}),
            ("mt", {"ok": True, "result": {"_": "updates", "updates": [
                {"_": "updateNewMessage", "message": {"id": 42, "out": True}}
            ]}}),
        ):
            with self.subTest(transport=transport):
                store = Store()
                screens = {
                    "home": Screen("Home", links={"Options": "options"}),
                    "options": Screen(
                        lambda data: f"Enabled={data.get('enabled', False)}",
                        (Toggle("Enabled", "enabled"), Paginator("page", 2),
                         Select("color", {"Red": "r", "Blue": "b"}), Back()),
                    ),
                }
                app = SimpleNamespace(via=lambda *args: transport, send_msg=AsyncMock(return_value=response),
                                      edit_msg=AsyncMock(return_value={"ok": True, "result": {}}), on_cb=lambda h: h)
                flow = Flow(app, "settings", screens, storage=store)
                self.assertEqual(await flow.show(-77, 3, "home"), 42)
                token, = buttons(app.send_msg)
                flow = Flow(app, "settings", screens, storage=store)
                for bad in (Event(app, transport, token, user=4), Event(app, transport, token, message=43),
                            Event(app, "mt" if transport == "bot" else "bot", token)):
                    self.assertFalse(await flow.dispatch(bad))
                self.assertTrue(await flow.dispatch(Event(app, transport, token)))
                app.edit_msg.assert_awaited_once()
                self.assertEqual(app.edit_msg.call_args.args, (-77, 42, "Enabled=False"))
                self.assertEqual(app.edit_msg.call_args.kwargs["via"], transport)
                self.assertFalse(await flow.dispatch(Event(app, transport, token)))
                toggle, next_page, red, blue, back = buttons(app.edit_msg)
                self.assertTrue(await flow.dispatch(Event(app, transport, toggle)))
                self.assertEqual(app.edit_msg.call_args.args, (-77, 42, "Enabled=True"))
                next_page = buttons(app.edit_msg)[1]
                self.assertTrue(await flow.dispatch(Event(app, transport, next_page)))
                blue = next(v for k, v in labeled_buttons(app.edit_msg) if k == "Blue")
                self.assertTrue(await flow.dispatch(Event(app, transport, blue)))
                back = next(v for k, v in labeled_buttons(app.edit_msg) if k == "Back")
                self.assertTrue(await flow.dispatch(Event(app, transport, back)))
                self.assertEqual(app.edit_msg.call_args.args, (-77, 42, "Home"))
                app.send_msg.assert_awaited_once()
                self.assertEqual((await store.get((-77, 3))).data["data"],
                                 {"enabled": True, "page": 1, "color": "b"})


class Event(Obj):
    def __init__(self, app, src, token, *, user=3, message=42):
        super().__init__(src, {"kind": "cb", "query_id": 1, "chat_id": -77, "from_id": user,
                               "msg_id": message, "data": token}, app)

    async def answer(self, *args, **kwargs):
        pass


def labeled_buttons(call):
    return [(b["text"], b["callback_data"]) for row in call.call_args.kwargs["kbd"].build()["inline_keyboard"]
            for b in row]


def buttons(call):
    return [data for _, data in labeled_buttons(call)]


class SQLiteTests(IsolatedAsyncioTestCase):
    async def test_restart_expiry_and_updates_are_atomic(self):
        import asyncio
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from goygram.storage import SQLiteStorage

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.db"
            first = SQLiteStorage(path)
            fsm = FSMEngine(storage=first)
            await fsm.aset(-100, 3, Mode.MENU, {"untouched": [1, True]})
            second = SQLiteStorage(path)
            await asyncio.gather(first.update_data((-100, 3), {"a": 1}),
                                 second.update_data((-100, 3), {"b": False}))
            self.assertEqual(await FSMEngine(storage=second).aget_data(-100, 3),
                             {"untouched": [1, True], "a": 1, "b": False})
            await second.set((-100, 4), StateItem(Mode.EDIT, {}, time() - 1))
            self.assertIsNone(await first.get((-100, 4)))
            self.assertIsNone(await first.update_data((-100, 4), {"expired": True}))
            await first.clear((-100, 3))
            self.assertIsNone(await second.get((-100, 3)))


class UITransportTests(IsolatedAsyncioTestCase):
    async def test_mt_rpc_wrapper_edit_failure_does_not_advance_and_empty_markup(self):
        from goygram import GoyGram
        from goygram.ui import Flow, Screen

        app = GoyGram(bot_token="123:test", bot_offset_path="/dev/null")
        app.core.mt = SimpleNamespace(resolve_peer=AsyncMock(return_value=b"peer"))
        replies = iter((
            {"ok": True, "result": {"_": "updateShortSentMessage", "id": 42}},
            {"ok": False, "error": "MESSAGE_ID_INVALID"},
            {"ok": True, "result": {"_": "updates"}},
            {"ok": True, "result": True},
        ))
        rpc = app.core._mt_rpc = AsyncMock(side_effect=lambda *a, **kw: next(replies))
        store = Store()
        flow = Flow(app, "mt", {"a": Screen("A", links={"Next": "b"}), "b": Screen("B")}, storage=store)
        self.assertEqual(await flow.show(-77, 3, "a", via="mt"), 42)
        markup = rpc.await_args.kwargs["reply_markup"]
        token = markup["rows"][0]["buttons"][0]["type"]["data"].decode()
        event = Obj("mt", {"kind": "cb", "query_id": 1, "chat_id": -77, "from_id": 3, "msg_id": 42,
                           "data": token}, app)
        with self.assertRaisesRegex(RuntimeError, "MESSAGE_ID_INVALID"):
            await flow.dispatch(event)
        self.assertEqual((await store.get((-77, 3))).data["stack"], ["a"])
        self.assertTrue(await flow.dispatch(event))
        edit = rpc.await_args_list[-2]
        self.assertEqual(edit.args, ("messages.editMessage",))
        self.assertEqual(edit.kwargs["id"], 42)
        self.assertEqual(edit.kwargs["reply_markup"], {"_": "replyInlineMarkup", "rows": []})
        self.assertEqual(rpc.await_args.args, ("messages.setBotCallbackAnswer",))

    async def test_bot_api_callbacks_edit_same_message_and_clear_keyboard(self):
        from aiohttp import web
        from aiohttp.test_utils import TestServer
        from goygram import GoyGram
        from goygram.ui import Flow, Screen

        seen = []

        async def reply(request):
            method = request.match_info["method"]
            data = await request.json()
            seen.append((method, data))
            if method == "answerCallbackQuery":
                return web.json_response({"ok": True, "result": True})
            return web.json_response({"ok": True, "result": {"message_id": 42, "chat": {"id": -77}}})

        api = web.Application()
        api.router.add_post("/bot123:test/{method}", reply)
        async with TestServer(api) as server:
            app = GoyGram(bot_token="123:test", bot_base=str(server.make_url("/")).rstrip("/"),
                          bot_trust_env=False, bot_offset_path="/dev/null")
            try:
                flow = Flow(app, "bot", {"a": Screen("A", links={"Next": "b"}), "b": Screen("B")},
                            storage=Store()).bind()
                self.assertEqual(await flow.show(-77, 3, "a"), 42)
                token = seen[0][1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
                callback = {"callback_query": {"id": "1", "from": {"id": 3}, "data": token,
                                               "message": {"message_id": 42, "chat": {"id": -77}}}}
                await app.disp.one({"src": "bot", "data": app.bot.norm(callback)})
                self.assertEqual([method for method, _ in seen], ["sendMessage", "editMessageText", "answerCallbackQuery"])
                self.assertEqual(seen[1][1],
                                 {"message_id": 42, "chat_id": -77, "text": "B", "reply_markup": {"inline_keyboard": []}})
            finally:
                await app.bot.close()
