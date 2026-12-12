import asyncio
from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase, mock

from goygram import GoyGram, filters
from goygram.filters import _rate
from goygram.types.obj import Obj
from goygram.storage import SQLiteStorage


def event(app=None, **raw):
    return Obj("bot", {"kind": "msg", "chat_id": 1, "from_id": 2, **raw}, app)


class SyncWrappers(TestCase):
    def test_plain_predicate_call_order_and_counters(self):
        seen = []

        def predicate(item):
            seen.append(item.text)
            return item.text == "yes"

        for wrapped, expected, calls in (
            (filters.once(predicate), [False, True, False, False], ["no", "yes"]),
            (
                filters.limit(2, predicate),
                [False, True, True, False],
                ["no", "yes", "yes"],
            ),
            (
                filters.every_n(2, predicate),
                [False, False, True, False],
                ["no", "yes", "yes", "yes"],
            ),
        ):
            seen.clear()
            self.assertFalse(wrapped.requires_async)
            self.assertEqual(
                [wrapped(event(text=t)) for t in ("no", "yes", "yes", "yes")], expected
            )
            self.assertEqual(seen, calls)

    def test_rate_maps_fail_closed_at_cap_and_age_in_bounded_steps(self):
        with (
            mock.patch.object(_rate, "_MAX_RATE_KEYS", 4),
            mock.patch.object(_rate, "_RATE_PRUNE_LIMIT", 2),
            mock.patch.object(_rate._time, "monotonic", return_value=50) as clock,
        ):
            slow = filters.cooldown(10)
            pace = filters.throttled(2, 10)
            for wrapper, name in ((slow, "_last"), (pace, "_win")):
                calls = getattr(wrapper, name)
                self.assertTrue(all(wrapper(event(chat_id=i)) for i in range(1, 5)))
                self.assertFalse(wrapper(event(chat_id=5)))
                self.assertEqual(len(calls), 4)
                clock.return_value = 61
                self.assertTrue(wrapper(event(chat_id=6)))
                self.assertEqual(len(calls), 3)
                self.assertTrue(wrapper(event(chat_id=7)))
                self.assertEqual(len(calls), 2)
                clock.return_value = 50
            self.assertTrue(
                all(isinstance(bucket[1], deque) for bucket in pace._win.values())
            )

    def test_failed_inner_does_not_allocate_throttle_buckets(self):
        gate = filters.throttled(3, 10, filters.none_filter)
        self.assertTrue(all(not gate(event(chat_id=i)) for i in range(50)))
        self.assertFalse(gate._win)


class AsyncWrappers(IsolatedAsyncioTestCase):
    async def test_state_wrappers_use_real_async_storage(self):
        with TemporaryDirectory() as path:
            app = GoyGram(
                "fixture:token", fsm_storage=SQLiteStorage(Path(path) / "g.db")
            )
            state = filters.state("ready")
            variants = [
                (filters.once(state), [True, False, False]),
                (filters.limit(2, state), [True, True, False]),
                (filters.every_n(2, state), [False, True, False]),
                (filters.cooldown(60, state), [True, False, False]),
                (filters.throttled(2, 60, state), [True, True, False]),
                (filters.filter_data(data=state, text=""), [True, True, True]),
            ]
            for wrapper, _ in variants:
                self.assertTrue(wrapper.requires_async)
                self.assertFalse(await wrapper.matches(event(app.core, data=0)))
            await app.fsm.aset(1, 2, "ready")
            for wrapper, expected in variants:
                self.assertEqual(
                    [await wrapper.matches(event(app.core, data=0)) for _ in expected],
                    expected,
                )

    async def test_real_dispatch_keeps_wrapper_order_and_falsy_data(self):
        with TemporaryDirectory() as path:
            app = GoyGram(
                "fixture:token", fsm_storage=SQLiteStorage(Path(path) / "g.db")
            )
            await app.fsm.aset(1, 2, "ready")
            seen = []

            @app.on_msg(
                filt=filters.limit(2, filters.state("ready"))
                & filters.filter_data(data=0, text="")
            )
            async def record(item):
                seen.append(item.msg_id)

            for msg_id, data in enumerate((0, 0, 1, 0), 10):
                await app.core.disp.one(
                    {"src": "bot", "data": event(data=data, msg_id=msg_id, text="").raw}
                )
            self.assertEqual(seen, [10, 11])

    async def test_concurrent_successful_checks_cannot_exceed_gates(self):
        for factory, expected in (
            (lambda f: filters.once(f), 1),
            (lambda f: filters.limit(2, f), 2),
            (lambda f: filters.every_n(3, f), 2),
            (lambda f: filters.cooldown(60, f), 1),
            (lambda f: filters.throttled(2, 60, f), 2),
        ):
            release = asyncio.Event()
            all_entered = asyncio.Event()
            entered = 0

            async def check(_):
                nonlocal entered
                entered += 1
                if entered == 8:
                    all_entered.set()
                await release.wait()
                return True

            gate = factory(filters.Filter(lambda _: False, _async_fn=check))
            tasks = [asyncio.create_task(gate.matches(event())) for _ in range(8)]
            try:
                await asyncio.wait_for(all_entered.wait(), 0.5)
            finally:
                release.set()
                results = await asyncio.gather(*tasks)
            self.assertEqual(sum(results), expected)

    async def test_filter_data_compares_literal_first_without_consuming_inner(self):
        seen = []

        async def check(item):
            seen.append(item.data)
            return True

        wrapper = filters.filter_data(
            text="",
            data=filters.Filter(lambda _: False, _async_fn=check),
            reply_to_msg_id=None,
        )
        self.assertFalse(await wrapper.matches(event(text="skip", data=0)))
        self.assertTrue(await wrapper.matches(event(text="", data=False)))
        self.assertTrue(await wrapper.matches(event(text="", data="")))
        self.assertEqual(seen, [False, ""])
