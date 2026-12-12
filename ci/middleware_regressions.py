import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

from goygram.core.bus import Bus
from goygram.core.disp import Disp
from goygram.errors import StopPropagation


class MiddlewareTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.seen = []
        self.app = SimpleNamespace(
            update_hook=[self.raw], hook=[self.typed], edit_hook=[self.typed],
            poll_hook=[self.typed], cb_hook=[self.typed], inline_hook=[self.typed],
            member_hook=[self.typed], _conv_dispatch=self.conversation,
            _error_handlers=[self.error],
        )
        self.disp = Disp(self.app, Bus())

    async def raw(self, evt):
        self.seen.append(("raw", evt.kind, evt.src, evt.text))

    async def typed(self, evt):
        self.seen.append(("typed", evt.kind, evt.src, evt.text))

    async def conversation(self, evt):
        self.seen.append(("conversation", evt.kind, evt.src, evt.text))

    async def error(self, evt, exc):
        self.seen.append(("error", evt, exc))

    async def test_order_around_all_routes(self):
        async def outer(evt, next_):
            self.seen.append(("outer", evt.kind))
            evt.raw["text"] = "updated"
            await next_()
            self.seen.append(("outer done", evt.kind))

        async def inner(evt, next_):
            self.seen.append(("inner", evt.kind, evt.text))
            await next_()
            self.seen.append(("inner done", evt.kind))

        self.assertIs(self.disp.middleware(outer), outer)
        self.disp.middleware(inner)
        for src in ("bot", "mt"):
            for kind in ("msg", "edit", "poll", "cb", "inline", "member", "update"):
                with self.subTest(src=src, kind=kind):
                    self.seen.clear()
                    await self.disp.one({"src": src, "data": {"kind": kind}})
                    expected = [
                        ("outer", kind), ("inner", kind, "updated"),
                        ("raw", kind, src, "updated"),
                    ]
                    if kind == "msg":
                        expected.append(("conversation", kind, src, "updated"))
                    if kind != "update":
                        expected.append(("typed", kind, src, "updated"))
                    expected.extend([("inner done", kind), ("outer done", kind)])
                    self.assertEqual(self.seen, expected)

    async def test_short_circuit_and_stop_are_not_errors(self):
        @self.disp.middleware
        async def deny(evt, next_):
            self.seen.append(evt.kind)
            if evt.kind == "cb":
                raise StopPropagation

        for kind in ("msg", "cb"):
            await self.disp.one({"src": "bot", "data": {"kind": kind}})
        self.assertEqual(self.seen, ["msg", "cb"])
        self.assertTrue(self.disp.bus.q.empty())

    async def test_middleware_error_reaches_error_hook_with_original_update(self):
        failure = ValueError("middleware failure")
        observed = []

        @self.disp.middleware
        async def broken(evt, next_):
            observed.append(evt)
            raise failure

        await self.disp.one({"src": "mt", "data": {"kind": "poll"}})
        self.assertEqual(self.seen, [("error", observed[0], failure)])
        self.assertEqual((await self.disp.bus.fetch())["data"]["kind"], "err")

    async def test_filtered_packets_and_duplicates_do_not_enter_middleware(self):
        @self.disp.middleware
        async def count(evt, next_):
            self.seen.append(evt.kind)

        await self.disp.one({"src": "bot", "data": "invalid"})
        await self.disp.one({"src": "sys", "data": {"kind": "err"}})
        pkt = {"src": "bot", "data": {"kind": "msg", "chat_id": 1, "msg_id": 1}}
        await self.disp.one(pkt)
        await self.disp.one(pkt)
        self.assertEqual(self.seen, ["msg"])

    async def test_cancellation_and_second_continuation(self):
        @self.disp.middleware
        async def edge(evt, next_):
            if evt.kind == "msg":
                raise asyncio.CancelledError
            await next_()
            await next_()

        with self.assertRaises(asyncio.CancelledError):
            await self.disp.one({"src": "bot", "data": {"kind": "msg"}})
        self.assertEqual(self.seen, [])
        await self.disp.one({"src": "bot", "data": {"kind": "cb"}})
        self.assertEqual([item[0] for item in self.seen], ["raw", "typed", "error"])
        self.assertIsInstance(self.seen[-1][2], RuntimeError)

    async def test_registered_layers_are_snapshotted_per_event(self):
        async def late(evt, next_):
            self.seen.append("late")
            await next_()

        @self.disp.middleware
        async def register(evt, next_):
            self.disp.middleware(late)
            await next_()

        await self.disp.one({"src": "bot", "data": {"kind": "update"}})
        self.assertEqual([entry[0] for entry in self.seen], ["raw"])
        self.seen.clear()
        await self.disp.one({"src": "bot", "data": {"kind": "update"}})
        self.assertEqual(self.seen[0], "late")

    async def test_registration_is_local_to_dispatcher(self):
        plain = Disp(self.app, Bus())

        @self.disp.middleware
        async def deny(evt, next_):
            self.seen.append(("deny", evt.kind))

        await plain.one({"src": "bot", "data": {"kind": "update"}})
        await self.disp.one({"src": "bot", "data": {"kind": "update"}})
        self.assertIs(plain.one.__func__, Disp.one)
        self.assertEqual(self.seen, [("raw", "update", "bot", ""), ("deny", "update")])

    async def test_parallel_duplicate_during_middleware_is_admitted_once(self):
        entered = asyncio.Event()
        release = asyncio.Event()

        @self.disp.middleware
        async def block(evt, next_):
            self.seen.append(("middleware", evt.kind))
            entered.set()
            await release.wait()
            await next_()

        data = {"kind": "cb", "query_id": "one"}
        pkt = {"src": "bot", "data": data}
        first = asyncio.create_task(self.disp.one(pkt))
        try:
            await asyncio.wait_for(entered.wait(), timeout=1)
            await asyncio.wait_for(self.disp.one(pkt), timeout=1)
        finally:
            release.set()
            await first

        self.assertEqual([entry[0] for entry in self.seen], ["middleware", "raw", "typed"])
