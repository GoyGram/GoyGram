from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from goygram import filters
from goygram.core.bus import Bus
from goygram.core.disp import Disp, _chat_key
from goygram.transports.botapi import BotNet
from goygram.types.obj import Obj


USER = {"id": 23, "is_bot": False, "first_name": "Alex"}
CHAT = {"id": -1000000000042, "type": "supergroup", "title": "Example group"}


class BotUpdateRegressions(IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = BotNet("1:test", None, offset_path="/dev/null")
        self.app = SimpleNamespace(
            update_hook=[AsyncMock()], hook=[AsyncMock()], poll_hook=[AsyncMock()], member_hook=[AsyncMock()],
            _conv_dispatch=AsyncMock(), _error_handlers=[],
        )
        self.disp = Disp(self.app, Bus())

    async def dispatch(self, name, payload):
        envelope = {"update_id": 31, name: payload}
        data = self.bot.norm(envelope)
        self.assertIs(data["raw"], envelope)
        self.assertEqual(data["upd_id"], 31)
        packet = {"src": "bot", "data": data}
        await self.disp.one(packet)
        event = self.app.update_hook[0].await_args.args[0]
        self.assertIsInstance(event, Obj)
        self.assertEqual(event.update_type, name)
        return event, packet

    async def test_user_poll_vote_uses_poll_hook_and_existing_filters(self):
        event, packet = await self.dispatch("poll_answer", {"poll_id": "167926335", "user": USER, "option_ids": [0, 2]})
        self.assertEqual((event.kind, event.id, event.from_id, event.user_id, event.chat_id),
                         ("poll", "167926335", 23, 23, None))
        self.assertEqual(_chat_key(packet), ("poll", "167926335"))
        self.app.poll_hook[0].assert_awaited_once()
        self.assertTrue(filters.poll_answer(event))
        self.assertTrue(filters.poll_option(0)(event))
        self.assertFalse(filters.poll_open(event))
        self.assertFalse(filters.poll_closed(event))
        self.assertTrue(filters.poll_answered_by(23)(event))
        self.app.hook[0].assert_not_called()

    async def test_anonymous_vote_keeps_voter_chat_separate_and_empty_options(self):
        event, packet = await self.dispatch("poll_answer", {"poll_id": "167926335", "voter_chat": CHAT, "option_ids": []})
        self.assertIsNone(event.chat_id)
        self.assertIsNone(event.from_id)
        self.assertEqual(event.get("voter_chat_id"), CHAT["id"])
        self.assertEqual(event.get("option_ids"), [])
        self.assertEqual(_chat_key(packet), ("poll", "167926335"))
        self.assertTrue(filters.poll_answer(event))
        self.assertFalse(filters.poll_answered_by(23)(event))

    async def test_join_request_does_not_invent_member_status(self):
        event, packet = await self.dispatch("chat_join_request", {
            "chat": CHAT, "from": USER, "date": 1765000000, "user_chat_id": 222, "bio": "Hello",
        })
        self.assertEqual((event.kind, event.chat_id, event.from_id, event.user_id), ("member", CHAT["id"], 23, 23))
        self.assertEqual((event.old, event.new), (None, None))
        self.assertEqual((event.get("user_chat_id"), event.get("bio"), event.chat_type), (222, "Hello", "supergroup"))
        self.assertEqual(_chat_key(packet), CHAT["id"])
        self.app.member_hook[0].assert_awaited_once()
        self.app.hook[0].assert_not_called()

    async def test_payment_queries_keep_query_id_actor_and_specific_fields(self):
        cases = (
            ("pre_checkout_query", {"currency": "USD", "total_amount": 1999}),
            ("shipping_query", {"shipping_address": {
                "country_code": "US", "state": "CA", "city": "Example", "street_line1": "Example Lane",
                "street_line2": "", "post_code": "00000",
            }}),
        )
        for name, fields in cases:
            event, _ = await self.dispatch(name, {"id": "query-1", "from": USER, "invoice_payload": "order-7", **fields})
            self.assertEqual((event.kind, event.id, event.from_id, event.chat_id), ("update", "query-1", 23, None))
            self.assertEqual(event.get("invoice_payload"), "order-7")
            for field, value in fields.items():
                self.assertEqual(event.get(field), value)
        self.app.poll_hook[0].assert_not_called()
        self.app.member_hook[0].assert_not_called()
        self.app.hook[0].assert_not_called()

    async def test_reaction_removal_and_anonymous_counts_remain_update_events(self):
        heart = {"type": "emoji", "emoji": "❤"}
        event, packet = await self.dispatch("message_reaction", {
            "chat": CHAT, "message_id": 10, "user": USER, "date": 1765000000,
            "old_reaction": [heart], "new_reaction": [],
        })
        self.assertEqual((event.kind, event.chat_id, event.msg_id, event.from_id), ("update", CHAT["id"], 10, 23))
        self.assertEqual(_chat_key(packet), CHAT["id"])
        self.assertEqual(event.get("old_reaction"), [heart])
        self.assertEqual(event.get("reactions"), [])
        self.assertTrue(filters.reaction(event))
        actor, _ = await self.dispatch("message_reaction", {
            "chat": CHAT, "message_id": 10, "actor_chat": CHAT, "date": 1765000001,
            "old_reaction": [], "new_reaction": [heart],
        })
        self.assertEqual(actor.get("actor_chat_id"), CHAT["id"])
        self.assertIsNone(actor.from_id)
        counts = [{"type": heart, "total_count": 5}]
        count, _ = await self.dispatch("message_reaction_count", {
            "chat": CHAT, "message_id": 10, "date": 1765000030, "reactions": counts,
        })
        self.assertEqual(count.get("reactions"), counts)
        self.assertTrue(filters.reaction(count))
        self.app.hook[0].assert_not_called()

    def test_normalization_keeps_priority_and_raw_envelope(self):
        inline = {"id": "inline-query", "from": USER, "query": "", "offset": ""}
        chosen = {"result_id": "chosen", "from": USER, "inline_message_id": "inline-id"}
        envelope = {"update_id": 7, "chosen_inline_result": chosen, "inline_query": inline}
        normalized = self.bot.norm(upd=envelope)
        self.assertIs(normalized["raw"], envelope)
        self.assertEqual((normalized["kind"], normalized["query_id"], normalized["query"]), ("inline", "inline-query", ""))
        plain = self.bot.norm({"update_id": 8, "chosen_inline_result": chosen})
        self.assertEqual((plain["kind"], plain["result_id"], plain["inline_message_id"]), ("update", "chosen", "inline-id"))
