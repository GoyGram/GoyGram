import asyncio
import time
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import IsolatedAsyncioTestCase

from goygram.core.fsm import FSMEngine, StateItem
from goygram.storage import SQLiteStorage


class FSMAtomicTests(IsolatedAsyncioTestCase):
    async def test_concurrent_aset_merges_disjoint_data_with_independent_connections(self):
        with TemporaryDirectory() as folder:
            file = Path(folder) / "state.db"
            async with SQLiteStorage(file) as left, SQLiteStorage(file) as right:
                one, two = FSMEngine(storage=left), FSMEngine(storage=right)
                await one.aset(1, 2, "initial", {"kept": 1})
                await asyncio.gather(
                    *(engine.aset(1, 2, "live", {str(n): n}, ttl=10)
                      for n, engine in enumerate([one, two] * 10))
                )
                item = await right.get((1, 2))
                self.assertEqual(item.state, "live")
                self.assertEqual(item.data, {"kept": 1, **{str(n): n for n in range(20)}})
                self.assertGreater(item.expiry - time.time(), 8)
                self.assertLessEqual(item.expiry - time.time(), 10)
                await right.set((1, 2), StateItem("expired", {"old": 1}, time.time() - 1))
                await one.aset(1, 2, "fresh", {"new": 2})
                self.assertEqual((await left.get((1, 2))).data, {"new": 2})

    def test_missing_clear_skips_snapshot_write(self):
        snapshots = []
        engine = FSMEngine(on_change=snapshots.append)
        engine.clear(1, 2)
        self.assertEqual(snapshots, [])
        engine.set(1, 2, "live")
        engine.clear(1, 2)
        engine.clear(1, 2)
        self.assertEqual(len(snapshots), 2)
        self.assertEqual(snapshots[-1], [])

    async def test_explicit_merge_is_the_only_state_write(self):
        from unittest.mock import AsyncMock

        class MergeStore:
            merge_state = AsyncMock()
            get = AsyncMock(side_effect=AssertionError("must write via merge_state"))
            set = AsyncMock(side_effect=AssertionError("must write via merge_state"))
            compare_and_swap = AsyncMock(side_effect=AssertionError("must write via merge_state"))

        storage = MergeStore()
        engine = FSMEngine(storage=storage, ttl=75)
        await engine.aset("1", "2", "new", {"added": 2})
        storage.merge_state.assert_awaited_once_with((1, 2), "new", {"added": 2}, 75)
        storage.get.assert_not_awaited()
        storage.set.assert_not_awaited()
        storage.compare_and_swap.assert_not_awaited()
