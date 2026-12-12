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
            call("upload.getFile", location=old, offset=1024, limit=1024),
            call("upload.getFile", location=fresh, offset=1024, limit=1024),
            call("upload.getFile", location=fresh, offset=2048, limit=1024),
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
