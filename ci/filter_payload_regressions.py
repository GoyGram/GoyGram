import unittest
from unittest.mock import patch

from goygram import filters as f
from goygram.filters import _rate
from goygram.types.obj import Obj


class FilterPayloadRegressions(unittest.TestCase):
    def event(self, **fields):
        return Obj("bot", {"kind": "msg", **fields}, None)

    def test_every_n_validates_at_construction(self):
        for value in (0, -1, 1.5, True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                f.every_n(value)
        on_2 = f.every_n(2)
        self.assertEqual([on_2(self.event()) for _ in range(5)], [False, True, False, True, False])

    def test_in_chat_accepts_decimal_ids_and_rejects_malformed_event_values(self):
        signed = f.in_chat("+٤٢", "-３９", "@group")
        self.assertTrue(signed(self.event(chat_id="42")))
        self.assertTrue(signed(self.event(chat_id=-39)))
        self.assertTrue(signed(self.event(chat_id="@group")))
        self.assertFalse(signed(self.event(chat_id=[])))
        self.assertFalse(f.in_chat("²", "--33")(self.event(chat_id=33)))

    def test_non_string_magic_values_never_throw(self):
        event = self.event(payload=4321)
        for filt in (f.F.payload.startswith("4"), f.F.payload.endswith("1"), f.F.payload.matches("4"), f.F.payload.contains("4")):
            self.assertFalse(filt(event))
        self.assertTrue(f.F.payload.contains("a")(self.event(payload=["a"])))
        self.assertTrue(f.F.payload.startswith("4")(self.event(payload="4321")))

    def test_malformed_numeric_payloads_do_not_raise_or_match(self):
        event = self.event(views="oops", forwards=[], video={"duration": "bad", "file_size": {}, "width": "bad", "height": None},
                           edit_date="bad", date=5, entities=[{"type": "hashtag", "offset": {}, "length": 2}])
        for filt in (f.views(0), f.forwards(0), f.edited_recently(), f.hashtag("ab"), f.media_width(), f.media_height()):
            self.assertFalse(filt(event))
        self.assertEqual(f.media_bytes(event), 0)
        self.assertFalse(f.views(4)(self.event(views=3)))
        self.assertTrue(f.views(4)(self.event(views="4")))
        self.assertFalse(f.arg_int(-2)(self.event(args="1")))
        self.assertFalse(f.arg_float(-2)(self.event(args="1")))

    def test_rate_cache_does_not_evict_active_protection_when_full(self):
        for limit in (lambda: f.throttled(1, 10), lambda: f.cooldown(10)):
            with self.subTest(limit=limit), patch.object(_rate, "_MAX_RATE_KEYS", 2), patch.object(_rate._time, "monotonic", return_value=0.0) as clock:
                filt = limit()
                self.assertTrue(filt(self.event(chat_id=1)))
                self.assertTrue(filt(self.event(chat_id=2)))
                for i in range(3, 9):
                    self.assertFalse(filt(self.event(chat_id=i)))
                    self.assertFalse(filt(self.event(chat_id=1)))
                clock.return_value = 11.0
                self.assertTrue(filt(self.event(chat_id=3)))
                self.assertFalse(filt(self.event(chat_id=3)))

    def test_rate_capacity_can_evict_oldest_only_when_opted_in(self):
        for make in (lambda **kw: f.throttled(1, 10, **kw), lambda **kw: f.cooldown(10, **kw)):
            with self.subTest(make=make), patch.object(_rate, "_MAX_RATE_KEYS", 2), patch.object(_rate._time, "monotonic", return_value=0.0):
                with self.assertRaises(ValueError):
                    make(overflow="random")
                rate = make(overflow="evict", inner=lambda event: event.chat_id != 4)
                self.assertTrue(rate(self.event(chat_id=1)))
                self.assertTrue(rate(self.event(chat_id=2)))
                self.assertFalse(rate(self.event(chat_id=4)))
                self.assertFalse(rate(self.event(chat_id=1)))
                self.assertTrue(rate(self.event(chat_id=3)))
                self.assertFalse(rate(self.event(chat_id=2)))
                self.assertTrue(rate(self.event(chat_id=1)))
                self.assertFalse(rate(self.event(chat_id=1)))
