import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import time
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from goygram.core.fsm import StateItem
from goygram.storage import SQLiteStorage, _encode


class SQLiteStorageTests(IsolatedAsyncioTestCase):
    async def test_one_connection_for_namespaces_and_legacy_rows(self):
        with TemporaryDirectory() as path:
            file = Path(path) / "state.db"
            with closing(sqlite3.connect(file)) as conn, conn:
                conn.executescript("""
                    CREATE TABLE states (
                        chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL, state TEXT NOT NULL,
                        data TEXT NOT NULL, expiry REAL NOT NULL, PRIMARY KEY (chat_id, user_id)
                    ) WITHOUT ROWID;
                """)
                conn.execute("INSERT INTO states VALUES(1,2,'legacy','{}',?)", (time() + 60,))

            with patch("goygram.storage.sqlite3.connect", wraps=sqlite3.connect) as connect:
                async with SQLiteStorage(file) as storage:
                    left = storage.namespace("flow:left")
                    right = storage.namespace("flow:right")
                    key = (1, 2)
                    await asyncio.gather(
                        left.set(key, StateItem("first", {"count": 1}, time() + 60)),
                        right.set(key, StateItem("second", {"count": 2}, time() + 60)),
                    )
                    self.assertEqual((await storage.get(key)).state, "legacy")
                    self.assertEqual((await left.get(key)).state, "first")
                    self.assertEqual((await right.get(key)).state, "second")
                    await left.clear(key)
                    self.assertIsNone(await left.get(key))
                    self.assertEqual((await right.get(key)).data, {"count": 2})
                    self.assertEqual(connect.call_count, 1)

                async with storage:
                    self.assertEqual((await right.get(key)).state, "second")
                    self.assertEqual(connect.call_count, 2)

    async def test_automatic_expiry_removes_rows_in_all_namespaces(self):
        with TemporaryDirectory() as path:
            file = Path(path) / "state.db"
            async with SQLiteStorage(file, cleanup_interval=2) as storage:
                other = storage.namespace("flow:other")
                key = (1, 2)
                wall = time()
                with patch("goygram.storage._clock", return_value=100):
                    await storage.set(key, StateItem("old", expiry=wall - 10))
                    await other.set(key, StateItem("old", expiry=wall - 10))
                    await other.set((1, 3), StateItem("live", expiry=wall + 60))
                with patch("goygram.storage._clock", return_value=103):
                    self.assertIsNone(await other.get(key))
                    self.assertEqual((await other.get((1, 3))).state, "live")
                with closing(sqlite3.connect(file)) as conn, conn:
                    self.assertEqual(conn.execute("SELECT count(*) FROM states").fetchone(), (0,))
                    self.assertEqual(conn.execute("SELECT count(*) FROM states_namespaced").fetchone(), (1,))

    async def test_concurrent_updates_merge_without_partial_transactions(self):
        with TemporaryDirectory() as path:
            async with SQLiteStorage(Path(path) / "state.db") as storage:
                key = (1, 2)
                await storage.set(key, StateItem("ready", expiry=time() + 60))
                await asyncio.gather(*(storage.update_data(key, {str(n): n}) for n in range(40)))
                self.assertEqual((await storage.get(key)).data, {str(n): n for n in range(40)})

    async def test_legacy_flow_moves_only_its_own_records(self):
        with TemporaryDirectory() as path:
            async with SQLiteStorage(Path(path) / "state.db") as storage:
                left = storage.namespace("flow:left", legacy_state="gg:left:")
                right = storage.namespace("flow:right", legacy_state="gg:right:")
                key = (1, 2)
                expires = time() + 60
                await storage.set(key, StateItem("gg:left:", {"page": 3}, expires))
                self.assertIsNone(await right.get(key))
                self.assertEqual((await storage.get(key)).state, "gg:left:")
                self.assertEqual((await left.get(key)).data, {"page": 3})
                self.assertIsNone(await storage.get(key))

                await storage.set(key, StateItem("normal", expiry=expires))
                await left.clear(key)
                self.assertIsNone(await left.get(key))
                self.assertEqual((await storage.get(key)).state, "normal")

    async def test_manual_expiry_purge_counts_only_requested_namespace(self):
        with TemporaryDirectory() as path:
            async with SQLiteStorage(Path(path) / "state.db") as storage:
                named = storage.namespace("flow:menu")
                expired = StateItem("expired", expiry=time() - 10)
                await named.set((1, 2), expired)
                await storage.set((1, 2), expired)
                self.assertEqual(await named.purge_expired(), 1)
                self.assertEqual(await storage.purge_expired(), 1)
                self.assertEqual(await named.purge_expired(), 0)

    async def test_cancelled_write_still_serializes_following_operation(self):
        with TemporaryDirectory() as path:
            async with SQLiteStorage(Path(path) / "state.db") as storage:
                key = (1, 2)
                entered = Event()
                released = Event()

                def encode(data):
                    entered.set()
                    if not released.wait(5):
                        raise TimeoutError("fixture did not release its write")
                    return _encode(data)

                with patch("goygram.storage._encode", side_effect=encode):
                    pending = asyncio.create_task(storage.set(key, StateItem("ready", expiry=time() + 60)))
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                        pending.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await pending
                        clearing = asyncio.create_task(storage.clear(key))
                        await asyncio.sleep(0)
                        self.assertFalse(clearing.done())
                    finally:
                        released.set()

                    await asyncio.wait_for(clearing, timeout=5)
                self.assertIsNone(await storage.get(key))
