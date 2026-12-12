from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase, mock

from goygram.core.bus import Bus
from goygram.core.disp import Disp
from goygram.errors import StopPropagation
from goygram.transports.botapi import BotNet
from goygram.types.obj import Obj


class NormalizationTests(TestCase):
    def test_message_precedence_and_raw_dict_identity(self):
        bot = BotNet("1:test", None, offset_path="/dev/null")
        for key, kind in (("message", "msg"), ("edited_message", "edit"),
                          ("channel_post", "msg"), ("edited_channel_post", "edit")):
            update = {"update_id": 1, key: {"message_id": 2, "caption": "🦋", "text": None,
                                            "chat": {"id": 3}, "from": {"id": 4}}}
            expected = {"kind": kind, "src": "bot", "update_type": key, "upd_id": 1,
                        "msg_id": 2, "chat_id": 3, "from_id": 4, "text": "🦋", "raw": update}
            result = bot.norm(update)
            self.assertEqual(result, expected)
            self.assertIs(result["raw"], update)
        update = {"message": [], "edited_message": {}, "channel_post": {"message_id": 2}}
        result = bot.norm(update)
        self.assertEqual(result["update_type"], "edited_message")
        self.assertIsNone(result["msg_id"])
        update["poll"] = {}
        self.assertEqual(bot.norm(update)["kind"], "poll")
        update = {"update_id": 1, "shipping_query": {}, "another": {}}
        self.assertEqual(bot.norm(update), {"kind": "update", "src": "bot", "upd_id": 1,
            "update_type": "shipping_query", "raw": update})


class DispatchTests(IsolatedAsyncioTestCase):
    def make_disp(self):
        app = SimpleNamespace(
            update_hook=[], hook=[], edit_hook=[], poll_hook=[], cb_hook=[], inline_hook=[],
            member_hook=[], _conv_dispatch=mock.AsyncMock(), _error_handlers=[],
        )
        return Disp(app, Bus()), app

    async def test_specific_and_catch_all_share_an_ordered_event(self):
        disp, app = self.make_disp()
        data = {"kind": "msg", "chat_id": 3, "msg_id": 4, "text": "initial"}
        packet = {"src": "bot", "data": data}
        observed = []

        async def generic(obj):
            observed.append(("generic", obj))
            obj.match = "generic filter"
            obj.raw["text"] = "updated"
            packet["src"] = "new-specific-src"
            app.hook.append(specific)

        async def conversation(obj):
            self.assertIsNone(obj.match)
            observed.append(("conversation", obj))

        async def specific(obj):
            self.assertEqual(obj.text, "updated")
            self.assertEqual(obj.src, "new-specific-src")
            observed.append(("specific", obj))

        app.update_hook.append(generic)
        app._conv_dispatch = conversation
        await disp.one(packet)
        self.assertEqual([name for name, _ in observed], ["generic", "conversation", "specific"])
        self.assertIs(observed[0][1], observed[1][1])
        self.assertIs(observed[1][1], observed[2][1])
        self.assertIs(observed[2][1].raw, data)
        await disp.one(packet)
        self.assertEqual(len(observed), 3)

    async def test_stop_and_handler_failure_preserve_order_and_error_context(self):
        disp, app = self.make_disp()
        failed = ValueError("callback failure")
        seen = []

        async def failure(evt):
            seen.append(evt)
            raise failed

        async def stop(_):
            raise StopPropagation

        async def errors(evt, err):
            seen.append(evt)
            self.assertIs(err, failed)

        never = mock.AsyncMock()
        app.cb_hook.extend((failure, stop, never))
        app._error_handlers.append(errors)
        await disp.one({"src": "bot", "data": {"kind": "cb", "query_id": "1"}})
        self.assertIs(seen[0], seen[1])
        self.assertEqual((await disp.bus.fetch())["data"]["kind"], "err")
        never.assert_not_called()
        app.update_hook.append(stop)
        await disp.one({"src": "bot", "data": {"kind": "cb", "query_id": "2"}})
        self.assertEqual(len(seen), 2)
        app._conv_dispatch.assert_not_called()

    async def test_all_hook_routes_and_update_only(self):
        disp, app = self.make_disp()
        for kind, hook in (("edit","edit_hook"),("poll","poll_hook"),("cb","cb_hook"),
                           ("inline","inline_hook"),("member","member_hook"),("update","update_hook")):
            handler = mock.AsyncMock()
            getattr(app, hook).append(handler)
            await disp.one({"src": "bot", "data": {"kind": kind}})
            self.assertEqual(handler.await_args.args[0].kind, kind)
            handler.assert_awaited_once()

    async def test_no_wrapper_for_unused_hooks(self):
        disp, app = self.make_disp()
        hook = mock.AsyncMock()
        app.hook.append(hook)
        with mock.patch("goygram.core.disp.Obj", wraps=Obj) as wrapped:
            for kind in ("poll", "inline", "update", "future"):
                await disp.one({"src": "bot", "data": {"kind": kind}})
            wrapped.assert_not_called()
            await disp.one({"src": "bot", "data": {"kind": "msg", "chat_id": 2, "msg_id": 1}})
            wrapped.assert_called_once()
        hook.assert_awaited_once()
        self.assertIs(app._conv_dispatch.await_args.args[0], hook.await_args.args[0])


class ErrorAwaitablesTests(IsolatedAsyncioTestCase):
    async def test_custom_awaitable_error_handler_is_awaited(self):
        from asyncio import sleep

        error = ValueError("expected")
        seen = []

        class HandlerResult:
            def __await__(self):
                async def finish():
                    await sleep(0)
                    seen.append(error)

                return finish().__await__()

        app = SimpleNamespace(_error_handlers=[lambda event, err: HandlerResult()])
        disp = Disp(app, Bus())
        await disp._report_error(error, None)
        self.assertEqual(seen, [error])
