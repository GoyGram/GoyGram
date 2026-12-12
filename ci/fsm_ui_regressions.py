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


class FlowFeatureTests(IsolatedAsyncioTestCase):
    async def test_bot_async_media_and_reply_input_edit_then_replace(self):
        from aiohttp import web
        from aiohttp.test_utils import TestServer
        from goygram import GoyGram
        from goygram.ui import Document, Flow, Photo, Screen, TextInput

        requests = []

        async def reply(request):
            method = request.match_info["method"]
            data = await request.json()
            requests.append((method, data))
            if method in {"answerCallbackQuery", "deleteMessage"}:
                return web.json_response({"ok": True, "result": True})
            message_id = 43 if method == "sendMessage" else 42
            return web.json_response({"ok": True, "result": {"message_id": message_id, "chat": {"id": -77}}})

        async def finish(data):
            return "Hello " + data["name"]

        api = web.Application()
        api.router.add_post("/bot123:test/{method}", reply)
        async with TestServer(api) as server:
            app = GoyGram(bot_token="123:test", bot_base=str(server.make_url("/")).rstrip("/"), bot_trust_env=False,
                          bot_offset_path="/dev/null", offline_schema=True)
            try:
                screens = {
                    "intro": Screen("Photo", links={"Next": "document"}, media=Photo("photo_id")),
                    "document": Screen("Reply with a name", media=Document("document_id"),
                                       input=TextInput("name", "done")),
                    "done": Screen(finish),
                }
                store = Store()
                flow = Flow(app, "name", screens, storage=store)
                self.assertEqual(await flow.show(-77, 3, "intro"), 42)
                token = requests[0][1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
                self.assertTrue(await flow.dispatch(Event(app, "bot", token)))
                self.assertEqual(requests[1], ("editMessageMedia", {"chat_id": -77, "message_id": 42,
                    "media": {"type": "document", "media": "document_id", "caption": "Reply with a name"},
                    "reply_markup": {"inline_keyboard": []}}))
                self.assertFalse(await flow.dispatch(Event(app, "bot", token)))
                flow = Flow(app, "name", screens, storage=store).bind()
                for uid, reply_to in ((4, 42), (3, 41), (3, 42)):
                    message = {"message_id": 100 + uid + reply_to, "text": "Sam", "chat": {"id": -77},
                               "from": {"id": uid}, "reply_to_message": {"message_id": reply_to}}
                    await app.disp.one({"src": "bot", "data": app.bot.norm({"message": message})})
                self.assertEqual([method for method, _ in requests],
                                 ["sendPhoto", "editMessageMedia", "sendMessage", "deleteMessage"])
                self.assertEqual(requests[-2][1]["text"], "Hello Sam")
                self.assertEqual(requests[-1][1]["message_id"], 42)
                self.assertEqual((await store.get((-77, 3))).data["message"], 43)
            finally:
                await app.bot.close()

    async def test_mt_photo_to_document_uses_same_id_and_text_input(self):
        from goygram import GoyGram
        from goygram.ui import Document, Flow, Photo, Screen, TextInput

        app = GoyGram(bot_token="123:test", bot_offset_path="/dev/null", offline_schema=True)
        app.core.mt = SimpleNamespace(resolve_peer=AsyncMock(return_value=b"peer"))
        app.core._mt_rpc = rpc = AsyncMock(return_value={"ok": True, "result": {"_": "updateShortSentMessage", "id": 42}})
        store = Store()
        async def caption(data):
            return data.get("name", "Document")

        flow = Flow(app, "mt", {
            "photo": Screen("Photo", media=Photo("https://example.com/image.jpg"), links={"Next": "doc"}),
            "doc": Screen(caption, media=Document("https://example.com/example.pdf"), input=TextInput("name")),
        }, storage=store).bind()
        self.assertEqual(await flow.show(-77, 3, "photo", via="mt"), 42)
        args = rpc.await_args
        self.assertEqual(args.args, ("messages.sendMedia",))
        self.assertEqual(args.kwargs["media"]["_"], "inputMediaPhotoExternal")
        token = args.kwargs["reply_markup"]["rows"][0]["buttons"][0]["type"]["data"].decode()
        self.assertTrue(await flow.dispatch(Event(app, "mt", token)))
        self.assertEqual(rpc.await_args.kwargs["media"]["_"], "inputMediaDocumentExternal")
        self.assertTrue(await flow.dispatch(Obj("mt", {"kind": "msg", "text": "Name", "chat_id": -77, "from_id": 3,
                                                       "msg_id": 43, "reply_to": {"reply_to_msg_id": 42}}, app)))
        self.assertEqual(rpc.await_args.args, ("messages.editMessage",))
        self.assertEqual(rpc.await_args.kwargs["id"], 42)
        self.assertEqual(rpc.await_args.kwargs["message"], "Name")

    async def test_replacement_is_removed_if_storage_write_fails(self):
        from goygram.ui import Flow, Photo, Screen

        class FailWrite(Store):
            broken = False

            async def set(self, key, value):
                if self.broken:
                    raise OSError("could not commit")
                await super().set(key, value)

        app = SimpleNamespace(via=lambda *args: "bot", bot_req=AsyncMock(return_value={"message_id": 42}),
                              send_msg=AsyncMock(return_value={"message_id": 43}), delete_msg=AsyncMock())
        store = FailWrite()
        flow = Flow(app, "rollback", {"photo": Screen("Photo", media=Photo("file_id")), "text": Screen("Text")},
                    storage=store)
        self.assertEqual(await flow.show(-77, 3, "photo"), 42)
        store.broken = True
        with self.assertRaisesRegex(OSError, "could not commit"):
            await flow.show(-77, 3, "text")
        app.delete_msg.assert_awaited_once_with(-77, 43, via="bot")
        self.assertEqual((await store.get((-77, 3))).data["message"], 42)

    async def test_two_flows_and_fsm_share_sqlite_without_crossing_records(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from goygram.storage import SQLiteStorage
        from goygram.ui import Flow, Screen

        app = SimpleNamespace(via=lambda *args: "bot", send_msg=AsyncMock(side_effect=[
            {"message_id": 42}, {"message_id": 43}, {"message_id": 44},
        ]), edit_msg=AsyncMock())
        screen = {"home": Screen("Home")}
        with TemporaryDirectory() as directory:
            storage = SQLiteStorage(Path(directory) / "shared.db")
            try:
                engine = FSMEngine(storage=storage)
                await engine.aset(-77, 3, Mode.MENU, {"value": "fsm"})
                alpha = Flow(app, "alpha", screen, storage=storage)
                beta = Flow(app, "beta", screen, storage=storage)
                self.assertEqual(await alpha.show(-77, 3, "home", data={"value": "alpha"}), 42)
                self.assertEqual(await beta.show(-77, 3, "home", data={"value": "beta"}), 43)
                self.assertEqual(await engine.aget_data(-77, 3), {"value": "fsm"})
                rebuilt = Flow(app, "alpha", screen, storage=storage)
                self.assertEqual(await rebuilt.show(-77, 3, "home"), 42)
                self.assertEqual((await rebuilt.storage.get((-77, 3))).data["data"], {"value": "alpha"})
                self.assertEqual((await beta.storage.get((-77, 3))).data["data"], {"value": "beta"})
                legacy = {"transport": "bot", "stack": ["home"], "data": {"value": "legacy"},
                          "revision": "k1u0MgIG7D8dHqMA", "message": 77, "text": "Home", "actions": []}
                await storage.set((-77, 4), StateItem("gg:alpha:", legacy, time() + 500))
                self.assertEqual(await beta.show(-77, 4, "home"), 44)
                self.assertEqual(await alpha.show(-77, 4, "home"), 77)
                self.assertEqual((await alpha.storage.get((-77, 4))).data["data"], {"value": "legacy"})
                self.assertIsNone(await storage.get((-77, 4)))
            finally:
                await storage.close()


class FlowConcurrentTests(IsolatedAsyncioTestCase):
    async def test_independent_sqlite_workers_claim_window_before_edit(self):
        import asyncio
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from goygram.storage import SQLiteStorage
        from goygram.ui import Flow, Screen

        ready = asyncio.Event()
        edits = asyncio.Event()
        release = asyncio.Event()
        renderers = 0

        async def render(data):
            nonlocal renderers
            renderers += 1
            if renderers == 2:
                ready.set()
            await asyncio.wait_for(ready.wait(), 2)
            return "Next"

        async def edit(*args, **kwargs):
            edits.set()
            await asyncio.wait_for(release.wait(), 2)

        app = SimpleNamespace(via=lambda *args: "bot", send_msg=AsyncMock(return_value={"message_id": 42}),
                              edit_msg=AsyncMock(side_effect=edit))
        screens = {"home": Screen("Home", links={"Next": "next"}), "next": Screen(render)}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "shared.db"
            one = SQLiteStorage(path)
            two = SQLiteStorage(path)
            try:
                first = Flow(app, "panels", screens, storage=one)
                second = Flow(app, "panels", screens, storage=two)
                await first.show(-77, 3, "home")
                token, = buttons(app.send_msg)
                first_edit = asyncio.create_task(first.dispatch(Event(app, "bot", token)))
                second_edit = asyncio.create_task(second.dispatch(Event(app, "bot", token)))
                await asyncio.wait_for(edits.wait(), 2)
                completed, _ = await asyncio.wait((first_edit, second_edit), timeout=2,
                                                 return_when=asyncio.FIRST_COMPLETED)
                self.assertEqual([task.result() for task in completed], [False])
                release.set()
                self.assertEqual(sorted(await asyncio.gather(first_edit, second_edit)), [False, True])
                app.edit_msg.assert_awaited_once()
                self.assertEqual((await second.storage.get((-77, 3))).data["stack"], ["home", "next"])
            finally:
                await one.close()
                await two.close()

    async def test_failed_claim_is_released_and_expired_claim_recovers(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from goygram.storage import SQLiteStorage
        from goygram.ui import Flow, Screen

        store_key = (-77, 3)
        app = SimpleNamespace(via=lambda *args: "bot", send_msg=AsyncMock(return_value={"message_id": 42}),
                              edit_msg=AsyncMock(side_effect=[RuntimeError("edit rejected"), None]))
        screens = {"home": Screen("Home", links={"Next": "next"}), "next": Screen("Next")}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "shared.db"
            one = SQLiteStorage(path)
            two = SQLiteStorage(path)
            try:
                first = Flow(app, "panels", screens, storage=one)
                second = Flow(app, "panels", screens, storage=two)
                await first.show(*store_key, "home")
                token, = buttons(app.send_msg)
                with self.assertRaisesRegex(RuntimeError, "edit rejected"):
                    await first.dispatch(Event(app, "bot", token))
                previous = await second.storage.get(store_key)
                self.assertEqual(previous.data["stack"], ["home"])
                await first.storage.set(store_key, StateItem(previous.state, {
                    "_claim": "lost-worker", "_deadline": time() - 5,
                    "_previous": {"data": previous.data, "expiry": previous.expiry},
                }, previous.expiry))
                self.assertTrue(await second.dispatch(Event(app, "bot", token)))
                self.assertFalse(await first.dispatch(Event(app, "bot", token)))
                self.assertEqual((await first.storage.get(store_key)).data["stack"], ["home", "next"])
            finally:
                await one.close()
                await two.close()

    async def test_history_is_bounded_and_corrupt_back_at_base_is_ignored(self):
        from goygram.ui import Back, Flow, Screen

        store = Store()
        app = SimpleNamespace(via=lambda *args: "bot", send_msg=AsyncMock(return_value={"message_id": 42}),
                              edit_msg=AsyncMock())
        screens = {name: Screen(name, (Back(),)) for name in ("root", "a", "b")}
        flow = Flow(app, "history", screens, storage=store)
        key = (-77, 3)
        await flow.show(*key, "root")
        for i in range(50):
            await flow.show(*key, "a" if i % 2 else "b")
        item = await store.get(key)
        self.assertEqual(len(item.data["stack"]), 32)
        self.assertEqual(item.data["stack"][0], "root")
        last, = buttons(app.edit_msg)
        self.assertTrue(await flow.dispatch(Event(app, "bot", last)))
        self.assertEqual(len((await store.get(key)).data["stack"]), 31)

        item = await store.get(key)
        token, = buttons(app.edit_msg)
        item.data["stack"] = ["stale-screen", "root"]
        self.assertFalse(await flow.dispatch(Event(app, "bot", token)))
        item.data["stack"] = []
        self.assertFalse(await flow.dispatch(Event(app, "bot", token)))
        self.assertEqual(await flow.show(*key, "root"), 42)
