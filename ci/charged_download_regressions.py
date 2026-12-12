import io
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from goygram.errors import FileReferenceExpiredError, RPCError
from goygram.transports.charged import charged_download


_LIMIT = 1024 * 1024
_DATA = bytes(range(251)) * 4700


def file_reply(data, offset, limit, **kw):
    assert offset // _LIMIT == (offset + limit - 1) // _LIMIT
    if kw.get("precise"):
        assert offset % 1024 == limit % 1024 == 0
    else:
        assert offset % 4096 == limit % 4096 == _LIMIT % limit == 0
    return {"ok": True, "result": {"_": "upload.file", "bytes": data[offset:offset + limit]}}


class ChargedDownloadTests(unittest.IsolatedAsyncioTestCase):
    def make_senders(self, count, data, calls, label):
        def reply(method, **kw):
            self.assertEqual(method, "upload.getFile")
            calls.append((label, kw["offset"], kw["limit"], kw))
            return file_reply(data, **kw)

        return [SimpleNamespace(call=AsyncMock(side_effect=reply), close=AsyncMock()) for _ in range(count)]

    async def test_first_download_part_reused_and_precise_ranges_stay_in_wire_boundary(self):
        calls = []
        size = _LIMIT + 3000
        data = _DATA[:size]
        progress = []
        home, = self.make_senders(1, data, calls, "home")
        lanes = self.make_senders(2, data, calls, "extra")
        output = io.BytesIO(b"previous output")
        with patch("goygram.transports.charged._home_senders", new=AsyncMock(return_value=lanes)):
            transferred = await charged_download(home, {}, output, size=size, part_size=300 * 1024,
                                                 connections=2, progress=lambda done, total: progress.append((done, total)))
        self.assertEqual(transferred, size)
        self.assertEqual(output.getvalue(), data)
        self.assertEqual([(where, offset, length) for where, offset, length, _ in calls],
                         [("home", 0, 307200), ("extra", 307200, 307200), ("extra", 614400, 307200),
                          ("extra", 921600, 126976), ("extra", 1048576, 307200)])
        self.assertTrue(all(kw.get("precise") and not kw.get("cdn_supported") for _, _, _, kw in calls))
        self.assertEqual(progress[-1], (size, size))
        self.assertEqual(progress, sorted(set(progress)))
        self.assertTrue(all(sender.close.await_count == 1 for sender in lanes))

    async def test_short_first_or_later_part_never_commits_partial_output(self):
        size = 8192
        data = _DATA[:size]
        with TemporaryDirectory() as root:
            target = Path(root) / "download"
            target.write_bytes(b"previous output")
            for short_offset in (0, 4096):
                with self.subTest(short_offset=short_offset):
                    progress = []

                    def reply(method, **kw):
                        if kw["offset"] == short_offset:
                            return {"ok": True, "result": {"bytes": b"truncated"}}
                        return file_reply(data, **kw)

                    home = SimpleNamespace(call=AsyncMock(side_effect=reply))
                    lane = SimpleNamespace(call=AsyncMock(side_effect=reply), close=AsyncMock())
                    with patch("goygram.transports.charged._home_senders", new=AsyncMock(return_value=[lane])), self.assertRaisesRegex(RuntimeError, "short file part"):
                        await charged_download(home, {}, target, size=size, part_size=4096,
                                               progress=lambda done, total: progress.append((done, total)))
                    self.assertEqual(target.read_bytes(), b"previous output")
                    self.assertNotIn((size, size), progress)

    async def test_file_dc_retries_real_first_chunk_and_never_reprobes_home(self):
        calls = []
        data = _DATA[:9000]
        home = SimpleNamespace(call=AsyncMock(side_effect=RPCError(303, "FILE_MIGRATE_4")))
        lanes = self.make_senders(2, data, calls, "dc4")
        with patch("goygram.transports.charged._file_dc_senders", new=AsyncMock(return_value=lanes)) as route:
            out = io.BytesIO()
            await charged_download(home, {}, out, size=len(data), part_size=4096, connections=2)
        self.assertEqual(out.getvalue(), data)
        home.call.assert_awaited_once_with("upload.getFile", location={}, offset=0, limit=4096, _on_dc=True)
        route.assert_awaited_once_with(home, 2, 4)
        self.assertEqual([call[1] for call in calls], [0, 4096, 8192])

    async def test_refresh_keeps_confirmed_chunks_and_progress(self):
        data = _DATA[:8202]
        calls = []
        progress = []
        original = {"file_reference": b"old"}
        updated = {"file_reference": b"new"}

        def reply(method, **kw):
            calls.append((kw["offset"], kw["location"]))
            if kw["offset"] and kw["location"] == original:
                raise FileReferenceExpiredError(400, "FILE_REFERENCE_EXPIRED")
            return file_reply(data, **kw)

        home = SimpleNamespace(call=AsyncMock(side_effect=reply), refresh_file_reference=AsyncMock(return_value=updated))
        lane = SimpleNamespace(call=AsyncMock(side_effect=reply), close=AsyncMock())
        with patch("goygram.transports.charged._home_senders", new=AsyncMock(return_value=[lane])):
            out = io.BytesIO()
            await charged_download(home, original, out, size=len(data), part_size=4096, connections=1,
                                   media_source={"id": 1}, progress=lambda *d: progress.append(d))
        self.assertEqual(out.getvalue(), data)
        self.assertEqual(calls, [(0, original), (4096, original), (4096, updated), (8192, updated)])
        self.assertEqual([d for d, _ in progress], [4096, 8192, 8202])
        home.refresh_file_reference.assert_awaited_once_with({"id": 1}, original)

    async def test_limit_accepts_protocol_mib_and_cdn_is_never_advertised(self):
        calls = []
        data = _DATA[:_LIMIT]
        home, = self.make_senders(1, data, calls, "home")
        out = io.BytesIO()
        self.assertEqual(await charged_download(home, {}, out, size=len(data), part_size=_LIMIT), len(data))
        self.assertEqual(out.getvalue(), data)
        self.assertEqual([(offset, limit) for _, offset, limit, _ in calls], [(0, _LIMIT)])

        with self.assertRaisesRegex(ValueError, "1048576"):
            await charged_download(home, {}, out, size=len(data), part_size=_LIMIT + 1024)
        home.call.assert_awaited_once()

        home.call.side_effect = None
        home.call.return_value = {"result": {"_": "upload.fileCdnRedirect", "dc_id": 31}}
        with self.assertRaisesRegex(RuntimeError, "CDN was not advertised"):
            await charged_download(home, {}, out, size=len(data))
        self.assertNotIn("cdn_supported", home.call.await_args.kwargs)
