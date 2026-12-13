from __future__ import annotations

import asyncio
import json
import runpy
import sys
from fractions import Fraction
from pathlib import Path
from time import perf_counter_ns

CASE = "call-rtmp-publish-through-close"
VIDEO = b"\x65\x88\x84\x21" * 42
AUDIO = b"\x21\x00\x49\x90" * 32
SPS = b"\x67\x42\x00\x1f"
PPS = b"\x68\xce\x3c\x80"
AAC = b"\x11\x90"
TIMESCALE = Fraction(1, 1000)
KEY = "benchmark_fixture"


def verify(condition, message):
    if not condition:
        raise RuntimeError(message)


async def until(condition):
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.0001)


def create_pyav(port):
    import av

    output = av.open(
        f"rtmp://127.0.0.1:{port}/live/{KEY}",
        mode="w",
        format="flv",
        options={"flvflags": "no_duration_filesize", "rtmp_live": "live", "flush_packets": "1"},
        timeout=4,
    )
    try:
        video = output.add_stream("libx264", rate=30)
        video.cctx.width, video.cctx.height = 1280, 720
        video.cctx.pix_fmt = "yuv420p"
        video.cctx.flags |= av.codec.context.Flags.global_header
        audio = output.add_stream("aac", rate=48000)
        audio.cctx.layout = "stereo"
        output.start_encoding()
        return output, video, audio
    except BaseException:
        output.close()
        raise


def publish_pyav(state, iterations):
    import av

    output, video, audio = state
    try:
        for i in range(iterations):
            for stream, data, duration in (
                (video, b"\x00\x00\x00\x01" + VIDEO, 33),
                (audio, AUDIO, 21),
            ):
                packet = av.Packet(data)
                packet.stream = stream
                packet.time_base = TIMESCALE
                packet.pts = packet.dts = i * 33
                packet.duration = duration
                packet.is_keyframe = True
                output.mux(packet)
    finally:
        output.close()


def frames_received(received):
    return [
        (kind, data)
        for kind, data in received
        if kind in (8, 9) and len(data) >= 2 and data[1] == 1
    ]


def valid_config(received):
    return {kind for kind, data in received if kind in (8, 9) and len(data) >= 2 and data[1] == 0} == {8, 9}


async def run(backend, iterations):
    native = runpy.run_path(str(Path(__file__).with_name("calls.py")))
    fixture = native["fixture"]()
    server, port, received = await fixture._run_mock_rtmp_server()
    manager = None
    try:
        if backend == "pyav":
            pyav = await asyncio.to_thread(create_pyav, port)
            await until(lambda: valid_config(received))
            begin = perf_counter_ns()
            await asyncio.to_thread(publish_pyav, pyav, iterations)
        else:
            broker = fixture._LoopbackPhoneBroker()
            broker.rtmp_url = f"rtmp://127.0.0.1:{port}/live"
            broker.rtmp_key = KEY
            mt = broker.make_mt(404)
            manager = fixture.CallManager(mt, mt.bus)
            await manager.create_group_call(-1002, rtmp_stream=True)
            stream = await manager.start_rtmp_stream(-1002)
            async with stream:
                await stream.send_h264_config(SPS, PPS)
                await stream.send_aac_config(AAC)
                await until(lambda: valid_config(received))
                begin = perf_counter_ns()
                for i in range(iterations):
                    await stream.send_h264_frame(i * 33, True, b"\x00\x00\x00\x01" + VIDEO)
                    await stream.send_aac_frame(i * 33, AUDIO)

        await until(lambda: len(frames_received(received)) >= 2 * iterations)
        frames = frames_received(received)
        verify(len(frames) == 2 * iterations, "incorrect count of RTMP media tags")
        for index, (kind, data) in enumerate(frames):
            if index % 2:
                verify(kind == 8 and data == b"\xaf\x01" + AUDIO, "AAC RTMP payload mismatch")
            else:
                prefix = b"\x17\x01\x00\x00\x00" + len(VIDEO).to_bytes(4, "big")
                verify(kind == 9 and data == prefix + VIDEO, "H.264 RTMP keyframe payload mismatch")
        return {
            "elapsed_ns": perf_counter_ns() - begin,
            "operations": iterations,
            "metrics": {"verified_bytes": (len(VIDEO) + len(AUDIO)) * iterations, "verified_frames": 2 * iterations},
        }
    finally:
        if manager is not None:
            await manager.close()
        server.close()
        await server.wait_closed()


def main(args):
    if len(args) == 2 and args[1] == "LIST":
        print(json.dumps([CASE]))
        return
    if len(args) != 3 or args[0] not in {"pyav", "goygram"} or args[1] != CASE or int(args[2]) < 1:
        raise SystemExit("usage: calls_rtmp.py goygram|pyav LIST | goygram|pyav CASE ITERATIONS")
    print(json.dumps(asyncio.run(run(args[0], int(args[2])))))


if __name__ == "__main__":
    main(sys.argv[1:])

