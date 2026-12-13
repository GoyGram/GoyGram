import asyncio
import hashlib
import struct
import subprocess
import sys
import unittest
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from goygram import ext
from goygram.protocol.tl_core import kdf_msg
from goygram.transports._mtproto_engine import NativeStream
from goygram.transports.mtproto import MTNet


class NativeNetworkTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        peers = asyncio.Queue()
        self.peers = peers
        server = await asyncio.start_server(lambda r, w: peers.put_nowait((r, w)), "127.0.0.1", 0)
        self.addCleanup(server.close)
        host, port = server.sockets[0].getsockname()
        self.net = MTNet(host, port, None)
        with (
            patch.object(self.net, "proxy_cfg", return_value=None),
            patch("asyncio.open_connection", side_effect=AssertionError("unexpected Python client socket")),
        ):
            await asyncio.wait_for(self.net.boot(), 3)
        self.stream = self.net.wr
        self.assertIsInstance(self.stream, NativeStream)
        self.addCleanup(self.stream.close)
        self.reader, self.writer = await self.accept()

    async def accept(self):
        reader, writer = await asyncio.wait_for(self.peers.get(), 3)
        self.addCleanup(writer.close)
        self.assertEqual(await asyncio.wait_for(reader.readexactly(4), 3), b"\xee" * 4)
        return reader, writer

    async def test_authenticated_pong_and_tampered_packet(self):
        auth = bytes(range(256))
        key_id = hashlib.sha1(auth).digest()[-8:]
        session = b"session1"
        body = struct.pack("<Iqq", 0x347773C5, 4, 987)
        plain = b"salt1234" + session + struct.pack("<qii", 9, 0, len(body)) + body + b"x" * 12
        key = hashlib.sha256(auth[96:128] + plain).digest()[8:24]
        packet = key_id + key + ext.aes_ige_enc(plain, *kdf_msg(auth, key, False))
        frame = struct.pack("<I", len(packet)) + packet
        self.writer.write(frame[:-1] + bytes([frame[-1] ^ 1]) + frame)
        async with asyncio.timeout(3):
            self.assertEqual(await self.stream.receive(auth, key_id, session), ("rejected", None))
            kind, messages = await self.stream.receive(auth, key_id, session)
        self.assertEqual(kind, "messages")
        self.assertEqual(messages[0][-1], {"_": "pong", "msg_id": 4, "ping_id": 987})

    async def test_reject_unknown_rsa_key(self):
        task = asyncio.create_task(self.net.ensure_auth_key())
        try:
            async with asyncio.timeout(3):
                size = int.from_bytes(await self.reader.readexactly(4), "little")
                request = await self.reader.readexactly(size)
                self.assertEqual(request[20:24], struct.pack("<I", 0xBE7E8EF1))
                pq = struct.pack("<I", 0x05162463) + request[24:] + b"s" * 16 + b"\x01\x0f\0\0"
                pq += struct.pack("<IIq", 0x1CB5C415, 1, 42)
                self.writer.write(struct.pack("<IqqI", len(pq) + 20, 0, 9, len(pq)) + pq)
                with self.assertRaisesRegex(ConnectionError, "no trusted Telegram RSA key"):
                    await task
                self.assertIsNone(self.net.auth_key)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_reconnect_keeps_queued_frame(self):
        self.writer.close()
        self.assertEqual(await asyncio.wait_for(self.stream.receive(), 3), ("lost", 0))
        await self.stream.enqueue(self.stream.link.frame(b"\x04\0\0\0test"), (4,))
        self.assertEqual((await asyncio.wait_for(self.stream.receive(), 3))[0], "ready")
        reader, _ = await self.accept()
        self.assertEqual(await asyncio.wait_for(reader.readexactly(8), 3), b"\x04\0\0\0test")

    async def test_stalled_link_reconnects_once(self):
        await self.stream.enqueue(self.stream.link.frame(b"\x04\0\0\0test"), (4,))
        self.assertEqual(await asyncio.wait_for(self.reader.readexactly(8), 3), b"\x04\0\0\0test")
        self.stream.timed_out(4)
        self.stream.timed_out(4)
        self.assertEqual(await asyncio.wait_for(self.stream.receive(), 3), ("lost", 1))
        self.assertEqual(self.stream.lost(1), [4])
        self.assertEqual((await asyncio.wait_for(self.stream.receive(), 3))[0], "ready")
        await self.accept()

    async def test_direct_rx_batch_and_reconnect(self):
        auth = bytes(range(256))
        key_id = hashlib.sha1(auth).digest()[-8:]
        session = b"session1"

        def make_pong(msg_id, ping_id):
            body = struct.pack("<Iqq", 0x347773C5, msg_id, ping_id)
            plain = b"salt1234" + session + struct.pack("<qii", msg_id + 1, 0, len(body)) + body + b"x" * 12
            key = hashlib.sha256(auth[96:128] + plain).digest()[8:24]
            packet = key_id + key + ext.aes_ige_enc(plain, *kdf_msg(auth, key, False))
            return struct.pack("<I", len(packet)) + packet

        self.writer.write(make_pong(4, 101) + make_pong(8, 102))
        await self.writer.drain()
        seen = []
        async with asyncio.timeout(3):
            while len(seen) < 2:
                kind, payload = await self.stream.receive_batch(auth, key_id, session)
                self.assertEqual(kind, "messages")
                events, rejected = payload
                self.assertEqual(rejected, 0)
                seen.extend(item[-1]["ping_id"] for item in events)
        self.assertEqual(seen, [101, 102])
        self.writer.close()
        await self.writer.wait_closed()
        async with asyncio.timeout(3):
            self.assertEqual(await self.stream.receive_batch(auth, key_id, session), ("lost", 0))
            kind, _ = await self.stream.receive_batch(auth, key_id, session)
            self.assertEqual(kind, "ready")
            _, writer2 = await self.accept()
            writer2.write(make_pong(12, 103))
            await writer2.drain()
            kind, payload = await self.stream.receive_batch(auth, key_id, session)
            self.assertEqual(kind, "messages")
            events, rejected = payload
            self.assertEqual(rejected, 0)
            self.assertEqual(events[0][-1]["ping_id"], 103)

    async def test_authorize_retries_after_route_drop(self):
        task = asyncio.create_task(self.net.ensure_auth_key())
        try:
            async with asyncio.timeout(5):
                size = int.from_bytes(await self.reader.readexactly(4), "little")
                first = await self.reader.readexactly(size)
                self.assertEqual(first[20:24], struct.pack("<I", 0xBE7E8EF1))
                self.writer.close()
                await self.writer.wait_closed()
                reader2, writer2 = await self.accept()
                size2 = int.from_bytes(await reader2.readexactly(4), "little")
                second = await reader2.readexactly(size2)
                self.assertEqual(second[20:24], struct.pack("<I", 0xBE7E8EF1))
                self.assertNotEqual(first[24:], second[24:])
                pq = struct.pack("<I", 0x05162463) + second[24:] + b"s" * 16 + b"\x01\x0f\0\0"
                pq += struct.pack("<IIq", 0x1CB5C415, 1, 42)
                writer2.write(struct.pack("<IqqI", len(pq) + 20, 0, 9, len(pq)) + pq)
                await writer2.drain()
                with self.assertRaisesRegex(ConnectionError, "no trusted Telegram RSA key"):
                    await task
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_binary_websocket(self):
        from aiohttp import web
        from goygram.transports._mtproto_proxy import read_proxy_config

        async def echo(request):
            ws = web.WebSocketResponse(protocols=("binary",))
            await ws.prepare(request)
            async for msg in ws:
                if msg.data == b"\xee" * 4:
                    continue
                await ws.send_bytes(msg.data[:2])
                await ws.send_bytes(msg.data[2:])
                break
            return ws

        app = web.Application()
        app.router.add_get("/binary", echo)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        proxy = read_proxy_config(f"ws://127.0.0.1:{runner.addresses[0][1]}/binary")
        stream = NativeStream(ext._MTConnection, "example.test", 443, proxy, 2)
        try:
            async with asyncio.timeout(3):
                await stream.start()
                await stream.enqueue(stream.link.frame(b"\x04\0\0\0test"))
                self.assertEqual(await stream.receive(), ("handshake", b"test"))
        finally:
            stream.close()

    async def test_upload_retries_same_block_and_checksums_once(self):
        seen = {}
        payload = bytes(range(251)) * 17

        async def save(method, **fields):
            self.assertEqual(method, "upload.saveFilePart")
            part = fields["file_part"]
            block = fields["bytes"]
            self.assertIsInstance(block, ext._FileBlock)
            attempts = seen.setdefault(part, [])
            attempts.append((fields["file_id"], block))
            if part == 1 and len(attempts) == 1:
                raise ConnectionResetError()
            return {"result": True}

        with tempfile.TemporaryDirectory() as directory, patch.object(self.net, "call", save):
            path = Path(directory) / "upload"
            path.write_bytes(payload)
            result = await self.net.upload_file(path, part_size=1024, concurrency=3)
            self.assertEqual(result["md5"], hashlib.md5(payload).hexdigest())
            self.assertEqual(result["parts"], 5)
            self.assertEqual(seen[1][0], seen[1][1])
            self.assertEqual(b"".join(bytes(seen[i][0][1]) for i in range(5)), payload)

    async def test_native_download_to_disk(self):
        from goygram.transports.charged import charged_download

        auth = bytes(range(256))
        key_id = hashlib.sha1(auth).digest()[-8:]
        session = b"session1"
        content = bytes(range(256)) * 10
        calls = []

        async def call(method, **fields):
            offset = fields["offset"]
            self.assertTrue(fields["_disk_block"])
            calls.append(offset)
            chunk = content[offset : offset + fields["limit"]]
            req = offset + 4
            self.stream.files.add(req)
            body = struct.pack("<IqIII", 0xF35C6D01, req, 0x096A18D5, 0xAA963B05, 0)
            body += b"\xfe" + len(chunk).to_bytes(3, "little") + chunk
            plain = b"salt1234" + session + struct.pack("<qii", req + 1, 1, len(body)) + body
            plain += b"p" * (12 + (-(len(plain) + 12) % 16))
            key = hashlib.sha256(auth[96:128] + plain).digest()[8:24]
            packet = key_id + key + ext.aes_ige_enc(plain, *kdf_msg(auth, key, False))
            self.writer.write(struct.pack("<I", len(packet)) + packet)
            kind, events = await asyncio.wait_for(self.stream.receive(auth, key_id, session), 3)
            self.assertEqual(kind, "messages")
            result = events[0][-1]
            self.assertIsInstance(result["bytes"], ext._FileBlock)
            return {"result": result}

        with tempfile.TemporaryDirectory() as directory, patch.object(self.net, "call", call):
            path = Path(directory) / "download"
            await charged_download(self.net, {}, path, size=len(content), part_size=1024, connections=1)
            self.assertEqual(path.read_bytes(), content)
            self.assertEqual(calls, [0, 1024, 2048])

    async def test_disk_upload_wire_matches_tl(self):
        if __name__ != "__main__":
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-I",
                __file__,
                "NativeNetworkTests.test_disk_upload_wire_matches_tl",
                stderr=subprocess.PIPE,
            )
            _, errors = await asyncio.wait_for(proc.communicate(), 15)
            self.assertEqual(proc.returncode, 0, errors.decode())
            return
        ext.load_schema_tl(
            "---functions---\n"
            "upload.saveFilePart#b304a621 file_id:long file_part:int bytes:bytes = Bool;\n"
            "upload.saveBigFilePart#de7b673d file_id:long file_part:int file_total_parts:int bytes:bytes = Bool;",
            237,
        )
        auth = bytes(range(256))
        key_id = hashlib.sha1(auth).digest()[-8:]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "part"
            sizes = (1, 253, 254, 255, 524288)
            path.write_bytes(b"x" * sum(sizes))
            source = ext._DiskFile(path, False)
            try:
                for size in sizes:
                    block = source.read(size, True)
                    for method in ("upload.saveFilePart", "upload.saveBigFilePart"):
                        args = dict(file_id=9, file_part=0, bytes=block)
                        if method == "upload.saveBigFilePart":
                            args["file_total_parts"] = 2
                        frame = self.stream.link.rpc(auth, key_id, b"s" * 8, b"a" * 8, 4, 1, method, args, b"init")
                        await self.stream.enqueue(frame)
                        async with asyncio.timeout(3):
                            length = int.from_bytes(await self.reader.readexactly(4), "little")
                            packet = await self.reader.readexactly(length)
                        self.assertEqual(packet[:8], key_id)
                        plain = ext.aes_ige_dec(packet[24:], *kdf_msg(auth, packet[8:24], True))
                        self.assertEqual(hashlib.sha256(auth[88:120] + plain).digest()[8:24], packet[8:24])
                        args["bytes"] = b"x" * size
                        expected = b"init" + ext.serialize_method(method, args)
                        self.assertEqual(struct.unpack_from("<i", plain, 28)[0], len(expected))
                        self.assertEqual(plain[32 : 32 + len(expected)], expected)
                self.assertEqual(source.md5_hex(), hashlib.md5(path.read_bytes()).hexdigest())
            finally:
                source.close()


if __name__ == "__main__":
    unittest.main()
