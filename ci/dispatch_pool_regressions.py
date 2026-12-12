import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase

from goygram.core.bus import Bus
from goygram.core.disp import Disp


async def no_conversation(_):
    pass


def app_for(hooks):
    return SimpleNamespace(
        hook=hooks(), edit_hook=hooks(), update_hook=hooks(), cb_hook=hooks(),
        inline_hook=hooks(), poll_hook=hooks(), member_hook=hooks(),
        _conv_dispatch=no_conversation, _error_handlers=[],
    )


class HookSnapshots(TestCase):
    def test_every_mutator_keeps_a_ready_immutable_snapshot(self):
        from goygram.core.disp import HookList

        hooks = HookList([1, 2])
        before = hooks.snapshot
        self.assertIs(hooks.snapshot, before)
        self.assertEqual(before, (1, 2))

        def verify(expected):
            self.assertEqual(list(hooks), list(expected))
            self.assertEqual(hooks.snapshot, expected)
            self.assertIs(hooks.snapshot, hooks.snapshot)

        hooks.append(3)
        verify((1, 2, 3))
        self.assertEqual(before, (1, 2))
        hooks.insert(0, 4)
        verify((4, 1, 2, 3))
        hooks[1] = 5
        hooks[1:3] = [6, 7, 8]
        verify((4, 6, 7, 8, 3))
        del hooks[:1]
        hooks.extend([2])
        hooks += [1]
        verify((6, 7, 8, 3, 2, 1))
        self.assertEqual(hooks.pop(), 1)
        hooks.remove(8)
        hooks.reverse()
        verify((2, 3, 7, 6))
        hooks.sort()
        verify((2, 3, 6, 7))
        hooks *= 2
        verify((2, 3, 6, 7, 2, 3, 6, 7))
        hooks.clear()
        verify(())

    def test_partial_extend_cannot_leave_a_stale_snapshot(self):
        from goygram.core.disp import HookList

        def values():
            yield 3
            raise RuntimeError("partial update")

        hooks = HookList([1])
        with self.assertRaises(RuntimeError):
            hooks.extend(values())
        self.assertEqual(hooks.snapshot, (1, 3))


class DispatchPool(IsolatedAsyncioTestCase):
    async def test_independent_chats_progress_and_same_chat_is_fifo(self):
        from goygram.core.disp import HookList

        app = app_for(HookList)
        bus = Bus()
        disp = Disp(app, bus, workers=2, max_pending=8)
        entered = asyncio.Event()
        release = asyncio.Event()
        other_chat_finished = asyncio.Event()
        finished = asyncio.Event()
        observed = []

        async def handle(event):
            observed.append(("start", event.msg_id))
            if event.msg_id == 1:
                entered.set()
                await release.wait()
            if event.msg_id == 3:
                other_chat_finished.set()
            observed.append(("end", event.msg_id))
            if event.msg_id == 2:
                finished.set()

        app.hook.append(handle)
        consumer = asyncio.create_task(disp.consume())
        try:
            await bus.push("mt", {"kind": "msg", "chat_id": 42, "msg_id": 1})
            await bus.push("bot", {"kind": "msg", "chat_id": "42", "msg_id": 2})
            await bus.push("bot", {"kind": "msg", "chat_id": 43, "msg_id": 3})
            await asyncio.wait_for(entered.wait(), 1)
            await asyncio.wait_for(other_chat_finished.wait(), 1)
            self.assertNotIn(("start", 2), observed)
            release.set()
            await asyncio.wait_for(finished.wait(), 1)
            self.assertEqual(
                observed, [("start", 1), ("start", 3), ("end", 3), ("end", 1), ("start", 2), ("end", 2)]
            )
        finally:
            await disp.close()
            await asyncio.wait_for(consumer, 1)

    async def test_full_scheduler_stops_fetching_and_cancels_workers(self):
        bus = Bus()
        app = app_for(list)
        disp = Disp(app, bus, workers=2, max_pending=3)
        running = asyncio.Event()
        stopped = asyncio.Event()

        async def handle(_):
            running.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        app.hook.append(handle)
        for msg_id in range(9):
            await bus.push("bot", {"kind": "msg", "chat_id": 1, "msg_id": msg_id})
        consumer = asyncio.create_task(disp.consume())
        try:
            await asyncio.wait_for(running.wait(), 1)
            self.assertEqual(bus.q.qsize(), 6)
        finally:
            await disp.close()
            await asyncio.wait_for(consumer, 1)
        self.assertTrue(stopped.is_set())

    async def test_hook_mutations_apply_only_to_future_snapshots(self):
        from goygram.core.disp import HookList

        app = app_for(HookList)
        disp = Disp(app, Bus())
        seen = []

        async def replace(_):
            seen.append("replace")
            app.hook.clear()
            app.hook.append(replacement)

        async def previous(_):
            seen.append("previous")

        async def replacement(_):
            seen.append("replacement")

        app.hook.extend((replace, previous))
        for msg_id in range(2):
            await disp.one({"src": "bot", "data": {"kind": "msg", "chat_id": 42, "msg_id": msg_id}})
        self.assertEqual(seen, ["replace", "previous", "replacement"])

    async def test_raw_callback_and_message_share_one_known_chat_lane(self):
        app = app_for(list)
        bus = Bus()
        disp = Disp(app, bus, workers=3)
        entered = asyncio.Event()
        elsewhere = asyncio.Event()
        release = asyncio.Event()
        finished = asyncio.Event()
        observed = []

        async def handler(evt):
            seq = evt.raw["seq"]
            observed.append(seq)
            if seq == 1:
                entered.set()
                await release.wait()
            if seq == 5:
                elsewhere.set()
            if seq == 4:
                finished.set()

        async def on_update(evt):
            if evt.kind == "update":
                await handler(evt)

        app.update_hook.append(on_update)
        app.cb_hook.append(handler)
        app.hook.append(handler)
        try:
            for src, data in (
                ("bot", {"kind": "msg", "chat_id": 20, "msg_id": 11, "seq": 1}),
                ("mt", {"kind": "update", "chat_id": 20, "seq": 2}),
                ("bot", {"kind": "cb", "chat_id": 20, "query_id": "q1", "seq": 3}),
                ("mt", {"kind": "msg", "chat_id": "20", "msg_id": 12, "seq": 4}),
                ("bot", {"kind": "msg", "chat_id": 21, "msg_id": 11, "seq": 5}),
            ):
                await bus.push(src, data)
            consumer = asyncio.create_task(disp.consume())
            await asyncio.wait_for(entered.wait(), 1)
            await asyncio.wait_for(elsewhere.wait(), 1)
            self.assertEqual(observed, [1, 5])
            release.set()
            await asyncio.wait_for(finished.wait(), 1)
            self.assertEqual(observed, [1, 5, 2, 3, 4])
        finally:
            await disp.close()
            await asyncio.wait_for(consumer, 1)

    async def test_bounded_pool_stress_and_unattributed_lane(self):
        from collections import defaultdict
        from goygram.core.disp import HookList

        app = app_for(HookList)
        bus = Bus()
        disp = Disp(app, bus, workers=3, max_pending=11)
        active = set()
        observed = defaultdict(list)
        overlaps = []
        complete = asyncio.Event()

        async def handle(evt):
            chat = evt.chat_id
            self.assertNotIn(chat, active)
            active.add(chat)
            overlaps.append(len(active))
            await asyncio.sleep(0)
            active.remove(chat)
            observed[chat].append(evt.raw["seq"])
            if sum(map(len, observed.values())) == 300:
                complete.set()

        app.update_hook.append(handle)
        for seq in range(30):
            for chat in [None, *range(1, 10)]:
                await bus.push("bot", {"kind": "update", "chat_id": chat, "seq": seq})
        consumer = asyncio.create_task(disp.consume())
        try:
            await asyncio.wait_for(complete.wait(), 1)
            self.assertEqual(max(overlaps), 3)
            self.assertEqual(len(observed), 10)
            self.assertTrue(all(v == list(range(30)) for v in observed.values()))
        finally:
            await disp.close()
            await asyncio.wait_for(consumer, 1)

    async def test_close_called_from_handler_finishes_that_handler(self):
        bus = Bus()
        app = app_for(list)
        disp = Disp(app, bus, workers=2)
        entered = asyncio.Event()
        finished = asyncio.Event()
        cancelled = asyncio.Event()

        async def handler(evt):
            if evt.chat_id == 1:
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            else:
                await entered.wait()
                await disp.close()
                await asyncio.sleep(0)
                finished.set()

        app.hook.append(handler)
        for chat in (1, 2):
            await bus.push("bot", {"kind": "msg", "chat_id": chat, "msg_id": 1})
        await asyncio.wait_for(disp.consume(), 1)
        self.assertTrue(finished.is_set())
        self.assertTrue(cancelled.is_set())

    async def test_once_handler_only_runs_once_across_chat_workers(self):
        from goygram import GoyGram
        from goygram.core.disp import HookList

        app = GoyGram(bot_token="fixture:token")
        app.core.hook = HookList()
        disp = Disp(app.core, app.core.bus, workers=2)
        start = asyncio.Event()
        release = asyncio.Event()
        other_chat = asyncio.Event()
        hits = []

        @app.on_msg(once=True)
        async def once(evt):
            hits.append(evt.chat_id)
            start.set()
            await release.wait()

        @app.on_msg
        async def observe(evt):
            if evt.chat_id == 2:
                other_chat.set()

        consumer = asyncio.create_task(disp.consume())
        try:
            await app.core.bus.push("bot", {"kind": "msg", "chat_id": 1, "msg_id": 1})
            await asyncio.wait_for(start.wait(), 1)
            await app.core.bus.push("bot", {"kind": "msg", "chat_id": 2, "msg_id": 1})
            await asyncio.wait_for(other_chat.wait(), 1)
            self.assertEqual(hits, [1])
            self.assertEqual(len(app.core.hook.snapshot), 1)
        finally:
            release.set()
            await disp.close()
            await asyncio.wait_for(consumer, 1)
