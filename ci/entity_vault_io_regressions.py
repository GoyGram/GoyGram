import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from goygram import GoyGram
from goygram.session import Session


class EntityVaultIOTests(unittest.IsolatedAsyncioTestCase):
    def app(self, *, persist=True):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        session = Session(name="test", data={}, path=Path(tmp.name) / "test.vault" if persist else None, persist=persist)
        with patch("goygram.schema_manager.init_schema", return_value=237):
            core = GoyGram(mt_host="127.0.0.1", mt_port=1, session=session).core
        return core, core.mt

    def ingest(self, mt, uid):
        mt._ingest_entities({"users": [{"_": "user", "id": uid, "access_hash": uid + 10}]})

    async def test_timer_and_close_serialize_complete_worker_transactions(self):
        core, mt = self.app()
        self.ingest(mt, 1)
        loop = asyncio.get_running_loop()
        loop_thread = threading.get_ident()
        entered = asyncio.Event()
        allow = threading.Event()
        events = []
        disk = {"other": True}

        def read(*_):
            events.append(("read", threading.get_ident()))
            return dict(disk)

        def write(_path, data, _name):
            snapshot_ids = [item["id"] for item in data["entities"]["users"]]
            events.append(("write", threading.get_ident(), snapshot_ids))
            if len(events) == 2:
                loop.call_soon_threadsafe(entered.set)
                allow.wait(3)
            disk.update(data)

        with patch("goygram.security._read_vault", read), patch("goygram.security._write_vault", write):
            core._entity_cache_flush_now()
            await asyncio.wait_for(entered.wait(), 1)
            self.ingest(mt, 2)
            closer = asyncio.create_task(core.close())
            try:
                await asyncio.sleep(0)
                self.assertFalse(closer.done())
                self.assertEqual(len(events), 2)
            finally:
                allow.set()
                await asyncio.wait_for(closer, 4)
        self.assertTrue(disk["other"])
        self.assertEqual([e[0] for e in events], ["read", "write", "read", "write"])
        self.assertTrue(all(e[1] != loop_thread for e in events))
        self.assertEqual([events[1][2], events[3][2]], [[1], [1, 2]])
        self.assertFalse(mt.entity_cache_dirty)

    async def test_cancelled_writer_is_drained_before_final_flush(self):
        core, mt = self.app()
        self.ingest(mt, 1)
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        allow = threading.Event()
        calls = []

        def write(_path, data, _name):
            calls.append([item["id"] for item in data["entities"]["users"]])
            if len(calls) == 1:
                loop.call_soon_threadsafe(entered.set)
                allow.wait(3)

        with patch("goygram.security._read_vault", return_value={}), patch("goygram.security._write_vault", write):
            flush = asyncio.create_task(core._entity_cache_flush())
            await asyncio.wait_for(entered.wait(), 1)
            self.ingest(mt, 2)
            flush.cancel()
            closer = asyncio.create_task(core.close())
            try:
                await asyncio.sleep(0)
                self.assertFalse(flush.done())
                self.assertFalse(closer.done())
            finally:
                allow.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(flush, 4)
            await asyncio.wait_for(closer, 4)
        self.assertEqual(calls, [[1], [1, 2]])

    async def test_cancelling_close_still_preserves_final_snapshot(self):
        core, mt = self.app()
        self.ingest(mt, 1)
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        allow = threading.Event()
        calls = []

        def write(_path, data, _name):
            calls.append([item["id"] for item in data["entities"]["users"]])
            if len(calls) == 1:
                loop.call_soon_threadsafe(entered.set)
                allow.wait(3)

        with patch("goygram.security._read_vault", return_value={}), patch("goygram.security._write_vault", write):
            core._entity_cache_flush_now()
            await asyncio.wait_for(entered.wait(), 1)
            self.ingest(mt, 2)
            closer = asyncio.create_task(core.close())
            try:
                await asyncio.sleep(0)
                closer.cancel()
                await asyncio.sleep(0)
                self.assertFalse(closer.done())
            finally:
                allow.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(closer, 4)
        self.assertEqual(calls, [[1], [1, 2]])

    async def test_disabled_persistence_and_failed_writer_preserve_dirty_state(self):
        core, mt = self.app(persist=False)
        self.ingest(mt, 1)
        with patch("goygram.security._read_vault") as read:
            await core._entity_cache_flush(final=True)
        self.assertTrue(mt.entity_cache_dirty)
        read.assert_not_called()
        core.session.persist = True
        with patch("goygram.security._read_vault", return_value={}), patch("goygram.security._write_vault", side_effect=OSError("write failed")):
            await core._entity_cache_flush()
        self.assertTrue(mt.entity_cache_dirty)
        with patch("goygram.security._read_vault", return_value={}), patch("goygram.security._write_vault") as write:
            await core.close()
        write.assert_called_once()
        self.assertFalse(mt.entity_cache_dirty)
