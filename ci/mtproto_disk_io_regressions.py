import io
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import get_ident
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from goygram.errors import FileReferenceExpiredError
from goygram.transports.charged import charged_download, charged_upload
from goygram.transports.mtproto import MTNet


class MTProtoDiskIO(IsolatedAsyncioTestCase):
    async def test_sequential_and_charged_upload_read_file_off_loop(self):
        net = MTNet("loopback", 443, None)
        sender = AsyncMock()
        sender.call.return_value = {"result": True}
        loop_thread = get_ident()
        original_open = Path.open
        operations = []

        class Reader(io.BufferedReader):
            def read(self, *args):
                self_thread = get_ident()
                operations.append(("read", self_thread))
                return super().read(*args)

            def close(self):
                operations.append(("close", get_ident()))
                return super().close()

        def open_file(path, *args, **kwargs):
            operations.append(("open", get_ident()))
            return Reader(original_open(path, "rb", buffering=0))

        payload = b"abcdef"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "upload.bin"
            path.write_bytes(payload)
            with (
                patch.object(Path, "open", open_file),
                patch.object(net, "call", AsyncMock(return_value={"result": True})) as rpc,
                patch("goygram.transports.charged._home_senders", AsyncMock(return_value=[sender])),
            ):
                self.assertEqual((await net.upload_file(path))["name"], path.name)
                self.assertEqual((await charged_upload(net, path))["name"], path.name)
        self.assertEqual(rpc.await_args.kwargs["bytes"], payload)
        self.assertEqual(sender.call.await_args.kwargs["bytes"], payload)
        self.assertEqual([action for action, _ in operations].count("open"), 2)
        self.assertEqual([action for action, _ in operations].count("close"), 2)
        self.assertNotIn(loop_thread, [thread for _, thread in operations])

    async def test_disk_download_writes_off_loop_without_closing_caller_stream(self):
        loop_thread = get_ident()
        operations = []

        class Writer:
            def __init__(self):
                self.stream = io.BytesIO(b"existing contents")

            def write(self, chunk):
                operations.append(("write", get_ident()))
                return self.stream.write(chunk)

            def seek(self, offset):
                operations.append(("seek", get_ident()))
                return self.stream.seek(offset)

            def truncate(self):
                operations.append(("truncate", get_ident()))
                return self.stream.truncate()

        net = MTNet("loopback", 443, None)
        sender = AsyncMock()
        sender.call.return_value = {"result": {"bytes": b"new"}}
        target = Writer()
        with (
            patch.object(net, "call", AsyncMock(return_value={"result": {"bytes": b"new"}})),
            patch("goygram.transports.charged._home_senders", AsyncMock(return_value=[sender])),
        ):
            self.assertEqual(await net.download_file({}, target, limit=1024), 3)
            self.assertEqual(await charged_download(net, {}, target, size=3, part_size=1024), 3)
        self.assertEqual(target.stream.getvalue(), b"new")
        self.assertEqual([action for action, _ in operations], ["write", "seek", "truncate", "write"])
        self.assertNotIn(loop_thread, [thread for _, thread in operations])
        sender.close.assert_not_awaited()

    async def test_charged_retry_preserves_confirmed_path_bytes(self):
        net = MTNet("loopback", 443, None)
        responses = [
            {"result": {"bytes": b"x" * 1024}}, FileReferenceExpiredError(400, "expired"),
            {"result": {"bytes": b"end"}},
        ]
        with TemporaryDirectory() as directory:
            target = Path(directory) / "nested" / "file.bin"
            with (
                patch.object(net, "call", AsyncMock(side_effect=responses)),
                patch.object(net, "refresh_file_reference", AsyncMock(return_value={"fresh": True})) as refresh,
            ):
                self.assertEqual(await charged_download(net, {}, target, size=1027, part_size=1024, media_source={"known": True}), 1027)
            self.assertEqual(target.read_bytes(), b"x" * 1024 + b"end")
            self.assertEqual(list(target.parent.iterdir()), [target])
        refresh.assert_awaited_once_with({"known": True}, {})
