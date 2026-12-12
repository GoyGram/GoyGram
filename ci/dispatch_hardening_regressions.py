from base64 import urlsafe_b64encode
from struct import pack
from types import SimpleNamespace
from unittest import TestCase, mock

from goygram.core.bus import Bus
from goygram.core.disp import Disp, _chat_key
from goygram.transports.botapi import BotNet


class DispatchLaneTests(TestCase):
    def test_inline_queries_use_actor_and_never_collide_with_other_kinds(self):
        first = _chat_key({"data": {"kind": "inline", "from_id": "12", "query_id": 1}})
        second = _chat_key({"data": {"kind": "inline", "from_id": 12, "query_id": 2}})
        self.assertIsNotNone(first)
        self.assertEqual(first, second)
        self.assertNotEqual(first, _chat_key({"data": {"kind": "inline", "from_id": 13}}))
        self.assertNotEqual(first, _chat_key({"data": {"kind": "poll", "poll_id": "12"}}))
        self.assertNotEqual(first, _chat_key({"data": {"kind": "cb", "inline_message_id": "12"}}))
        self.assertNotEqual(first, _chat_key({"data": {"kind": "msg", "chat_id": "12"}}))
        self.assertIsNone(_chat_key({"data": {"kind": "inline", "query_id": 2}}))

    def test_poll_answers_use_the_poll_across_voters_and_transports(self):
        bot = BotNet("1:test", None, offset_path="/dev/null")
        answer = bot.norm({"update_id": 1, "poll_answer": {"poll_id": "42", "user": {"id": 6}, "option_ids": [0]}})
        state = bot.norm({"update_id": 2, "poll": {"id": "42"}})
        mt = {"kind": "update", "update_type": "updateMessagePollVote", "raw": {"poll_id": 42, "peer": {"_": "peerUser", "user_id": 10}}}
        key = _chat_key({"data": answer})
        self.assertIsNotNone(key)
        self.assertEqual(key, _chat_key({"data": state}))
        self.assertEqual(key, _chat_key({"data": mt}))
        self.assertNotEqual(key, _chat_key({"data": {"kind": "poll", "poll_id": "43"}}))

    def test_inline_callback_message_key_is_stable_across_encodings(self):
        id_data = {"_": "inputBotInlineMessageID64", "dc_id": 4, "owner_id": 555, "id": 12, "access_hash": 42}
        opaque = urlsafe_b64encode(pack("<iqiq", 4, 555, 12, 42)).decode().rstrip("=")
        bot = {"kind": "cb", "inline_message_id": opaque, "from_id": 13, "query_id": "b"}
        mt = {"kind": "cb", "update_type": "updateInlineBotCallbackQuery", "msg_id": id_data, "from_id": 16, "query_id": 9}
        key = _chat_key({"data": bot})
        self.assertIsNotNone(key)
        self.assertEqual(key, _chat_key({"data": mt}))
        self.assertNotEqual(key, _chat_key({"data": {**mt, "msg_id": {**id_data, "owner_id": 556}}}))
        self.assertEqual(_chat_key({"data": {**bot, "chat_id": "42"}}), _chat_key({"data": {"kind": "msg", "chat_id": 42}}))


class DedupBoundTests(TestCase):
    def test_capacity_evicts_the_oldest_live_key(self):
        with mock.patch("goygram.core.disp._SEEN_MAX_ENTRIES", 4, create=True):
            disp = Disp(SimpleNamespace(), Bus())
            for i in range(12):
                self.assertFalse(disp._is_duplicate({"kind": "msg", "msg_id": i, "chat_id": 1}))
                self.assertLessEqual(len(disp._seen), 4)
            self.assertTrue(disp._is_duplicate({"kind": "msg", "msg_id": 11, "chat_id": 1}))
            self.assertFalse(disp._is_duplicate({"kind": "msg", "msg_id": 0, "chat_id": 1}))

    def test_rollover_is_chunked_but_expired_unswept_key_is_admitted(self):
        with mock.patch("goygram.core.disp._SEEN_PRUNE_LIMIT", 3, create=True), mock.patch("goygram.core.disp._time.monotonic", return_value=1000) as clock:
            disp = Disp(SimpleNamespace(), Bus())
            for i in range(20):
                self.assertFalse(disp._is_duplicate({"kind": "msg", "msg_id": i, "chat_id": 1}))
            clock.return_value = 1299
            self.assertTrue(disp._is_duplicate({"kind": "msg", "msg_id": 19, "chat_id": 1}))
            clock.return_value = 1315
            late = {"kind": "msg", "msg_id": 19, "chat_id": 1}
            self.assertFalse(disp._is_duplicate(late))
            self.assertGreaterEqual(len(disp._seen), 17)
            self.assertTrue(disp._is_duplicate(late))
            for i in range(10):
                disp._is_duplicate({"kind": "msg", "msg_id": 50 + i, "chat_id": 1})
            self.assertEqual(len(disp._seen), 11)
