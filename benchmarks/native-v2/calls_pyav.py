from __future__ import annotations

import io
import json
import runpy
import sys
from fractions import Fraction
from pathlib import Path
from time import perf_counter_ns

CASES = {
    "call-ogg-opus-container": ("ogg", "opus", "opus-51b", 48000),
    "call-ivf-vp8-container": ("ivf", "vp8", "vp8-3601b", 30),
    "call-ivf-vp9-container": ("ivf", "vp9", "vp9-3601b", 30),
}


def parse_args(argv):
    if argv == ["LIST"]:
        print(json.dumps(list(CASES)))
        return None
    if len(argv) != 2 or argv[0] not in CASES or int(argv[1]) < 1:
        raise SystemExit("usage: calls_pyav.py LIST | calls_pyav.py CASE ITERATIONS")
    return argv[0], int(argv[1])


def verify(condition, message):
    if not condition:
        raise RuntimeError(message)


def opus_template(av, packet):
    sink = io.BytesIO()
    with av.open(sink, mode="w", format="ogg") as mux:
        stream = mux.add_stream("opus", rate=48000)
        stream.cctx.layout = "stereo"
        frame = av.Packet(packet)
        frame.stream = stream
        frame.time_base = Fraction(1, 48000)
        frame.pts = frame.dts = 0
        frame.duration = 960
        mux.mux(frame)
    return av.open(io.BytesIO(sink.getvalue()), format="ogg")


def round_trip(av, fmt, codec, packet, rate, template):
    time_base = Fraction(1, rate)
    sink = io.BytesIO()
    with av.open(sink, mode="w", format=fmt) as mux:
        if fmt == "ivf":
            stream = mux.add_mux_stream(codec, rate=rate, width=640, height=360)
        else:
            stream = mux.add_stream_from_template(template.streams[0], opaque=True)
        stream.time_base = time_base
        frame = av.Packet(packet)
        frame.stream = stream
        frame.time_base = time_base
        frame.pts = frame.dts = 1 if fmt == "ivf" else 0
        frame.duration = 1 if fmt == "ivf" else 960
        mux.mux(frame)

    with av.open(io.BytesIO(sink.getvalue()), mode="r", format=fmt) as demux:
        stream = demux.streams[0]
        verify(stream.codec_context.name == codec and stream.time_base == time_base, "container metadata differs")
        if fmt == "ivf":
            verify((stream.cctx.width, stream.cctx.height) == (640, 360), "IVF size differs")
        else:
            verify(stream.cctx.channels == 2 and stream.cctx.sample_rate == 48000, "Opus format differs")

        frames = (value for value in demux.demux(stream) if value.size)
        decoded = next(frames, None)
        verify(decoded is not None and bytes(decoded) == packet, "packet differs")
        if fmt == "ivf":
            verify(decoded.pts == 1, "IVF timestamp differs")
        verify(next(frames, None) is None, "unexpected extra packet")


def main(argv):
    parsed = parse_args(argv)
    if parsed is None:
        return
    import av

    case, iterations = parsed
    fmt, codec, key, rate = CASES[case]
    source = runpy.run_path(str(Path(__file__).with_name("calls.py")))
    packet = source["PAYLOADS"][key][1]
    template = opus_template(av, packet) if fmt == "ogg" else None
    try:
        start = perf_counter_ns()
        for _ in range(iterations):
            round_trip(av, fmt, codec, packet, rate, template)
        elapsed = perf_counter_ns() - start
    finally:
        if template is not None:
            template.close()
    print(
        json.dumps(
            {
                "elapsed_ns": elapsed,
                "operations": iterations,
                "metrics": {"verified_bytes": len(packet) * iterations, "frames": iterations},
            }
        )
    )


if __name__ == "__main__":
    main(sys.argv[1:])

