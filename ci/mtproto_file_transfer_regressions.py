from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, call, patch

from goygram.errors import FileReferenceExpiredError
from goygram.transports.mtproto import MTNet


class MTProtoFileTransferRegressions(unittest.IsolatedAsyncioTestCase):
    async def test_download_refreshes_expired_reference_and_replaces_target(self):
        net = MTNet("loopback", 443, None)
        old = {"file_reference": b"old"}
        fresh = {"file_reference": b"fresh"}
        origin = {"message": {"peer": 42, "msg_id": 3}}
        progress = AsyncMock()
        with TemporaryDirectory() as directory:
            target = Path(directory) / "file"
            target.write_bytes(b"old contents")
            with (
                patch.object(net, "call", AsyncMock(side_effect=[
                    FileReferenceExpiredError(400, "expired"),
                    {"result": {"bytes": (b"x" * 1024).hex()}},
                    {"result": {"bytes": b"end"}},
                ])) as rpc,
                patch.object(net, "refresh_file_reference", AsyncMock(return_value=fresh)) as refresh,
            ):
                size = await net.download_file(old, target, offset=1024, limit=1024, progress=progress, media_source=origin)
            self.assertEqual(size, 1027)
            self.assertEqual(target.read_bytes(), b"x" * 1024 + b"end")
            self.assertEqual(list(target.parent.iterdir()), [target])
        refresh.assert_awaited_once_with(origin, old)
        self.assertEqual(rpc.await_args_list, [
            call("upload.getFile", location=old, offset=1024, limit=1024, precise=True),
            call("upload.getFile", location=fresh, offset=1024, limit=1024, precise=True),
            call("upload.getFile", location=fresh, offset=2048, limit=1024, precise=True),
        ])
        self.assertEqual(progress.await_args_list, [call(1024, 0), call(1027, 0)])

    async def test_download_failure_does_not_replace_existing_target(self):
        net = MTNet("loopback", 443, None)
        with TemporaryDirectory() as directory:
            target = Path(directory) / "file"
            target.write_bytes(b"untouched")
            with patch.object(net, "call", AsyncMock(side_effect=[{"result": {"bytes": b"x" * 1024}}, RuntimeError("interrupted")])):
                with self.assertRaisesRegex(RuntimeError, "interrupted"):
                    await net.download_file({}, target, limit=1024)
            self.assertEqual(target.read_bytes(), b"untouched")
            self.assertEqual(list(target.parent.iterdir()), [target])

    async def test_sequential_download_protects_one_mib_alignment_boundaries(self):
        data = bytes(range(251)) * 5000
        net = MTNet("loopback", 443, None)
        calls = []

        async def fetch(method, **kw):
            self.assertEqual(method, "upload.getFile")
            offset, length = kw["offset"], kw["limit"]
            self.assertTrue(kw.get("precise"))
            self.assertEqual(offset // 1048576, (offset + length - 1) // 1048576)
            calls.append((offset, length))
            return {"result": {"bytes": data[offset:offset + length]}}

        with TemporaryDirectory() as directory, patch.object(net, "call", fetch):
            target = Path(directory) / "file"
            self.assertEqual(await net.download_file({}, target, offset=1024000, limit=307200), len(data) - 1024000)
            self.assertEqual(target.read_bytes(), data[1024000:])
        self.assertEqual(calls, [(1024000, 24576), (1048576, 307200)])
