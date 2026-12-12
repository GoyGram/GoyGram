import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from goygram.transports.mtproto import MTNet


class BackgroundRegressions(unittest.IsolatedAsyncioTestCase):
    async def test_close_cancels_and_joins_blocked_bus_delivery(self):
        started, finalized = asyncio.Event(), asyncio.Event()

        async def push(source, event):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                finalized.set()

        net = MTNet("loopback", 0, SimpleNamespace(push=push))
        before = asyncio.all_tasks()
        net._emit_update({"kind": "msg"})
        try:
            await asyncio.wait_for(started.wait(), 1)
            await asyncio.wait_for(net.close(), 1)
            self.assertTrue(finalized.is_set())
        finally:
            stray = asyncio.all_tasks() - before
            for task in stray:
                task.cancel()
            await asyncio.gather(*stray, return_exceptions=True)

    async def test_close_joins_update_recovery(self):
        started, finalized = asyncio.Event(), asyncio.Event()

        async def recover():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                finalized.set()

        net = MTNet("loopback", 0, None)
        before = asyncio.all_tasks()
        try:
            with patch.object(net, "_recover_difference", recover):
                net._dispatch_updates({"_": "updatesTooLong"})
                await asyncio.wait_for(started.wait(), 1)
                await asyncio.wait_for(net.close(), 1)
            self.assertTrue(finalized.is_set())
        finally:
            stray = asyncio.all_tasks() - before
            for task in stray:
                task.cancel()
            await asyncio.gather(*stray, return_exceptions=True)

    async def test_background_failure_is_observed_without_payload(self):
        net = MTNet("loopback", 0, SimpleNamespace(push=AsyncMock(side_effect=RuntimeError("secret fixture payload"))))
        with self.assertLogs("goygram.mtproto", level="WARNING") as logs:
            net._emit_update({"kind": "msg"})
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        self.assertIn("RuntimeError", "\n".join(logs.output))
        self.assertNotIn("secret fixture payload", "\n".join(logs.output))
        await net.close()

    async def test_background_task_can_close_its_own_transport(self):
        finished = asyncio.Event()

        async def push(source, event):
            await net.close()
            finished.set()

        net = MTNet("loopback", 0, SimpleNamespace(push=push))
        net._emit_update({"kind": "msg"})
        await asyncio.wait_for(finished.wait(), 1)
        await asyncio.sleep(0)
        self.assertFalse(net._background_tasks)

    async def test_cancelled_reader_does_not_leave_keepalive_running(self):
        started = asyncio.Event()

        async def read():
            started.set()
            await asyncio.Event().wait()

        net = MTNet("loopback", 0, None)
        net.auth_ready.set()
        with patch.object(net, "_read_native_batch", read):
            await net.ensure_reader()
            await asyncio.wait_for(started.wait(), 1)
            reader, keepalive = net.reader_task, net._keepalive_task
            try:
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
                self.assertTrue(keepalive.done())
                self.assertIsNone(net._keepalive_task)
            finally:
                await net.close()

    async def test_dedup_retains_recent_ids_without_duplicate_eviction(self):
        net = MTNet("loopback", 0, None)
        for value in range(4097):
            self.assertTrue(net._track_message(value, 0, 1))
        self.assertEqual(len(net._seen_server_msg_ids), 4096)
        self.assertNotIn(0, net._seen_server_msg_ids)
        self.assertFalse(net._track_message(1, 1, 1))
        self.assertTrue(net._track_message(1, 0, 0x73f1f8dc))
        self.assertIn(1, net._pending_acks)
        self.assertTrue(net._track_message(4097, 0, 1))
        self.assertNotIn(1, net._seen_server_msg_ids)
        self.assertFalse(net._track_message(4096, 0, 1))
