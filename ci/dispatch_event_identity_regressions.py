import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock

from goygram.core.bus import Bus
from goygram.core.disp import Disp
from goygram.transports.botapi import BotNet


class EditDedupTests(TestCase):
    def setUp(self):
        self.disp = Disp(SimpleNamespace(), Bus())
        self.bot = BotNet("1:test", None, offset_path="/dev/null")

    def test_signed_numeric_and_opaque_identifiers_do_not_raise(self):
        self.assertFalse(self.disp._is_duplicate({"kind": "msg", "chat_id": "-0012", "msg_id": "+9"}))
        self.assertTrue(self.disp._is_duplicate({"kind": "msg", "chat_id": -12, "msg_id": 9}))
        self.assertFalse(self.disp._is_duplicate({"kind": "msg", "chat_id": "@example", "msg_id": "m-1"}))
        self.assertTrue(self.disp._is_duplicate({"kind": "msg", "chat_id": "@example", "msg_id": "m-1"}))
        self.assertFalse(self.disp._is_duplicate({"kind": "msg", "chat_id": "@example", "msg_id": "m-2"}))
        self.assertFalse(self.disp._is_duplicate({"kind": "cb", "query_id": 0, "upd_id": 8}))
        self.assertTrue(self.disp._is_duplicate({"kind": "cb", "query_id": "0", "upd_id": 9}))
        for field in ([], {}, True, None):
            self.assertFalse(self.disp._is_duplicate({"kind": "msg", "chat_id": field, "msg_id": 9}))

    def test_same_second_edits_distinguish_text_caption_and_canonical_markup(self):
        message = {"message_id": 7, "chat": {"id": -2}, "edit_date": 1780000000, "caption": "first"}
        def edit(**fields):
            return self.bot.norm({"edited_channel_post": {**message, **fields}})
        self.assertFalse(self.disp._is_duplicate(edit()))
        self.assertTrue(self.disp._is_duplicate(edit()))
        self.assertFalse(self.disp._is_duplicate(edit(caption="second")))
        self.assertFalse(self.disp._is_duplicate(edit(text="first", caption=None)))
        kb = {"inline_keyboard": [[{"text": "Next", "callback_data": "next"}]]}
        self.assertFalse(self.disp._is_duplicate(edit(reply_markup=kb)))
        same_kb = {"inline_keyboard": [[{"callback_data": "next", "text": "Next"}]]}
        self.assertTrue(self.disp._is_duplicate(edit(reply_markup=same_kb)))
        self.assertFalse(self.disp._is_duplicate(edit(reply_markup={"inline_keyboard": []})))

    def test_mtproto_edit_markup_with_bytes_and_nested_revision(self):
        body = {"message": "hello", "edit_date": 1780000000, "reply_markup": {
            "_": "replyInlineMarkup", "rows": [{"buttons": [{"text": "Go", "data": b"next"}]}],
        }}
        data = {"kind": "edit", "chat_id": -3, "msg_id": 12, "text": "hello", "raw_update": {"message": body}}
        self.assertFalse(self.disp._is_duplicate(data))
        self.assertTrue(self.disp._is_duplicate(data))
        body["reply_markup"]["rows"][0]["buttons"][0]["data"] = b"back"
        self.assertFalse(self.disp._is_duplicate(data))
        self.assertTrue(self.disp._is_duplicate(data))


class EventIdentityTests(IsolatedAsyncioTestCase):
    async def test_parallel_middleware_and_both_hook_families_share_context(self):
        seen = {}
        entered = asyncio.Event()
        release = asyncio.Event()
        async def generic(evt):
            seen[evt.msg_id].append(("generic", evt, evt.request_context))
            evt.hook_context = evt.msg_id + 10
            if evt.msg_id == 1:
                entered.set()
                await release.wait()
        async def handler(evt):
            seen[evt.msg_id].append(("message", evt, evt.hook_context))
        app = SimpleNamespace(
            update_hook=[generic], hook=[handler], _conv_dispatch=AsyncMock(), _error_handlers=[],
        )
        disp = Disp(app, Bus())

        @disp.middleware
        async def context(evt, next_):
            evt.request_context = ("request", evt.msg_id)
            seen[evt.msg_id] = [("middleware", evt, evt.request_context)]
            await next_()
            seen[evt.msg_id].append(("return", evt, evt.hook_context))

        def packet(msg_id):
            return {"src": "bot", "data": {"kind": "msg", "chat_id": -23, "msg_id": msg_id}}

        task = asyncio.create_task(disp.one(packet(1)))
        try:
            await asyncio.wait_for(entered.wait(), timeout=1)
            await asyncio.wait_for(disp.one(packet(2)), timeout=1)
        finally:
            release.set()
            await task
        for msg_id, entries in seen.items():
            self.assertEqual([name for name, _, _ in entries], ["middleware", "generic", "message", "return"])
            first = entries[0][1]
            self.assertTrue(all(event is first for _, event, _ in entries))
            self.assertEqual([value for _, _, value in entries], [("request", msg_id)] * 2 + [msg_id + 10] * 2)
        self.assertIsNot(seen[1][0][1], seen[2][0][1])
        self.assertEqual([call.args[0] for call in app._conv_dispatch.await_args_list], [seen[2][0][1], seen[1][0][1]])
