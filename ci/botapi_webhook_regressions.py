import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from goygram.core.bus import Bus
from goygram.transports.botapi import BotNet


def message(update_id):
    return {
        "update_id": update_id,
        "message": {"message_id": 7, "chat": {"id": 11, "type": "private"}, "date": 1, "text": "hello"},
    }


class WebhookTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bus = Bus(maxsize=1)
        self.net = BotNet("1:test", self.bus, offset_path=Path(folder.name) / "offset")
        app = web.Application()
        app.router.add_post("/webhook", self.net._webhook_request)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_committed_duplicate_is_acknowledged_without_waiting_for_bus(self):
        first = await self.client.post("/webhook", json=message(1))
        self.assertEqual(first.status, 200)
        entered = asyncio.Event()
        original = self.bus.push

        async def push(src, data):
            entered.set()
            await original(src, data)

        with patch.object(self.bus, "push", push):
            blocked = asyncio.create_task(self.client.post("/webhook", json=message(2)))
            await asyncio.wait_for(entered.wait(), 1)
            try:
                duplicate = await asyncio.wait_for(self.client.post("/webhook", json=message(1)), 1)
                self.assertEqual(await duplicate.json(), {"ok": True, "duplicate": True})
                pending = await asyncio.wait_for(self.client.post("/webhook", json=message(2)), 1)
                self.assertEqual(pending.status, 503)
            finally:
                await self.bus.fetch()
                response = await asyncio.wait_for(blocked, 1)
                self.assertEqual(response.status, 200)
        self.assertEqual(self.bus.q.qsize(), 1)

    async def test_cancelled_delivery_can_be_retried(self):
        import json
        request = make_mocked_request("POST", "/webhook")
        entered = asyncio.Event()

        async def read():
            return json.dumps(message(9)).encode()

        async def push(src, data):
            entered.set()
            await asyncio.get_running_loop().create_future()

        with patch.object(request, "read", read), patch.object(self.bus, "push", push):
            task = asyncio.create_task(self.net._webhook_request(request))
            await asyncio.wait_for(entered.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        retry = await self.client.post("/webhook", json=message(9))
        self.assertEqual(await retry.json(), {"ok": True})
        self.assertEqual(self.bus.q.qsize(), 1)

    async def test_rejects_boolean_update_id(self):
        response = await self.client.post("/webhook", json=message(True))
        self.assertEqual(response.status, 400)
        self.assertTrue(self.bus.q.empty())

    async def test_backpressure_caps_pending_and_recency_is_not_numeric(self):
        async def read():
            return b'{"update_id":1000}'
        request = make_mocked_request("POST", "/webhook")
        with patch("goygram.transports.botapi._WEBHOOK_RECENT_LIMIT", 2):
            for update_id in (900, 100, 3):
                response = await self.client.post("/webhook", json={"update_id": update_id})
                self.assertEqual(response.status, 200)
                if not self.bus.q.empty():
                    await self.bus.fetch()
            response = await self.client.post("/webhook", json={"update_id": 100})
            self.assertEqual(await response.json(), {"ok": True, "duplicate": True})
            response = await self.client.post("/webhook", json={"update_id": 900})
            self.assertEqual(await response.json(), {"ok": True})
            if not self.bus.q.empty():
                await self.bus.fetch()

        self.bus.q.put_nowait({})
        entered = asyncio.Event()
        original = self.bus.push

        async def push(src, data):
            entered.set()
            await original(src, data)

        with patch("goygram.transports.botapi._WEBHOOK_PENDING_LIMIT", 1), patch.object(self.bus, "push", push):
            blocked = asyncio.create_task(self.client.post("/webhook", json=message(4)))
            await asyncio.wait_for(entered.wait(), 1)
            try:
                with patch.object(request, "read", read):
                    response = await asyncio.wait_for(self.net._webhook_request(request), 1)
                self.assertEqual(response.status, 503)
            finally:
                await self.bus.fetch()
                await asyncio.wait_for(blocked, 1)
