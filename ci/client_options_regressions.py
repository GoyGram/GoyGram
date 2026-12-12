import asyncio
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from goygram import GoyGram, filters
from goygram.storage import SQLiteStorage
from goygram import schema_manager


class ClientOptions(unittest.IsolatedAsyncioTestCase):
    async def test_bot_validation_reaches_public_dynamic_method(self):
        app = GoyGram(bot_token="fixture:token", dev_validate=True)
        with self.assertRaisesRegex((TypeError, ValueError), "parse_mde"):
            await app.send_message(chat_id=42, text="hi", parse_mde="HTML")

    async def test_offline_schema_reaches_manager(self):
        with patch.object(schema_manager, "init_schema", return_value=237) as init:
            app = GoyGram(mt_host="127.0.0.1", mt_port=9, offline_schema=True)
            self.assertIs(app.core.mt.layer, 237)
            self.assertIs(init.call_args.kwargs["offline_schema"], True)

    async def test_middleware_uses_public_decorator(self):
        app = GoyGram(bot_token="fixture:token")
        trace = []

        @app.middleware
        async def wrap(event, call_next):
            trace.append("before")
            await call_next()
            trace.append("after")

        @app.on_msg
        async def handle(event):
            trace.append(event.text)

        await app.core.disp.one({"src": "bot", "data": {"kind": "msg", "chat_id": 1, "msg_id": 2, "text": "hello"}})
        self.assertEqual(trace, ["before", "hello", "after"])

    async def test_persistent_state_filter_in_conversation_and_once_handler(self):
        class Step(StrEnum):
            READY = "ready"

        with TemporaryDirectory() as path:
            file = Path(path) / "state.db"
            app = GoyGram(bot_token="fixture:token", fsm_storage=SQLiteStorage(file))
            await app.fsm.aset(1, 2, Step.READY)
            resumed = GoyGram(bot_token="fixture:token", fsm_storage=SQLiteStorage(file))
            matcher = filters.state(Step.READY) & filters.text
            seen = []

            @resumed.on_msg(filt=matcher, once=True)
            async def handle(event):
                seen.append(event.text)

            pending = asyncio.create_task(resumed.conv_wait(1, 2, matcher, timeout=1))
            await asyncio.sleep(0)

            async def emit(msg_id, user):
                data = {"kind": "msg", "chat_id": 1, "from_id": user, "msg_id": msg_id, "text": str(msg_id)}
                await resumed.core.disp.one({"src": "bot", "data": data})

            await emit(1, 3)
            self.assertFalse(pending.done())
            await emit(2, 2)
            await emit(3, 2)
            self.assertEqual((await pending).text, "2")
            self.assertEqual(seen, ["2"])
