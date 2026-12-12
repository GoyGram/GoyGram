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

    async def test_optional_compare_and_swap_retries_against_current_state(self):
        class CASStorage:
            def __init__(self):
                self.item = StateItem("old", {"first": 1}, time.time() + 60)
                self.attempts = 0

            async def get(self, key):
                return self.item

            async def set(self, key, item):
                raise AssertionError("CAS must be used")

            async def compare_and_swap(self, key, expected, replacement):
                self.attempts += 1
                if self.attempts == 1:
                    self.item = StateItem("concurrent", {"first": 1, "other": 2}, time.time() + 60)
                if self.item is not expected:
                    return False
                self.item = replacement
                return True

        storage = CASStorage()
        engine = FSMEngine(storage=storage)
        await engine.aset(1, 2, "new", {"mine": 3})
        self.assertEqual(storage.attempts, 2)
        self.assertEqual(await engine.aget(1, 2), "new")
        self.assertEqual(await engine.aget_data(1, 2), {"first": 1, "other": 2, "mine": 3})
