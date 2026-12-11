import asyncio
import io
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from goygram.errors import RPCError
from goygram.transports.mtproto import MTNet


class TransportRegressions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.net = MTNet("primary", 443, None)
        self.net.auth_key = bytes(range(256))
        self.net.auth_ready.set()

    async def test_dc_redirect_cycle_returns_rpc_error_instead_of_waiting(self):
        async def open_dc(dc, endpoint):
            raise RPCError(303, f"FILE_MIGRATE_{3 if dc == 2 else 2}")

        with patch("goygram.dc_fetcher.get_dynamic_dc_config", return_value={}), patch(
            "goygram.dc_fetcher.pick_reachable_dc",
            side_effect=lambda _, preferred_dc: SimpleNamespace(host=f"dc{preferred_dc}", port=443),
        ), patch.object(self.net, "_open_dc", AsyncMock(side_effect=open_dc)) as opened:
            with self.assertRaisesRegex(RPCError, "FILE_MIGRATE_2"):
                await asyncio.wait_for(self.net.call_dc(2, "upload.getFile"), 0.25)
        self.assertEqual([call.args[0] for call in opened.call_args_list], [2, 3])

    async def test_known_peer_hash_does_not_fetch_dialogs(self):
        with patch.object(self.net, "_resolve_peer", return_value=b"peer") as encode, patch.object(self.net, "call", AsyncMock(side_effect=AssertionError("extra RPC"))):
            self.assertEqual(await self.net.resolve_peer({"chat_id": 456, "access_hash": 789}), b"peer")
        encode.assert_called_once_with({"chat_id": 456, "access_hash": 789})

    async def test_container_write_error_has_no_leftover_futures(self):
        self.net._init_done = True
        self.net.wr = Mock(write=Mock(side_effect=OSError("mock write")))
        with patch("goygram.transports.mtproto.rx", Mock()), patch.object(self.net, "_build_body", return_value=b"body"), patch.object(self.net, "_pack_encrypted", return_value=b"packet"):
            with self.assertRaises(OSError):
                await self.net.send_container([("help.getConfig", {})])
        self.assertFalse(self.net.pending)
        self.assertFalse(self.net._pending_containers)
        self.assertEqual(self.net.seq, 0)

    async def test_container_parent_is_registered_before_drain_and_seq_is_even(self):
        async def drain():
            self.assertEqual(len(self.net._pending_containers), 1)
            parent = next(iter(self.net._pending_containers))
            self.assertTrue(all(k in self.net.pending for k in self.net.pending[parent]["msg_ids"]))

        self.net._init_done = True
        self.net.wr = Mock(drain=AsyncMock(side_effect=drain))
        with patch("goygram.transports.mtproto.rx", Mock()), patch.object(self.net, "_build_body", return_value=b"body"), patch.object(self.net, "_pack_encrypted", return_value=b"packet") as pack:
            await self.net.send_container([("help.getConfig", {})])
        self.assertEqual(pack.call_args.args[2], 2)
        self.assertEqual(self.net.seq, 1)

    async def test_raw_send_uses_native_rpc_seal_without_disabling_future_initialization(self):
        writer = Mock(drain=AsyncMock())
        native = Mock(mtproto_seal_rpc=Mock(return_value=b"fused"))
        self.net.wr = writer
        with patch("goygram.transports.mtproto.rx", native), patch.object(self.net, "_build_body", return_value=b"body") as build, patch.object(self.net, "_wrap_init_query", return_value=b"wrapped") as wrap, patch.object(self.net, "_pack_encrypted", return_value=b"normal") as pack:
            await self.net.send({"act": "updates.getState"})
            writer.write.assert_called_once_with(b"fused")
            build.assert_not_called()
            self.assertFalse(self.net._init_done)
            self.assertEqual(self.net.seq, 1)
            await self.net.send({"act": "updates.getState", "api_id": 16})
            native.mtproto_seal_rpc.assert_called_once()
            wrap.assert_called_once_with(16, b"body")
            self.assertEqual(pack.call_args.args[-1], b"wrapped")
            self.assertTrue(self.net._init_done)
            self.assertEqual(self.net.seq, 2)

    async def test_byte_upload_rejects_impossible_size_and_empty_before_rpc(self):
        with patch.object(self.net, "call", AsyncMock(return_value={"ok": True, "result": True})) as rpc:
            with self.assertRaises(ValueError):
                await self.net.upload_file(io.BytesIO(b"x"), part_size=3072)
            with self.assertRaises(ValueError):
                await self.net.upload_file(b"")
            rpc.assert_not_awaited()
            info = await self.net.upload_file(b"data")
            self.assertEqual(info["parts"], 1)
            self.assertEqual(rpc.await_args.args[0], "upload.saveFilePart")
            self.assertEqual(rpc.await_args.kwargs["bytes"], b"data")

    async def test_big_files_use_big_parts_with_actual_total(self):
        with patch.object(self.net, "call", AsyncMock(return_value={"ok": True, "result": True})) as rpc:
            result = await self.net.upload_file(io.BytesIO(bytes(10 * 1024 * 1024 + 1)), concurrency=1)
        self.assertTrue(result["big"])
        self.assertEqual(result["parts"], 21)
        self.assertTrue(all(x.args == ("upload.saveBigFilePart",) and x.kwargs["file_total_parts"] == 21 for x in rpc.await_args_list))

    async def test_nonseekable_stream_short_reads_are_coalesced_and_final_count_is_known(self):
        class Stream:
            def __init__(self):
                self.source = io.BytesIO(b"a" * 1024 + b"z")
            def read(self, n):
                return self.source.read(min(n, 255))

        with patch.object(self.net, "call", AsyncMock(return_value={"ok": True, "result": True})) as rpc:
            result = await self.net.upload_file(Stream(), part_size=1024, concurrency=1)
        self.assertTrue(result["big"])
        self.assertEqual([x.kwargs["file_total_parts"] for x in rpc.await_args_list], [-1, 2])
        self.assertEqual([x.kwargs["bytes"] for x in rpc.await_args_list], [b"a" * 1024, b"z"])

    async def test_nonseekable_exact_boundary_has_empty_final_marker(self):
        stream = SimpleNamespace(read=io.BytesIO(b"x" * 1024).read)
        with patch.object(self.net, "call", AsyncMock(return_value={"ok": True, "result": True})) as rpc:
            result = await self.net.upload_file(stream, part_size=1024)
        self.assertEqual(result["parts"], 1)
        self.assertEqual([x.kwargs["file_total_parts"] for x in rpc.await_args_list], [-1, 1])
        self.assertEqual(rpc.await_args.args[0], "upload.saveBigFilePart")
        self.assertEqual(rpc.await_args.kwargs["bytes"], b"")

    async def test_charged_progress_tracks_server_confirmations_and_rejects_empty(self):
        from goygram.transports.charged import charged_upload

        conf = []
        progress = []
        async def call(*args, **kwargs):
            conf.append(len(kwargs["bytes"]))
            return {"ok": True, "result": True}

        sender = SimpleNamespace(call=call, close=AsyncMock())
        def record(done, total):
            progress.append((done, total))
            self.assertLessEqual(done, sum(conf))

        with patch("goygram.transports.charged._home_senders", AsyncMock(return_value=[sender])) as open_lanes:
            with self.assertRaises(ValueError):
                await charged_upload(self.net, io.BytesIO(b""), part_size=1024)
            with self.assertRaises(ValueError):
                await charged_upload(self.net, io.BytesIO(b"data"), part_size=3072)
            open_lanes.assert_not_awaited()
            result = await charged_upload(self.net, io.BytesIO(b"x" * 1024 + b"y"), part_size=1024, progress=record)
        self.assertEqual(result["parts"], 2)
        self.assertEqual(progress, [(1024, 1025), (1025, 1025)])
