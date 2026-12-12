import asyncio
import tempfile
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp import web

from goygram.client import AppCore
from goygram.core.bus import Bus
from goygram.transports.botapi import BotNet


class _Recorder:
    def __init__(self):
        self.samples = []

    async def __call__(self, done, total):
        await asyncio.sleep(0)
        self.samples.append((done, total))


class MediaDownloads(unittest.IsolatedAsyncioTestCase):
    async def test_raw_bot_api_media_and_unsorted_photos(self):
        app = AppCore.__new__(AppCore)
        net = app.bot = SimpleNamespace(download_file=AsyncMock(return_value=Path("test.bin")))
        app.mt = None
        for key in ("video", "animation", "photo", "audio", "voice", "video_note", "sticker", "document"):
            file = {"file_id": f"{key}-large", "width": 160, "height": 90}
            data = [file, {"file_id": "small", "width": 40, "height": 30}] if key == "photo" else file
            source = {"src": "bot", "raw": {"message": {key: data}}}
            await app.download_media(source, "test.bin")
            net.download_file.assert_awaited_with(f"{key}-large", "test.bin")
        await app.download_media({"voice": {"file_id": "bare"}}, "test.bin")
        net.download_file.assert_awaited_with("bare", "test.bin")

    async def test_mtproto_awaits_callable_and_partial_progress(self):
        app = AppCore.__new__(AppCore)
        app.bot = None

        async def download_file(location, destination, *, progress, media_source):
            await progress(6, 0)
            return 6

        app.mt = SimpleNamespace(download_file=download_file)
        msg = {"src": "mt", "document": {"id": 1, "access_hash": 2, "size": 12}}
        recorder = _Recorder()
        await app.download_media(msg, "test.bin", progress=recorder)

        async def capture(target, done, total):
            target.append((done, total))

        other = []
        await app.download_media(msg, "test.bin", progress=partial(capture, other))
        self.assertEqual(recorder.samples, [(6, 12)])
        self.assertEqual(other, [(6, 12)])

    async def test_bot_progress_reaches_stream_for_memory_and_path(self):
        async def info(request):
            return web.json_response({"ok": True, "result": {"file_path": "fixture.bin", "file_size": 9}})

        async def payload(request):
            return web.Response(body=b"123456789")

        server = web.Application()
        server.router.add_post("/botTEST/getFile", info)
        server.router.add_get("/file/botTEST/fixture.bin", payload)
        runner = web.AppRunner(server)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = runner.addresses[0][1]
            net = BotNet("TEST", Bus(), base=f"http://127.0.0.1:{port}", trust_env=False)
            try:
                memory = _Recorder()
                self.assertEqual(await net.download_file("file", progress=memory), b"123456789")
                self.assertEqual(memory.samples[-1], (9, 9))
                app = AppCore.__new__(AppCore)
                app.bot = net
                app.mt = None
                with tempfile.TemporaryDirectory() as tmp:
                    file = Path(tmp, "result.bin")
                    written = []
                    result = await app.download_media({"video": {"file_id": "file"}}, str(file),
                                                      progress=lambda done, total: written.append((done, total)))
                    self.assertEqual(result.read_bytes(), b"123456789")
                    self.assertEqual(written[-1], (9, 9))
            finally:
                await net.close()
        finally:
            await runner.cleanup()
