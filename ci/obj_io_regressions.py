import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from goygram.transports._async_files import atomic_output
from goygram.types.obj import Obj


class ObjIO(IsolatedAsyncioTestCase):
    async def test_mt_download_without_destination_returns_bytes_without_temp_file(self):
        async def download(source, destination, *, via):
            self.assertEqual(via, "mt")
            destination.write(b"sample")
            return 6

        app = SimpleNamespace(download_media=AsyncMock(side_effect=download))
        msg = Obj("mt", {"chat_id": 11, "msg_id": 22}, app)
        with patch("tempfile.mkstemp", side_effect=AssertionError("no temp file expected")):
            self.assertEqual(await msg.download(), b"sample")
        app.download_media.reset_mock(side_effect=True)
        app.download_media.return_value = 6
        self.assertEqual(await msg.download("example.bin"), 6)
        app.download_media.assert_awaited_once_with(msg.raw, "example.bin", via="mt")

    async def test_mt_reply_targets_non_general_topic_and_keeps_reply_id(self):
        app = SimpleNamespace(mt=SimpleNamespace(resolve_peer=AsyncMock(return_value={"_": "inputPeerSelf"})), mt_req=AsyncMock())
        for msg_id, topic_id, expected in (
            (42, 11, {"reply_to_msg_id": 42, "top_msg_id": 11}),
            (11, 11, {"reply_to_msg_id": 11}),
            (42, 1, {"reply_to_msg_id": 42}),
            (None, 11, {"reply_to_msg_id": 11}),
        ):
            event = Obj("mt", {"chat_id": 5, "msg_id": msg_id}, app)
            await event.reply("hello", topic_id=topic_id)
            self.assertEqual(app.mt_req.await_args.kwargs["reply_to"], {"_": "inputReplyToMessage", **expected})

    async def test_atomic_output_does_not_replace_old_file_on_failure(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / "existing"
            target.write_bytes(b"old")
            with self.assertRaises(RuntimeError):
                async with atomic_output(target) as handle:
                    await handle.write(b"partial")
                    raise RuntimeError("stop")
            self.assertEqual(target.read_bytes(), b"old")
            self.assertEqual(list(target.parent.iterdir()), [target])
            nested = target.parent / "nested" / "new"
            async with atomic_output(nested) as handle:
                await handle.write(b"first")
                await handle.reset()
                await handle.write_many([b"ok", b"!"])
            self.assertEqual(nested.read_bytes(), b"ok!")

    async def test_atomic_output_cleans_up_on_cancel(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / "existing"
            target.write_bytes(b"old")
            wrote = asyncio.Event()

            async def worker():
                async with atomic_output(target) as handle:
                    await handle.write(b"partial")
                    wrote.set()
                    await asyncio.Future()

            job = asyncio.create_task(worker())
            await asyncio.wait_for(wrote.wait(), 1)
            job.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await job
            self.assertEqual(target.read_bytes(), b"old")
            self.assertEqual(list(target.parent.iterdir()), [target])
