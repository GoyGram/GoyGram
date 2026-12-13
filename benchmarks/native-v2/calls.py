from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from time import perf_counter_ns

PAYLOADS = {
    "opus-51b": ("opus", b"\xf8\xff\xfe" + bytes(range(48))),
    "opus-251b": ("opus", b"\xf8" + bytes(range(250))),
    "h264-4205b": (
        "h264",
        b"\x00\x00\x00\x01\x65" + bytes(i % 251 for i in range(4200)),
    ),
    "h264-32005b": (
        "h264",
        b"\x00\x00\x00\x01\x65" + bytes(i % 251 for i in range(32000)),
    ),
    "vp8-3601b": ("vp8", b"\x10" + bytes((i * 7) % 251 for i in range(3600))),
    "vp9-3601b": ("vp9", b"\x82" + bytes((i * 11) % 251 for i in range(3600))),
}
P2P = {f"call-p2p-{key}": payload for key, payload in PAYLOADS.items()}
GROUP = {
    f"call-group-{suffix}-{key}": (suffix, PAYLOADS[key])
    for suffix, keys in (
        ("srtp", tuple(PAYLOADS)),
        ("e2e", ("opus-51b", "opus-251b")),
    )
    for key in keys
}
SETUP = (
    "call-p2p-voice-setup",
    "call-p2p-video-setup",
    "call-group-srtp-setup",
    "call-group-e2e-setup",
)
AUX = (
    "call-conference-key-rotation",
    "call-p2p-encrypted-signaling",
    "call-presentation-rpc",
    "call-rtmp-publish",
    "call-rtmp-live-read-signaling",
    "call-ogg-opus-container",
    "call-ivf-vp8-container",
    "call-ivf-vp9-container",
)
CASES = (*SETUP, *P2P, *GROUP, *AUX)


def verify(condition, message):
    if not condition:
        raise RuntimeError(message)


def fixture():
    path = Path(__file__).resolve().parents[2] / "ci" / "calls_regressions.py"
    spec = importlib.util.spec_from_file_location("goygram_bench_call_fixture", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load call fixture: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def wait_for_active(first, second):
    async with asyncio.timeout(5):
        while first.state != "active" or second.state != "active":
            await asyncio.sleep(0.001)
    verify(
        first.shared_key is not None and first.shared_key == second.shared_key,
        "call keys differ",
    )
    verify(first.key_fingerprint == second.key_fingerprint, "call key fingerprints differ")
    verify(
        first.emoji_fingerprint == second.emoji_fingerprint,
        "call emoji fingerprints differ",
    )


@asynccontextmanager
async def p2p(f, video):
    broker = f._LoopbackPhoneBroker()
    left, right = broker.make_mt(101), broker.make_mt(202)
    caller, callee = f.CallManager(left, left.bus), f.CallManager(right, right.bus)
    broker.peers.update({101: caller, 202: callee})
    begin = perf_counter_ns()
    try:
        first = await caller.start_call(202, video=video)
        second = callee.calls[first.call_id]
        verify(
            first.state == "waiting" and second.state == "requested",
            "call accepted before opt-in",
        )
        await callee.accept_call(first.call_id, video=video)
        await wait_for_active(first, second)
        for own, peer in ((first, second), (second, first)):
            _, port = peer.session.local_addr()
            await peer.send_signaling(
                {
                    "ip": "127.0.0.1",
                    "port": port,
                    "ufrag": peer.local_ufrag,
                    "pwd": peer.local_pwd,
                }
            )
            value = await own.recv_signaling(timeout=3)
            verify(value.get("port") == port, "loopback signaling address mismatch")
        await asyncio.gather(first.wait_ready(timeout=5), second.wait_ready(timeout=5))
        verify(
            first.session.is_ready() and second.session.is_ready(),
            "UDP transport not ready",
        )
        yield first, second, perf_counter_ns() - begin
    finally:
        await asyncio.gather(caller.close(), callee.close())


@asynccontextmanager
async def group(f, e2e):
    broker = f._LoopbackPhoneBroker()
    mt = broker.make_mt(303)
    manager = f.CallManager(mt, mt.bus)
    sfu = f.ext._CallSession.new_server(
        bind_addr="127.0.0.1:0",
        local_ufrag="sfuu",
        local_pwd="sfupassword123456",
        audio_ssrc=77,
        video_ssrc=78,
    )
    loop = asyncio.get_running_loop()
    frames = asyncio.Queue()

    def poll():
        for frame in sfu.poll():
            frames.put_nowait(frame)

    fd = sfu.fd()
    if fd >= 0:
        loop.add_reader(fd, poll)
    begin = perf_counter_ns()
    try:
        await manager.create_group_call(-1001, title="Benchmark")
        broker.group_calls[90001]["sfu_addr"] = sfu.local_addr()
        call = await manager.join_group_call(-1001, video=True)
        await call.wait_ready(timeout=5)
        verify(sfu.is_ready(), "mock SFU UDP transport not ready")
        if e2e:
            secret = bytes(range(32))
            call.enable_e2e(secret)
            sfu.enable_conference_e2e(secret)
            block = bytes(44)
            verify(
                call.apply_chain_block(0, block) == sfu.apply_chain_block(0, block) == 1,
                "epoch mismatch",
            )
        yield call, sfu, frames, mt, perf_counter_ns() - begin
    finally:
        if fd >= 0:
            loop.remove_reader(fd)
        sfu.close()
        await manager.close()


def emit_frame(call, codec, packet, timestamp):
    sent = getattr(call, f"send_{codec}")(packet, timestamp)
    if codec == "opus":
        return 1
    verify(sent > 0, f"nothing sent for {codec}")
    return sent


def check_frame(frame, codec, body, timestamp):
    actual_codec, ssrc, ts, actual_body = frame
    verify(
        (actual_codec, ts, actual_body) == (codec, timestamp, body) and ssrc > 0,
        "media frame mismatch",
    )


async def frame_bench(f, case, n):
    udp_packets = 0
    if case in P2P:
        codec, packet = P2P[case]
        async with p2p(f, codec != "opus") as (sender, receiver, _):
            incoming = receiver.iter_frames()
            begin = perf_counter_ns()
            try:
                for index in range(1, n + 1):
                    ts = index * (960 if codec == "opus" else 3000)
                    udp_packets += emit_frame(sender, codec, packet, ts)
                    actual = await asyncio.wait_for(anext(incoming), 5)
                    check_frame(actual, codec, packet, ts)
                elapsed = perf_counter_ns() - begin
            finally:
                await incoming.aclose()
    else:
        mode, (codec, packet) = GROUP[case]
        async with group(f, mode == "e2e") as (sender, sfu, frames, _, _):
            begin = perf_counter_ns()
            for index in range(1, n + 1):
                ts = index * (960 if codec == "opus" else 3000)
                udp_packets += emit_frame(sender, codec, packet, ts)
                if sfu.fd() < 0:
                    async with asyncio.timeout(5):
                        while frames.empty():
                            for frame in sfu.poll():
                                frames.put_nowait(frame)
                            if frames.empty():
                                await asyncio.sleep(0.001)
                check_frame(await asyncio.wait_for(frames.get(), 5), codec, packet, ts)
            elapsed = perf_counter_ns() - begin
    return elapsed, {
        "verified_bytes": n * len(packet),
        "frames": n,
        "sent_rtp_packets": udp_packets,
    }


async def setup_bench(f, case, n):
    elapsed = 0
    for _ in range(n):
        if case.startswith("call-p2p"):
            async with p2p(f, "video" in case) as (_, _, sample):
                elapsed += sample
        else:
            async with group(f, "e2e" in case) as (_, _, _, _, sample):
                elapsed += sample
    return elapsed, {"connected_sessions": n}


async def signaling_bench(f, n):
    async with p2p(f, False) as (left, right, _):
        begin = perf_counter_ns()
        verified_bytes = 0
        for index in range(n):
            value = {
                "sequence": index,
                "media": {"muted": index % 2 == 0},
                "label": "test" * 16,
            }
            await left.send_signaling(value)
            verify(
                await right.recv_signaling(timeout=5) == value,
                "encrypted signaling payload mismatch",
            )
            verified_bytes += len(json.dumps(value, separators=(",", ":")).encode())
        return perf_counter_ns() - begin, {
            "verified_bytes": verified_bytes,
            "validated_messages": n,
        }


async def presentation_bench(f, n):
    async with group(f, False) as (call, _, _, mt, _):
        start_count = len(mt.calls_log)
        begin = perf_counter_ns()
        for _ in range(n):
            await call.join_presentation()
            await call.leave_presentation()
        actual = mt.calls_log[start_count:]
        expected = (
            "phone.joinGroupCallPresentation",
            "phone.leaveGroupCallPresentation",
        )
        verify(len(actual) == 2 * n, "presentation RPC count mismatch")
        for index, (method, fields) in enumerate(actual):
            verify(
                method == expected[index % 2] and fields["call"] == call.input_call(),
                "presentation RPC mismatch",
            )
            if index % 2 == 0:
                params = fields["params"]
                verify(
                    params.get("_") == "dataJSON" and isinstance(json.loads(params["data"]), dict),
                    "invalid presentation params",
                )
        elapsed = perf_counter_ns() - begin
    return elapsed, {"verified_rpcs": n * 2}


async def conference_bench(f, n):
    async with group(f, False) as (call, sfu, frames, _, _):
        secret = bytes(range(32))
        call.enable_e2e(secret)
        sfu.enable_conference_e2e(secret)
        previous = bytes(32)
        blocks = []
        for height in range(n):
            block = previous + height.to_bytes(8, "little") + bytes(4)
            blocks.append(block)
            previous = sha256(block).digest()

        begin = perf_counter_ns()
        for epoch, block in enumerate(blocks, 1):
            verify(
                call.apply_chain_block(0, block) == sfu.apply_chain_block(0, block) == epoch,
                "conference epoch mismatch",
            )
        elapsed = perf_counter_ns() - begin
        packet = PAYLOADS["opus-51b"][1]
        call.send_opus(packet, 960)
        if sfu.fd() < 0:
            async with asyncio.timeout(5):
                while frames.empty():
                    for frame in sfu.poll():
                        frames.put_nowait(frame)
                    if frames.empty():
                        await asyncio.sleep(0.001)
        check_frame(await asyncio.wait_for(frames.get(), 5), "opus", packet, 960)
        return elapsed, {
            "validated_peer_epochs": 2 * n,
            "verified_post_rotation_frames": 1,
        }


async def rtmp_publish_bench(f, n):
    server, port, received = await f._run_mock_rtmp_server()
    broker = f._LoopbackPhoneBroker()
    broker.rtmp_url = f"rtmp://127.0.0.1:{port}/live"
    broker.rtmp_key = "benchmark_fixture"
    mt = broker.make_mt(404)
    manager = f.CallManager(mt, mt.bus)
    video_nal = b"\x65\x88\x84\x21" * 42
    audio = b"\x21\x00\x49\x90" * 32
    try:
        await manager.create_group_call(-1002, rtmp_stream=True)
        async with await manager.start_rtmp_stream(-1002) as stream:
            await stream.send_h264_config(b"\x67\x42\x00\x1f", b"\x68\xce\x3c\x80")
            await stream.send_aac_config(b"\x11\x90")
            async with asyncio.timeout(5):
                while len(received) < 3:
                    await asyncio.sleep(0.0001)
            offset = len(received)
            begin = perf_counter_ns()
            for index in range(n):
                ts = index * 33
                await stream.send_h264_frame(ts, True, b"\x00\x00\x00\x01" + video_nal)
                await stream.send_aac_frame(ts, audio)
            async with asyncio.timeout(5):
                while len(received) < offset + 2 * n:
                    await asyncio.sleep(0)
            verify(len(received) == offset + 2 * n, "RTMP packet count mismatch")
            for index, (kind, payload) in enumerate(received[offset:]):
                expected_kind, body = (8, audio) if index % 2 else (9, video_nal)
                verify(
                    kind == expected_kind and payload.endswith(body),
                    "RTMP payload mismatch",
                )
            elapsed = perf_counter_ns() - begin
        return elapsed, {
            "verified_bytes": (len(audio) + len(video_nal)) * n,
            "verified_frames": 2 * n,
        }
    finally:
        await manager.close()
        server.close()
        await server.wait_closed()


async def rtmp_read_bench(f, n):
    broker = f._LoopbackPhoneBroker()
    mt = broker.make_mt(404)
    manager = f.CallManager(mt, mt.bus)
    packet = bytes(range(256)) * 16
    broker.stream_chunks = [packet] * n
    try:
        await manager.create_group_call(-1002, rtmp_stream=True)
        begin = perf_counter_ns()
        count = 0
        async for timestamp, body in manager.iter_live_stream(-1002):
            verify(
                timestamp == (count + 1) * 1000 and body == packet,
                "live segment mismatch",
            )
            count += 1
        verify(count == n, "live segment count mismatch")
        return perf_counter_ns() - begin, {
            "verified_bytes": len(packet) * n,
            "segments": n,
        }
    finally:
        await manager.close()


def container_bench(f, case, n):
    codec = "VP80" if "vp8" in case else "VP90"
    ogg = "ogg" in case
    packet = PAYLOADS["opus-51b"][1] if ogg else PAYLOADS["vp8-3601b" if codec == "VP80" else "vp9-3601b"][1]
    begin = perf_counter_ns()
    for _ in range(n):
        if ogg:
            writer = f.ext._OggOpusWriter(2)
            writer.write_packet(packet, 960)
            reader = f.ext._OggOpusReader.from_bytes(writer.finish_bytes())
            verify(
                reader.channels() == 2 and reader.next_packet() == packet,
                "Ogg round trip mismatch",
            )
            verify(reader.next_packet() is None, "Ogg trailing data")
        else:
            writer = f.ext._IvfWriter(codec, 640, 360, 30, 1)
            writer.write_frame(1, packet)
            reader = f.ext._IvfReader.from_bytes(writer.finish_bytes())
            verify(
                reader.codec() == codec and reader.next_frame() == (1, packet),
                "IVF round trip mismatch",
            )
            verify(reader.next_frame() is None, "IVF trailing data")
    return perf_counter_ns() - begin, {"verified_bytes": len(packet) * n, "frames": n}


async def run(case, n):
    f = fixture()
    if case in SETUP:
        return await setup_bench(f, case, n)
    if case in P2P or case in GROUP:
        return await frame_bench(f, case, n)
    if case == "call-conference-key-rotation":
        return await conference_bench(f, n)
    if case == "call-p2p-encrypted-signaling":
        return await signaling_bench(f, n)
    if case == "call-presentation-rpc":
        return await presentation_bench(f, n)
    if case == "call-rtmp-publish":
        return await rtmp_publish_bench(f, n)
    if case == "call-rtmp-live-read-signaling":
        return await rtmp_read_bench(f, n)
    return container_bench(f, case, n)


def main():
    args = sys.argv[1:]
    if args == ["LIST"]:
        print(json.dumps(CASES))
        return
    if len(args) != 2 or args[0] not in CASES:
        raise SystemExit("usage: calls.py LIST | calls.py CASE ITERATIONS")
    n = int(args[1])
    if n < 1:
        raise SystemExit("ITERATIONS must be positive")
    elapsed, metrics = asyncio.run(run(args[0], n))
    verify(elapsed > 0, "empty timing interval")
    print(json.dumps({"elapsed_ns": elapsed, "operations": n, "metrics": metrics}))


if __name__ == "__main__":
    main()
