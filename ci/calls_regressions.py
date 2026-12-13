from __future__ import annotations

import asyncio
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from typing import Any

from goygram import ext
from goygram.calls import CallManager, RtmpStream
from goygram.client import GoyGram
from goygram.transports._mtproto_auth import _TELEGRAM_DH_PRIME

_TEST_P = _TELEGRAM_DH_PRIME.to_bytes(256, "big")
_TEST_G = 3


class _FakeBus:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def put(self, event: dict[str, Any]) -> None:
        self.events.append(event)


class _LoopbackPhoneBroker:
    def __init__(self) -> None:
        self.peers: dict[int, CallManager] = {}
        self.next_call_id = 1000
        self.calls: dict[int, dict[str, Any]] = {}
        self.group_calls: dict[int, dict[str, Any]] = {}
        self.rtmp_url = ""
        self.rtmp_key = ""
        self.stream_chunks: list[bytes] = []

    def make_mt(self, uid: int) -> _FakeMT:
        return _FakeMT(self, uid)


class _FakeMT:
    def __init__(self, broker: _LoopbackPhoneBroker, uid: int) -> None:
        self.broker = broker
        self.uid = uid
        self.bus = _FakeBus()
        self.calls_log: list[tuple[str, dict[str, Any]]] = []

    def emit_update(self, event: dict[str, Any]) -> None:
        self.bus.put(event)

    async def resolve_peer(self, target: Any) -> bytes:
        uid = int(target)
        if uid < 0:
            return ext.serialize_constructor("inputPeerChannel", {"channel_id": abs(uid), "access_hash": 777})
        return ext.serialize_constructor("inputPeerUser", {"user_id": uid, "access_hash": uid * 13})

    async def call(self, method: str, **kw: Any) -> dict[str, Any]:
        self.calls_log.append((method, kw))
        if method == "messages.getDhConfig":
            return {
                "_": "messages.dhConfig",
                "g": _TEST_G,
                "p": _TEST_P,
                "version": 1,
                "random": os.urandom(256),
            }
        if method == "phone.requestCall":
            cid = self.broker.next_call_id
            self.broker.next_call_id += 1
            callee = int(kw["user_id"]["user_id"])
            rec = {
                "id": cid,
                "access_hash": cid * 17,
                "admin_id": self.uid,
                "participant_id": callee,
                "g_a_hash": bytes(kw["g_a_hash"]),
                "video": bool(kw.get("video", False)),
            }
            self.broker.calls[cid] = rec
            if callee in self.broker.peers:
                self.broker.peers[callee].handle_update(
                    {
                        "_": "updatePhoneCall",
                        "phone_call": {
                            "_": "phoneCallRequested",
                            "id": cid,
                            "access_hash": rec["access_hash"],
                            "admin_id": self.uid,
                            "participant_id": callee,
                            "g_a_hash": rec["g_a_hash"],
                            "video": rec["video"],
                        },
                    }
                )
            return {
                "_": "phone.phoneCall",
                "phone_call": {
                    "_": "phoneCallWaiting",
                    "id": cid,
                    "access_hash": rec["access_hash"],
                    "admin_id": self.uid,
                    "participant_id": callee,
                    "video": rec["video"],
                },
            }
        if method == "phone.acceptCall":
            cid = int(kw["peer"]["id"])
            rec = self.broker.calls[cid]
            g_b = bytes(kw["g_b"])
            rec["g_b"] = g_b
            admin = self.broker.peers[rec["admin_id"]]
            admin.handle_update(
                {
                    "_": "updatePhoneCall",
                    "phone_call": {
                        "_": "phoneCallAccepted",
                        "id": cid,
                        "access_hash": rec["access_hash"],
                        "admin_id": rec["admin_id"],
                        "participant_id": rec["participant_id"],
                        "g_b": g_b,
                    },
                }
            )
            return {"_": "phone.phoneCall", "phone_call": {"_": "phoneCallAccepted", "id": cid}}
        if method == "phone.confirmCall":
            cid = int(kw["peer"]["id"])
            rec = self.broker.calls[cid]
            g_a = bytes(kw["g_a"])
            fp = int(kw["key_fingerprint"])
            callee = self.broker.peers[rec["participant_id"]]
            callee.handle_update(
                {
                    "_": "updatePhoneCall",
                    "phone_call": {
                        "_": "phoneCall",
                        "id": cid,
                        "access_hash": rec["access_hash"],
                        "admin_id": rec["admin_id"],
                        "participant_id": rec["participant_id"],
                        "g_a_or_b": g_a,
                        "key_fingerprint": fp,
                        "connections": [],
                    },
                }
            )
            return {
                "_": "phone.phoneCall",
                "phone_call": {
                    "_": "phoneCall",
                    "id": cid,
                    "access_hash": rec["access_hash"],
                    "admin_id": rec["admin_id"],
                    "participant_id": rec["participant_id"],
                    "g_a_or_b": rec["g_b"],
                    "key_fingerprint": fp,
                    "connections": [],
                },
            }
        if method == "phone.sendSignalingData":
            cid = int(kw["peer"]["id"])
            rec = self.broker.calls[cid]
            other = rec["participant_id"] if self.uid == rec["admin_id"] else rec["admin_id"]
            self.broker.peers[other].handle_update(
                {
                    "_": "updatePhoneCallSignalingData",
                    "phone_call_id": cid,
                    "data": bytes(kw["data"]),
                }
            )
            return {"_": "boolTrue"}
        if method == "phone.discardCall":
            cid = int(kw["peer"]["id"])
            rec = self.broker.calls.get(cid)
            if rec is not None:
                other = rec["participant_id"] if self.uid == rec["admin_id"] else rec["admin_id"]
                if other in self.broker.peers:
                    self.broker.peers[other].handle_update(
                        {
                            "_": "updatePhoneCall",
                            "phone_call": {"_": "phoneCallDiscarded", "id": cid},
                        }
                    )
            return {"_": "updates", "updates": []}
        if method == "phone.createGroupCall":
            cid = 90001
            self.broker.group_calls[cid] = {"id": cid, "access_hash": 55555, "sfu_addr": None}
            return {
                "_": "updates",
                "updates": [{"_": "updateGroupCall", "call": {"_": "groupCall", "id": cid, "access_hash": 55555}}],
            }
        if method == "channels.getFullChannel":
            gc = self.broker.group_calls[90001]
            return {
                "_": "messages.chatFull",
                "full_chat": {
                    "_": "channelFull",
                    "call": {"_": "inputGroupCall", "id": gc["id"], "access_hash": gc["access_hash"]},
                },
            }
        if method == "phone.joinGroupCall":
            gc = self.broker.group_calls[90001]
            host, port = gc["sfu_addr"]
            transport_json = json.dumps(
                {
                    "transport": {
                        "ufrag": "sfuu",
                        "pwd": "sfupassword123456",
                        "candidates": [{"protocol": "udp", "ip": host, "port": port}],
                    }
                }
            )
            return {
                "_": "updates",
                "updates": [
                    {
                        "_": "updateGroupCallConnection",
                        "params": {"_": "dataJSON", "data": transport_json},
                    }
                ],
            }
        if method in (
            "phone.joinGroupCallPresentation",
            "phone.leaveGroupCallPresentation",
            "phone.leaveGroupCall",
            "phone.discardGroupCall",
        ):
            return {"_": "updates", "updates": []}
        if method == "phone.getGroupCallStreamRtmpUrl":
            return {"_": "phone.groupCallStreamRtmpUrl", "url": self.broker.rtmp_url, "key": self.broker.rtmp_key}
        if method == "phone.getGroupCallStreamChannels":
            return {
                "_": "phone.groupCallStreamChannels",
                "channels": [{"_": "groupCallStreamChannel", "channel": 1, "scale": 0, "last_timestamp_ms": 1000}],
            }
        if method == "upload.getFile":
            assert kw["location"]["video_quality"] == 0
            if self.broker.stream_chunks:
                chunk = self.broker.stream_chunks.pop(0)
            else:
                chunk = b""
            return {"_": "upload.file", "bytes": chunk}
        raise AssertionError(f"unexpected method: {method}")


def _amf0_str(s: str) -> bytes:
    raw = s.encode("utf-8")
    return b"\x02" + struct.pack(">H", len(raw)) + raw


def _amf0_num(n: float) -> bytes:
    return b"\x00" + struct.pack(">d", n)


def _amf0_obj(props: dict[str, str]) -> bytes:
    out = bytearray(b"\x03")
    for k, v in props.items():
        kb = k.encode("utf-8")
        out.extend(struct.pack(">H", len(kb)))
        out.extend(kb)
        out.extend(_amf0_str(v))
    out.extend(b"\x00\x00\x09")
    return bytes(out)


def _rtmp_chunk0(csid: int, msg_type: int, stream_id: int, payload: bytes) -> bytes:
    hdr = bytearray()
    hdr.append(csid & 0x3F)
    hdr.extend(b"\x00\x00\x00")
    hdr.extend(len(payload).to_bytes(3, "big"))
    hdr.append(msg_type)
    hdr.extend(stream_id.to_bytes(4, "little"))
    return bytes(hdr) + payload


async def _run_mock_rtmp_server() -> tuple[asyncio.Server, int, list[tuple[int, bytes]]]:
    received: list[tuple[int, bytes]] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            c0 = await reader.readexactly(1)
            if c0 != b"\x03":
                return
            c1 = await reader.readexactly(1536)
            writer.write(b"\x03" + bytes(1536) + c1)
            await writer.drain()
            await reader.readexactly(1536)
            in_chunk_size = 128
            streams: dict[int, dict[str, Any]] = {}
            while True:
                b0 = await reader.read(1)
                if not b0:
                    break
                fmt = (b0[0] >> 6) & 3
                csid = b0[0] & 0x3F
                st = streams.setdefault(csid, {"len": 0, "type": 0, "sid": 0, "buf": bytearray()})
                if fmt == 0:
                    h = await reader.readexactly(11)
                    st["len"] = int.from_bytes(h[3:6], "big")
                    st["type"] = h[6]
                    st["sid"] = int.from_bytes(h[7:11], "little")
                    st["buf"] = bytearray()
                elif fmt == 1:
                    h = await reader.readexactly(7)
                    st["len"] = int.from_bytes(h[3:6], "big")
                    st["type"] = h[6]
                    st["buf"] = bytearray()
                elif fmt == 2:
                    await reader.readexactly(3)
                    st["buf"] = bytearray()
                rem = st["len"] - len(st["buf"])
                take = min(rem, in_chunk_size)
                if take > 0:
                    st["buf"].extend(await reader.readexactly(take))
                if len(st["buf"]) < st["len"]:
                    continue
                payload = bytes(st["buf"])
                st["buf"] = bytearray()
                mtype = st["type"]
                if mtype == 1 and len(payload) >= 4:
                    in_chunk_size = int.from_bytes(payload[:4], "big") & 0x7FFF_FFFF
                elif mtype == 20:
                    if b"connect" in payload[:16]:
                        resp = (
                            _amf0_str("_result")
                            + _amf0_num(1.0)
                            + b"\x05"
                            + _amf0_obj({"code": "NetConnection.Connect.Success"})
                        )
                        writer.write(_rtmp_chunk0(3, 20, 0, resp))
                        await writer.drain()
                    elif b"createStream" in payload[:20]:
                        txn = 3.0 if b"FCPublish" not in payload else 2.0
                        pos = 1 + 2 + struct.unpack(">H", payload[1:3])[0]
                        if payload[pos] == 0:
                            txn = struct.unpack(">d", payload[pos + 1 : pos + 9])[0]
                        resp = _amf0_str("_result") + _amf0_num(txn) + b"\x05" + _amf0_num(1.0)
                        writer.write(_rtmp_chunk0(3, 20, 0, resp))
                        await writer.drain()
                    elif b"publish" in payload[:16]:
                        resp = (
                            _amf0_str("onStatus")
                            + _amf0_num(0.0)
                            + b"\x05"
                            + _amf0_obj({"level": "status", "code": "NetStream.Publish.Start"})
                        )
                        writer.write(_rtmp_chunk0(3, 20, 1, resp))
                        await writer.drain()
                    elif b"deleteStream" in payload[:20]:
                        break
                elif mtype in (8, 9, 18):
                    received.append((mtype, payload))
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port, received


class CallsRegressions(unittest.IsolatedAsyncioTestCase):
    async def test_lazy_calls_not_initialized_on_client_creation(self) -> None:
        app = GoyGram(bot_token="123:test", bot_offset_path="/dev/null", offline_schema=True)
        self.assertIsNone(app.core._calls)
        await app.close()

    async def test_p2p_e2e_call_no_auto_accept_dtls_srtp_all_codecs(self) -> None:
        broker = _LoopbackPhoneBroker()
        mt_a = broker.make_mt(101)
        mt_b = broker.make_mt(202)
        mgr_a = CallManager(mt_a, mt_a.bus)
        mgr_b = CallManager(mt_b, mt_b.bus)
        broker.peers[101] = mgr_a
        broker.peers[202] = mgr_b

        try:
            alice = await mgr_a.start_call(202, video=True)
            self.assertEqual(alice.state, "waiting")
            req_events = [e for e in mt_b.bus.events if e.get("type") == "call_request"]
            self.assertEqual(len(req_events), 1)
            self.assertEqual(req_events[0]["call_id"], alice.call_id)
            bob = mgr_b.calls[alice.call_id]
            self.assertEqual(bob.state, "requested")
            self.assertIsNone(bob.shared_key)

            await mgr_b.accept_call(alice.call_id, video=True)
            for _ in range(40):
                if alice.state == "active" and bob.state == "active":
                    break
                await asyncio.sleep(0.01)

            self.assertEqual(alice.state, "active")
            self.assertEqual(bob.state, "active")
            self.assertIsNotNone(alice.shared_key)
            self.assertEqual(alice.shared_key, bob.shared_key)
            self.assertEqual(alice.key_fingerprint, bob.key_fingerprint)
            self.assertEqual(len(alice.emoji_fingerprint), 4)
            self.assertEqual(alice.emoji_fingerprint, bob.emoji_fingerprint)

            _, b_port = bob.session.local_addr()
            _, a_port = alice.session.local_addr()
            await bob.send_signaling(
                {"ip": "127.0.0.1", "port": b_port, "ufrag": bob.local_ufrag, "pwd": bob.local_pwd}
            )
            await alice.send_signaling(
                {"ip": "127.0.0.1", "port": a_port, "ufrag": alice.local_ufrag, "pwd": alice.local_pwd}
            )
            sig_a = await alice.recv_signaling(timeout=2.0)
            sig_b = await bob.recv_signaling(timeout=2.0)
            self.assertEqual(sig_a["port"], b_port)
            self.assertEqual(sig_b["port"], a_port)

            await asyncio.gather(alice.wait_ready(timeout=5.0), bob.wait_ready(timeout=5.0))
            self.assertTrue(alice.session.is_ready())
            self.assertTrue(bob.session.is_ready())

            opus_pkt = b"\xf8\xff\xfe" + os.urandom(48)
            alice.send_opus(opus_pkt, 960, marker=True)
            h264_frame = b"\x00\x00\x00\x01" + bytes([0x65]) + bytes(i % 251 for i in range(4200))
            alice.send_h264(h264_frame, 90000)
            vp8_frame = bytes([0x10]) + bytes((i * 7) % 251 for i in range(3600))
            alice.send_vp8(vp8_frame, 93000)
            vp9_frame = bytes([0x82]) + bytes((i * 11) % 251 for i in range(3600))
            alice.send_vp9(vp9_frame, 96000)

            got: dict[str, bytes] = {}
            async for codec, _ssrc, _ts, payload in bob.iter_frames():
                got[codec] = payload
                if len(got) == 4:
                    break
            self.assertEqual(got["opus"], opus_pkt)
            self.assertEqual(got["h264"], h264_frame)
            self.assertEqual(got["vp8"], vp8_frame)
            self.assertEqual(got["vp9"], vp9_frame)

            ogg_w = ext._OggOpusWriter(2)
            ogg_w.write_packet(b"\xf8\x11\x22\x33", 960)
            ogg_w.write_packet(b"\xf8\x44\x55\x66", 960)
            sent_ogg = await alice.play_ogg_opus(ogg_w.finish_bytes(), realtime=False)
            self.assertEqual(sent_ogg, 2)

            ivf_w = ext._IvfWriter("VP90", 320, 240, 30, 1)
            ivf_w.write_frame(0, b"\x82\xaa\xbb\xcc\xdd")
            sent_ivf = await alice.play_ivf(ivf_w.finish_bytes(), realtime=False)
            self.assertEqual(sent_ivf, 1)

            bob.request_keyframe(1234)
            await alice.discard(reason="hangup", duration=12)
            self.assertEqual(alice.state, "discarded")
            self.assertEqual(bob.state, "discarded")
        finally:
            await mgr_a.close()
            await mgr_b.close()

    async def test_group_call_sfu_e2e_conference_chain_blocks(self) -> None:
        broker = _LoopbackPhoneBroker()
        mt = broker.make_mt(303)
        mgr = CallManager(mt, mt.bus)
        sfu = ext._CallSession.new_server(
            bind_addr="127.0.0.1:0",
            local_ufrag="sfuu",
            local_pwd="sfupassword123456",
            audio_ssrc=77,
            video_ssrc=78,
        )
        sfu_loop = asyncio.get_running_loop()
        sfu_frames: list[tuple[str, int, int, bytes]] = []
        sfu_fd = sfu.fd()
        if sfu_fd >= 0:
            sfu_loop.add_reader(sfu_fd, lambda: sfu_frames.extend(sfu.poll()))

        try:
            await mgr.create_group_call(-1001, title="Test Voice")
            broker.group_calls[90001]["sfu_addr"] = sfu.local_addr()
            gc = await mgr.join_group_call(-1001, mute=False, video=True)
            await gc.wait_ready(timeout=5.0)
            self.assertTrue(sfu.is_ready())

            secret = os.urandom(32)
            gc.enable_e2e(secret)
            sfu.enable_conference_e2e(secret)

            blk1 = bytes(32) + bytes(12)
            mgr.handle_update(
                {
                    "_": "updateGroupCallChainBlocks",
                    "call": gc.input_call(),
                    "sub_chain_id": 0,
                    "blocks": [blk1],
                }
            )
            self.assertEqual(gc.e2e_epoch, 1)
            self.assertEqual(sfu.apply_chain_block(0, blk1), 1)

            mgr.handle_update(
                {
                    "_": "updateGroupCallParticipants",
                    "call": gc.input_call(),
                    "participants": [{"_": "groupCallParticipant", "source": 555, "left": False}],
                }
            )
            self.assertIn(555, gc.participants)

            sample = b"\xf8\xaa\xbb\xcc\xdd\xee"
            gc.send_opus(sample, 1920, marker=True)
            for _ in range(40):
                if sfu_frames:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(len(sfu_frames), 1)
            self.assertEqual(sfu_frames[0][0], "opus")
            self.assertEqual(sfu_frames[0][3], sample)

            await gc.join_presentation()
            await gc.leave_presentation()
            await gc.leave()
            await mgr.discard_group_call(-1001)
        finally:
            if sfu_fd >= 0:
                sfu_loop.remove_reader(sfu_fd)
            sfu.close()
            await mgr.close()

    async def test_containers_and_optional_opus(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ogg_path = Path(td) / "voice.ogg"
            w = ext._OggOpusWriter.create(ogg_path, 1)
            p1 = b"\xf8\x01\x02\x03\x04"
            p2 = b"\xf8\x05\x06\x07\x08\x09"
            w.write_packet(p1, 960)
            w.write_packet(p2, 960)
            w.finish_file()

            r = ext._OggOpusReader.open(ogg_path)
            self.assertEqual(r.channels(), 1)
            self.assertEqual(r.sample_rate(), 48000)
            self.assertEqual(r.next_packet(), p1)
            self.assertEqual(r.next_packet(), p2)
            self.assertIsNone(r.next_packet())

        ivf_w = ext._IvfWriter("VP80", 640, 360, 30, 1)
        ivf_w.write_frame(1, b"\x10\x20\x30")
        ivf_w.write_frame(2, b"\x11\x21\x31\x41")
        ivf_r = ext._IvfReader.from_bytes(ivf_w.finish_bytes())
        self.assertEqual(ivf_r.codec(), "VP80")
        self.assertEqual(ivf_r.width(), 640)
        self.assertEqual(ivf_r.height(), 360)
        self.assertEqual(ivf_r.next_frame(), (1, b"\x10\x20\x30"))
        self.assertEqual(ivf_r.next_frame(), (2, b"\x11\x21\x31\x41"))
        self.assertIsNone(ivf_r.next_frame())

        avail = ext._OpusCodec.available()
        self.assertIsInstance(avail, bool)
        if avail:
            codec = ext._OpusCodec(48000, 1)
            pcm = b"\x00\x00" * 960
            enc = codec.encode_pcm16(pcm)
            self.assertGreater(len(enc), 0)
            dec = codec.decode_pcm16(enc, 960)
            self.assertEqual(len(dec), len(pcm))

    async def test_rtmp_publisher_and_live_stream_reader(self) -> None:
        server, port, received = await _run_mock_rtmp_server()
        broker = _LoopbackPhoneBroker()
        broker.rtmp_url = f"rtmp://127.0.0.1:{port}/live"
        broker.rtmp_key = "secret_stream_key"
        broker.stream_chunks = [b"chunk-one", b"chunk-two"]
        mt = broker.make_mt(404)
        mgr = CallManager(mt, mt.bus)
        try:
            await mgr.create_group_call(-1002, rtmp_stream=True)
            async with await mgr.start_rtmp_stream(-1002, width=1280, height=720, fps=30.0) as stream:
                self.assertIsInstance(stream, RtmpStream)
                await stream.send_h264_config(b"\x67\x42\x00\x1f", b"\x68\xce\x3c\x80")
                await stream.send_h264_frame(33, True, b"\x00\x00\x00\x01\x65\x88\x84\x21")
                await stream.send_aac_config(b"\x11\x90")
                await stream.send_aac_frame(33, b"\x21\x00\x49\x90")
            await asyncio.sleep(0.05)
            types = [t for t, _ in received]
            self.assertIn(18, types)
            self.assertIn(9, types)
            self.assertIn(8, types)

            chunks = [item async for item in mgr.iter_live_stream(-1002)]
            self.assertEqual(chunks, [(1000, b"chunk-one"), (2000, b"chunk-two")])
        finally:
            await mgr.close()
            server.close()
            await server.wait_closed()


if __name__ == "__main__":
    unittest.main()
