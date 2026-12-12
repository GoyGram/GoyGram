import asyncio
import builtins
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import get_ident
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from aiohttp import web

from goygram import GoyGram
from goygram.dc_fetcher import DcEndpoint


class ClientFileIO(IsolatedAsyncioTestCase):
    async def test_disk_upload_is_streamed_off_the_event_loop(self):
        expected = bytes(range(256)) * 4096
        chunks = []
        opened = []
        opened_objects = []
        event_thread = get_ident()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "upload.bin"
            path.write_bytes(expected)
            original_builtin, original_io = builtins.open, io.open

            def track(original):
                def open_file(file, *args, **kwargs):
                    matches = isinstance(file, (str, Path)) and Path(file) == path
                    if matches:
                        self.assertNotEqual(get_ident(), event_thread)
                    handle = original(file, *args, **kwargs)
                    if matches:
                        opened.append(file)
                        opened_objects.append(handle)
                    return handle
                return open_file

            async def receive(request):
                body = await request.multipart()
                field = await body.next()
                self.assertEqual(field.name, "chat_id")
                self.assertEqual(await field.text(), "7")
                field = await body.next()
                self.assertEqual((field.name, field.filename), ("document", "original.bin"))
                while chunk := await field.read_chunk(65536):
                    chunks.append(chunk)
                return web.json_response({"ok": True, "result": {"message_id": 8}})

            service = web.Application()
            service.router.add_post("/bot1:test/sendDocument", receive)
            runner = web.AppRunner(service)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            app = GoyGram(bot_token="1:test", bot_base=f"http://127.0.0.1:{runner.addresses[0][1]}", bot_trust_env=False, dev_validate=True)
            try:
                with patch("builtins.open", side_effect=track(original_builtin)), patch("io.open", side_effect=track(original_io)):
                    sent = await app.send_doc(7, path, file_name="original.bin")
                self.assertEqual(sent["message_id"], 8)
                self.assertEqual(b"".join(chunks), expected)
                self.assertGreater(len(chunks), 8)
                self.assertEqual(len(opened), 1)
                self.assertTrue(all(f.closed for f in opened_objects))
            finally:
                await app.core.bot.close()
                await runner.cleanup()

    async def test_async_dc_probe_runs_outside_event_loop_thread(self):
        from goygram.dc_fetcher import pick_reachable_dc_async
        endpoint = DcEndpoint(2, "127.0.0.1", 9)
        current = get_ident()

        def blocking(dc_map, *, preferred_dc):
            self.assertNotEqual(get_ident(), current)
            self.assertEqual(dc_map, {2: [endpoint]})
            self.assertEqual(preferred_dc, 2)
            return endpoint

        with patch("goygram.dc_fetcher.pick_reachable_dc", side_effect=blocking):
            self.assertEqual(await asyncio.wait_for(pick_reachable_dc_async({2: [endpoint]}, 2), 1), endpoint)
