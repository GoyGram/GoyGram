import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from goygram import GoyGram, filters
from goygram.storage import SQLiteStorage


class ParallelClient(unittest.IsolatedAsyncioTestCase):
    async def test_transport_override_does_not_leak_between_handlers(self):
        with patch("goygram.schema_manager.init_schema", return_value=237):
            app = GoyGram(bot_token="fixture:token", mt_host="127.0.0.1", mt_port=9, dispatch_workers=2)
        entered = asyncio.Event()
        checked = asyncio.Event()

        async def mt_handler():
            async with app.using("mtproto"):
                entered.set()
                await checked.wait()
                self.assertEqual(app.via(1), "mt")
                self.assertEqual(app.via(1, "api"), "bot")
            self.assertEqual(app.via(1), "bot")

        async def bot_handler():
            await entered.wait()
            try:
                self.assertEqual(app.via(2), "bot")
                async with app.using("api"):
                    self.assertEqual(app.via(2), "bot")
            finally:
                checked.set()

        await asyncio.wait_for(asyncio.gather(mt_handler(), bot_handler()), 2)

    async def test_state_read_shared_across_middleware_raw_and_typed_hooks(self):
        class CountingStore(SQLiteStorage):
            reads = 0

            async def get(self, key):
                self.reads += 1
                return await super().get(key)

        with TemporaryDirectory() as directory:
            storage = CountingStore(Path(directory) / "states.db")
            app = GoyGram(bot_token="fixture:token", fsm_storage=storage, dispatch_workers=2)
            await app.fsm.aset(1, 2, "ready")
            storage.reads = 0
            seen = []
            ready = filters.state("ready")

            @app.middleware
            async def middleware(event, call_next):
                if await ready.matches(event):
                    seen.append("middleware")
                await call_next()

            @app.on_update(filt=ready)
            async def raw(event):
                seen.append("raw")

            @app.on_msg(filt=ready)
            async def incoming(event):
                seen.append("message")

            data = {"kind": "msg", "chat_id": 1, "from_id": 2, "msg_id": 1}
            await app.core.disp.one({"src": "bot", "data": data})
            self.assertEqual(seen, ["middleware", "raw", "message"])
            self.assertEqual(storage.reads, 1)
