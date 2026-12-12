import asyncio
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from time import time
from types import SimpleNamespace
from unittest.mock import patch

from goygram import GoyGram, filters
from goygram.core.fsm import FSMEngine, StateItem
from goygram.storage import SQLiteStorage
from goygram.types.obj import Obj


class CountingStorage(SQLiteStorage):
    def __init__(self, path):
        super().__init__(path)
        self.reads = 0

    async def get(self, key):
        self.reads += 1
        return await super().get(key)


def packet(msg_id):
    return {"src": "bot", "data": {"kind": "msg", "msg_id": msg_id, "chat_id": 7, "from_id": 8, "text": "hello"}}


class StateCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_thirty_handlers_make_one_storage_read_per_update(self):
        with TemporaryDirectory() as path:
            store = CountingStorage(Path(path) / "state.db")
            app = GoyGram(bot_token="fixture:token", fsm_storage=store)
            await app.fsm.aset(7, 8, "ready")
            matched = []

            async def handle(event):
                matched.append(event.msg_id)

            for _ in range(30):
                app.on_msg(handle, filt=filters.state("ready"))

            store.reads = 0
            await app.core.disp.one(packet(1))
            self.assertEqual(store.reads, 1)
            self.assertEqual(matched, [1] * 30)
            await app.core.disp.one(packet(2))
            self.assertEqual(store.reads, 2)
            self.assertEqual(matched, [1] * 30 + [2] * 30)

    async def test_state_changes_visible_to_later_handlers(self):
        with TemporaryDirectory() as path:
            store = CountingStorage(Path(path) / "state.db")
            app = GoyGram(bot_token="fixture:token", fsm_storage=store)
            await app.fsm.aset(7, 8, "ready")
            matched = []

            @app.on_msg(filt=filters.state("ready"))
            async def transition(event):
                await app.fsm.aset(7, 8, "next")

            @app.on_msg(filt=filters.state("next"))
            async def clear(event):
                matched.append("next")
                await app.fsm.aclear(7, 8)

            @app.on_msg(filt=~filters.state("next"))
            async def after(event):
                matched.append("empty")

            @app.on_msg(filt=~filters.state("ready"))
            async def read_empty_again(event):
                matched.append("empty again")

            store.reads = 0
            await app.core.disp.one(packet(1))
            self.assertEqual(matched, ["next", "empty", "empty again"])
            self.assertEqual(store.reads, 4)

    async def test_current_event_misses_and_concurrent_reads_share_cache(self):
        with TemporaryDirectory() as path:
            store = CountingStorage(Path(path) / "state.db")
            app = SimpleNamespace(fsm=FSMEngine(storage=store))
            event = Obj("bot", packet(1)["data"], app)
            outcomes = await asyncio.gather(*(filters.state("ready").matches(event) for _ in range(8)))
            self.assertEqual(outcomes, [False] * 8)
            self.assertEqual(store.reads, 1)
            await app.fsm.aset(7, 8, "ready")
            self.assertTrue(await filters.state("ready").matches(event))
            self.assertEqual(store.reads, 3)

    async def test_expired_cached_state_is_not_matched(self):
        with TemporaryDirectory() as path:
            store = CountingStorage(Path(path) / "state.db")
            app = SimpleNamespace(fsm=FSMEngine(storage=store))
            event = Obj("bot", packet(1)["data"], app)
            expires = time() + 10
            await store.set((7, 8), StateItem("ready", expiry=expires))
            self.assertTrue(await filters.state("ready").matches(event))
            with patch("goygram.core.fsm.time.time", return_value=expires + 1):
                self.assertFalse(await filters.state("ready").matches(event))
            self.assertEqual(store.reads, 1)

    async def test_event_scope_shares_different_wrappers_but_not_next_dispatch(self):
        with TemporaryDirectory() as path:
            store = CountingStorage(Path(path) / "state.db")
            app = SimpleNamespace(fsm=FSMEngine(storage=store))
            raw = packet(1)["data"]
            await store.set((7, 8), StateItem("ready", expiry=time() + 60))
            match = filters.state("ready")
            with app.fsm.event_scope(raw):
                self.assertTrue(await match.matches(Obj("bot", raw, app)))
                with app.fsm.event_scope(raw):
                    self.assertTrue(await match.matches(Obj("bot", raw, app)))
                await app.fsm.aclear(9, 8)
                self.assertTrue(await match.matches(Obj("bot", raw, app)))
            self.assertEqual(store.reads, 1)

            await store.clear((7, 8))
            with app.fsm.event_scope(raw):
                self.assertFalse(await match.matches(Obj("bot", raw, app)))
            self.assertEqual(store.reads, 2)

    async def test_inflight_read_does_not_restore_state_cleared_during_read(self):
        class PausedRead(CountingStorage):
            def __init__(self, path):
                super().__init__(path)
                self.started = asyncio.Event()
                self.finished = asyncio.Event()

            async def get(self, key):
                value = await super().get(key)
                if self.reads == 1:
                    self.started.set()
                    await self.finished.wait()
                return value

        with TemporaryDirectory() as path:
            store = PausedRead(Path(path) / "state.db")
            app = SimpleNamespace(fsm=FSMEngine(storage=store))
            await store.set((7, 8), StateItem("ready", expiry=time() + 60))
            event = Obj("bot", packet(1)["data"], app)
            reading = asyncio.create_task(filters.state("ready").matches(event))
            await asyncio.wait_for(store.started.wait(), timeout=5)
            await app.fsm.aclear(7, 8)
            store.finished.set()
            self.assertFalse(await reading)
            self.assertEqual(store.reads, 2)
