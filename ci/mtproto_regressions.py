import asyncio
import gzip
import io
import json
import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import md5, sha1, sha256
from unittest.mock import AsyncMock, Mock, patch

from goygram import ext
from goygram.protocol.tl_core import kdf_msg, tl_bytes
from goygram.transports.mtproto import MTNet


class FastPaths(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.net = MTNet("127.0.0.1", 1, None)

    async def test_progress_cursor_flushes_latest_state_on_close(self):
        with TemporaryDirectory() as d:
            path = Path(d) / "cursor.json"
            net = MTNet("127.0.0.1", 1, None, cursor_path=path)
            net.update_cursor({"pts": 1})
            net.update_cursor({"pts": 3, "channels": {5: 12}})
            net.update_cursor({"pts": 2})
            self.assertFalse(path.exists())
            self.assertEqual(net.get_cursor()["pts"], 3)
            await net.close()
            self.assertEqual(json.loads(path.read_text()), {"pts": 3, "channels": {"5": 12}})

    async def test_progress_cursor_flushes_while_open(self):
        with TemporaryDirectory() as d:
            path = Path(d) / "cursor.json"
            net = MTNet("127.0.0.1", 1, None, cursor_path=path)
            net.update_cursor({"seq": 1})
            net.update_cursor({"seq": 2})
            await asyncio.sleep(0.12)
            self.assertEqual(json.loads(path.read_text()), {"seq": 2})
            await net.close()

    def test_entity_cache_dirties_only_when_entities_change(self):
        flush = Mock()
        self.net.entity_flush_hook = flush
        self.net._dispatch_updates({"ok": True, "result": {"_": "boolTrue"}})
        self.assertFalse(self.net.entity_cache_dirty)
        flush.assert_not_called()
        self.net._dispatch_updates({"ok": True, "result": {"users": [{"id": 1, "username": "fixture"}]}})
        self.assertTrue(self.net.entity_cache_dirty)
        flush.assert_called_once_with()

    async def test_receive_batch_wakes_all_rpcs_before_publishing_updates(self):
        from goygram.core.bus import Bus

        bus = Bus()
        self.net.bus = bus
        self.net.auth_key = b"k" * 256
        loop = asyncio.get_running_loop()
        order = []
        futures = [loop.create_future(), loop.create_future()]
        replies = [
            {"ok": True, "result": {"_": "updateShortSentMessage", "id": msg, "pts": msg + 8}}
            for msg in (4, 8)
        ]
        for req, fut in zip((4, 8), futures):
            self.net.pending[req] = (fut, {"act": "messages.sendMessage"}, None, None)
            fut.add_done_callback(lambda _, req=req: order.append(("rpc", req)))

        async def consume():
            for _ in range(2):
                frame = await bus.fetch()
                self.assertEqual(frame["data"]["update_type"], "updateShortSentMessage")
                order.append(("event", frame["data"]["msg_id"]))

        consumer = asyncio.create_task(consume())
        await asyncio.sleep(0)
        frames = [(seq, 1, struct.pack("<IqI", 0xf35c6d01, req, 0x9015e101)) for seq, req in ((17, 4), (21, 8))]
        self.net.buf.extend(self.net.pack(bytes(32)))
        with patch("goygram.transports.mtproto.rx", Mock(mtproto_open=Mock(side_effect=frames))), patch.object(self.net, "_parse_rpc_result", side_effect=replies):
            self.net._consume_received(bytes(32))
        self.assertEqual(self.net.get_cursor()["pts"], 16)
        self.assertEqual([fut.result() for fut in futures], replies)
        self.assertEqual(bus.q.qsize(), 2)
        await asyncio.wait_for(consumer, 0.5)
        self.assertEqual(order, [("rpc", 4), ("rpc", 8), ("event", 4), ("event", 8)])

    async def test_receive_batch_keeps_bounded_bus_fifo(self):
        from goygram.core.bus import Bus

        bus = Bus(maxsize=1)
        self.net.bus = bus
        await bus.push("mt", {"kind": "one"})
        with patch.object(self.net, "_handle_encrypted_packet", side_effect=lambda _: self.net._dispatch_update({"_": "two"})):
            self.net._consume_received(bytes(32))
        self.assertEqual((await bus.fetch())["data"]["kind"], "one")
        self.assertEqual((await asyncio.wait_for(bus.fetch(), 0.5))["data"]["update_type"], "two")

    def test_receive_batch_tolerates_a_closed_event_queue(self):
        from goygram.core.bus import Bus

        bus = Bus()
        self.net.bus = bus
        bus.q.shutdown()
        with patch.object(self.net, "_handle_encrypted_packet", side_effect=lambda _: self.net._dispatch_update({"_": "updateExample"})):
            self.net._consume_received(bytes(32))
        self.assertIsNone(self.net._rx_events)

    def test_native_rpc_seal_matches_separate_encoding(self):
        auth = bytes(range(256))
        auth_id = sha1(auth).digest()[-8:]
        salt, session = b"salt1234", b"session1"
        random_padding = bytes(range(27))
        spec = ("updates.getState", {})
        body = ext.serialize_method(*spec)
        pad_len = 12 + (-(32 + len(body) + 12) % 16)
        want = ext.mtproto_seal(auth, auth_id, salt, session, 24, 5, body, random_padding[:pad_len])
        have = ext.mtproto_seal_rpc(auth, auth_id, salt, session, 24, 5, *spec, random_padding)
        self.assertEqual(have, want)
        with self.assertRaisesRegex(ValueError, "unknown method"):
            ext.mtproto_seal_rpc(auth, auth_id, salt, session, 24, 5, "fixture.noSuchMethod", {}, random_padding)

    def test_native_frames_split_partial_replies_and_keep_control_frames(self):
        auth = bytes(range(256))
        auth_id = sha1(auth).digest()[-8:]
        session = b"session1"
        def frame(msg_id, body):
            padding = b"p" * (12 + (-(32 + len(body) + 12) % 16))
            plain = b"salt1234" + session + struct.pack("<qii", msg_id, 1, len(body)) + body + padding
            key_id = sha256(auth[96:128] + plain).digest()[8:24]
            key, iv = kdf_msg(auth, key_id, False)
            wire = auth_id + key_id + ext.aes_ige_enc(plain, key, iv)
            return struct.pack("<I", len(wire)) + wire
        control = frame(17, b"ctrl")
        reply = frame(21, struct.pack("<Iq", 0xf35c6d01, 8) + b"data")
        bad = reply[:-1] + bytes([reply[-1] ^ 1])
        cut = control + bad + reply[:-4]
        used, decoded, rejected = ext.mtproto_open_frames(cut, auth, auth_id, session)
        self.assertEqual(used, len(control) + len(bad))
        self.assertEqual(rejected, 1)
        self.assertEqual(decoded, [(17, 1, None, False, b"ctrl")])
        used, decoded, rejected = ext.mtproto_open_frames(cut[used:] + reply[-4:], auth, auth_id, session)
        self.assertEqual((used, rejected), (len(reply), 0))
        self.assertEqual(decoded, [(21, 1, 8, False, b"data")])
        batch = control * 65
        used, decoded, rejected = ext.mtproto_open_frames(batch, auth, auth_id, session)
        self.assertEqual((used, rejected, len(decoded)), (64 * len(control), 0, 64))
        self.assertEqual(ext.mtproto_open_frames(batch[used:], auth, auth_id, session), (len(control), [(17, 1, None, False, b"ctrl")], 0))


    async def test_native_receive_preserves_partial_frames_for_next_read(self):
        reader = asyncio.StreamReader()
        self.net.rd = reader
        self.net.auth_key = b"k" * 256
        first = self.net.pack(bytes(32))
        second = self.net.pack(bytes(40))

        def decode(data, auth, key_id, session):
            self.assertEqual(auth, self.net.auth_key)
            if data == first + second[:5]:
                return len(first), [(17, 1, None, False, b"one!")], 0
            if data == second:
                return len(second), [(21, 1, None, False, b"two!")], 0
            return 0, [], 0

        reader.feed_data(first + second[:5])
        with patch("goygram.transports.mtproto.rx", Mock(mtproto_open_frames=decode)), patch.object(self.net, "_consume_message") as consume:
            await self.net._read_native_batch()
            self.assertEqual(self.net.buf, second[:5])
            reader.feed_data(second[5:])
            await self.net._read_native_batch()
        self.assertEqual([call.args for call in consume.call_args_list], [(b"one!", 17, 1), (b"two!", 21, 1)])
        self.assertFalse(self.net.buf)

    def test_tl_long_preserves_signed_unsigned_and_hex_wire_values(self):
        expected = struct.pack("<IQQ", 3723011404, 7, 2**64 - 1)
        for value in (-1, 2**64 - 1, "ffffffffffffffff", bytes.fromhex("ffffffffffffffff")):
            self.assertEqual(ext.serialize_constructor("inputPeerUser", {"user_id": 7, "access_hash": value}), expected)

    def test_tl_flags_preserve_shared_flag_validation(self):
        expected = struct.pack("<II", 2904898936, 1)
        self.assertEqual(ext.serialize_constructor("codeSettings", {"allow_flashcall": True}), expected)
        with self.assertRaisesRegex(ValueError, "missing field app_sandbox"):
            ext.serialize_constructor("codeSettings", {"token": "x"})
        full = struct.pack("<II", 2904898936, 256) + tl_bytes(b"x") + struct.pack("<I", 0xbc799737)
        self.assertEqual(ext.serialize_constructor("codeSettings", {"token": "x", "app_sandbox": False}), full)

    async def test_single_frame_does_not_enter_partial_buffer(self):
        raw = self.net.pack(b"abcd")
        self.net.rd = asyncio.StreamReader()
        self.net.rd.feed_data(raw)
        with patch.object(self.net, "cut", side_effect=AssertionError("unexpected buffered path")):
            self.assertEqual(await self.net.read_packet(), b"abcd")
        self.assertFalse(self.net.buf)

    async def test_reader_preserves_split_frame_and_following_frame(self):
        combined = self.net.pack(b"abcdefgh") + self.net.pack(b"ijkl")
        reader = asyncio.StreamReader()
        self.net.rd = reader
        reader.feed_data(combined[:7])
        loop = asyncio.get_running_loop()
        loop.call_soon(reader.feed_data, combined[7:])
        self.assertEqual(await self.net.read_packet(), b"abcdefgh")
        self.assertEqual(await self.net.read_packet(), b"ijkl")

    async def test_rpc_timeout_drops_the_pending_request(self):
        self.net.auth_key = b"x"
        with patch("goygram.transports.mtproto._RPC_TIMEOUT", 0.01), patch.object(self.net, "ensure_reader", AsyncMock()), patch.object(self.net, "send", AsyncMock()):
            with self.assertRaisesRegex(TimeoutError, "no response for act=help.getConfig"):
                await self.net._rpc_call("help.getConfig")
        self.assertFalse(self.net.pending)

    def test_split_and_batched_frames(self):
        one = self.net.pack(b"abcd")
        two = self.net.pack(b"efghijkl")
        self.net.buf.extend(one + two[:5])
        self.assertEqual(self.net.cut(1), [b"abcd"])
        self.assertEqual(self.net.cut(), [])
        self.assertEqual(self.net.buf, two[:5])
        self.net.buf.extend(two[5:] + one)
        self.assertEqual(self.net.cut(), [b"efghijkl", b"abcd"])
        self.assertFalse(self.net.buf)

    def test_decodes_ordinary_rpc_once(self):
        parsed = {"_": "updateShortSentMessage", "id": 12}
        decoder = Mock(return_value=parsed)
        with patch("goygram.transports.mtproto.rx", Mock(deserialize_constructor=decoder)):
            body = bytes.fromhex("01e11590") + bytes(16)
            self.assertEqual(self.net._parse_rpc_result(body), {"ok": True, "result": parsed})
            decoder.assert_called_once_with(body)
            decoder.reset_mock()
            packed = struct.pack("<I", 0x3072CFA1) + tl_bytes(gzip.compress(body))
            self.assertEqual(self.net._parse_rpc_result(packed), {"ok": True, "result": parsed})
            decoder.assert_called_once_with(body)

    def test_auth_specific_results_still_work(self):
        with patch("goygram.transports.mtproto.rx", Mock(deserialize_constructor=Mock(return_value={"_": "auth.sentCode", "phone_code_hash": "fixture"}))):
            self.assertEqual(self.net._parse_rpc_result(bytes(8)), {"ok": True, "phone_code_hash": "fixture"})
        with patch("goygram.transports.mtproto.rx", Mock(deserialize_constructor=Mock(side_effect=ValueError))):
            reply = struct.pack("<Ii", 0x44747e9a, 0)
            self.assertEqual(self.net._parse_rpc_result(reply), {"ok": True, "auth_key": b""})

    def test_key_id_changes_on_session_rotation(self):
        one = b"a" * 256
        two = b"b" * 256
        self.assertEqual(self.net._authorization_key_id(one), sha1(one).digest()[-8:])
        self.assertEqual(self.net._authorization_key_id(two), sha1(two).digest()[-8:])

    def test_native_seal_matches_previous_wire_bytes(self):
        auth = bytes(range(256))
        auth_id = sha1(auth).digest()[-8:]
        salt, session = b"salt1234", b"session1"
        for n in (0, 16, 1016, 131072):
            body = b"x" * n
            padding = b"p" * (12 + (-(32 + n + 12) % 16))
            plaintext = salt + session + struct.pack("<qii", 16, 3, n) + body + padding
            key_id = sha256(auth[88:120] + plaintext).digest()[8:24]
            key, iv = kdf_msg(auth, key_id, True)
            sealed = auth_id + key_id + ext.aes_ige_enc(plaintext, key, iv)
            expected = struct.pack("<I", len(sealed)) + sealed
            self.assertEqual(ext.mtproto_seal(auth, auth_id, salt, session, 16, 3, body, padding), expected)
        with self.assertRaises(ValueError):
            ext.mtproto_seal(auth, auth_id, salt, session, 16, 3, b"", b"x" * 16 + b"y")

    def test_native_open_authenticates_session_and_body(self):
        auth = bytes(range(256))
        auth_id = sha1(auth).digest()[-8:]
        session = b"session1"

        def packet(body, length):
            padding = b"p" * (12 + (-(32 + len(body) + 12) % 16))
            plain = b"salt1234" + session + struct.pack("<qii", 17, 1, length) + body + padding
            key_id = sha256(auth[96:128] + plain).digest()[8:24]
            key, iv = kdf_msg(auth, key_id, False)
            return auth_id + key_id + ext.aes_ige_enc(plain, key, iv)

        wire = packet(b"data", 4)
        self.assertEqual(ext.mtproto_open(wire, auth, auth_id, session), (17, 1, b"data"))
        with self.assertRaisesRegex(ValueError, "session id"):
            ext.mtproto_open(wire, auth, auth_id, b"session2")
        with self.assertRaisesRegex(ValueError, "auth key id"):
            ext.mtproto_open(wire, auth, bytes(8), session)
        with self.assertRaisesRegex(ValueError, "msg_key"):
            ext.mtproto_open(wire[:-1] + bytes([wire[-1] ^ 1]), auth, auth_id, session)
        with self.assertRaisesRegex(ValueError, "body length"):
            ext.mtproto_open(packet(b"data", -1), auth, auth_id, session)
        with self.assertRaisesRegex(ValueError, "body length"):
            ext.mtproto_open(packet(b"data", 10000), auth, auth_id, session)
        with self.assertRaisesRegex(ValueError, "packet length"):
            ext.mtproto_open(wire[:-1], auth, auth_id, session)

    async def test_upload_keeps_the_window_bounded_and_checksums_in_order(self):
        data = b"".join(bytes([i]) * 1024 for i in range(10)) + b"last"
        received = {}
        progress = []
        active = peak = 0

        async def call(method, *, file_id, file_part, bytes):
            nonlocal active, peak
            self.assertEqual(method, "upload.saveFilePart")
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0.002 if file_part % 2 == 0 else 0.001)
                received[file_part] = bytes
                return {"ok": True, "result": True}
            finally:
                active -= 1

        self.net.call = call
        result = await self.net.upload_file(io.BytesIO(data), part_size=1024, progress=lambda sent, total: progress.append(sent))
        self.assertEqual(peak, 4)
        self.assertEqual(result["parts"], 11)
        self.assertEqual(result["md5"], md5(data).hexdigest())
        self.assertEqual(b"".join(received[i] for i in range(11)), data)
        self.assertEqual(len(progress), 11)
        self.assertEqual(progress, sorted(progress))
        self.assertEqual(progress[-1], len(data))

    async def test_upload_failure_cancels_other_parts(self):
        active = 0

        async def call(method, *, file_id, file_part, bytes):
            nonlocal active
            active += 1
            try:
                await asyncio.sleep(0)
                if file_part == 0:
                    return {"ok": True, "result": False}
                await asyncio.Event().wait()
            finally:
                active -= 1

        self.net.call = call
        with self.assertRaisesRegex(RuntimeError, "upload.saveFilePart failed"):
            await self.net.upload_file(io.BytesIO(b"x" * 8192), part_size=1024)
        self.assertEqual(active, 0)

    async def test_cancel_after_retry_removes_remapped_pending_entry(self):
        self.net.auth_key = b"k" * 256
        started = asyncio.Event()

        async def send(obj, req_msg_id):
            entry = self.net.pending.pop(req_msg_id)
            new_id = req_msg_id + 4
            self.net.pending[new_id] = entry
            self.net._retry_msg_ids[entry[0]] = new_id
            started.set()
            await asyncio.Event().wait()

        async def ensure_reader():
            pass

        self.net.send = send
        self.net.ensure_reader = ensure_reader
        task = asyncio.create_task(self.net._rpc_call("help.getConfig"))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(self.net.pending)
        self.assertFalse(self.net._retry_msg_ids)


if __name__ == "__main__":
    unittest.main()
