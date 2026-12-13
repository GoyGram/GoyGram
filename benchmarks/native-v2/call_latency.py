import asyncio
import json
import runpy
import sys
from pathlib import Path
from time import perf_counter_ns

CALL = runpy.run_path(str(Path(__file__).with_name("calls.py")))
P2P = CALL["P2P"]
GROUP = CALL["GROUP"]
DUPLEX = {
    "call-p2p-duplex-opus": ("opus-251b", "opus-51b"),
    "call-p2p-duplex-h264": ("h264-4205b", "h264-32005b"),
    "call-p2p-duplex-mixed": ("opus-251b", "h264-4205b"),
}
CASES = {f"{name}-delivery": name for name in (*P2P, *GROUP, *DUPLEX)}


def nearest_rank(values, percentile):
    return sorted(values)[(len(values) * percentile + 99) // 100 - 1]


def media_metrics(latencies, delivered, wire_packets, checked_bytes):
    variation = [abs(b - a) for a, b in zip(latencies, latencies[1:])] or [0]
    return {
        "verified_bytes": checked_bytes,
        "verified_frames": delivered,
        "sent_rtp_packets": wire_packets,
        "undelivered_frames": 0,
        "delivery_p50_ns": nearest_rank(latencies, 50),
        "delivery_p95_ns": nearest_rank(latencies, 95),
        "delivery_p99_ns": nearest_rank(latencies, 99),
        "delivery_delta_p95_ns": nearest_rank(variation, 95),
    }


async def one_direction(fixture, name, n):
    latencies = []
    packets = 0
    check_frame = CALL["check_frame"]
    emit_frame = CALL["emit_frame"]
    if name in P2P:
        codec, packet = P2P[name]
        async with CALL["p2p"](fixture, codec != "opus") as (sender, receiver, _):
            incoming = receiver.iter_frames()
            batch = perf_counter_ns()
            try:
                for i in range(1, n + 1):
                    ts = i * (960 if codec == "opus" else 3000)
                    begin = perf_counter_ns()
                    packets += emit_frame(sender, codec, packet, ts)
                    check_frame(await asyncio.wait_for(anext(incoming), 5), codec, packet, ts)
                    latencies.append(perf_counter_ns() - begin)
                elapsed = perf_counter_ns() - batch
            finally:
                await incoming.aclose()
    else:
        mode, (codec, packet) = GROUP[name]
        async with CALL["group"](fixture, mode == "e2e") as (sender, sfu, frames, _, _):
            batch = perf_counter_ns()
            for i in range(1, n + 1):
                ts = i * (960 if codec == "opus" else 3000)
                begin = perf_counter_ns()
                packets += emit_frame(sender, codec, packet, ts)
                if sfu.fd() < 0:
                    async with asyncio.timeout(5):
                        while frames.empty():
                            for frame in sfu.poll():
                                frames.put_nowait(frame)
                            if frames.empty():
                                await asyncio.sleep(0.001)
                check_frame(await asyncio.wait_for(frames.get(), 5), codec, packet, ts)
                latencies.append(perf_counter_ns() - begin)
            elapsed = perf_counter_ns() - batch
    return elapsed, media_metrics(latencies, n, packets, n * len(packet))


async def duplex(fixture, name, n):
    first, second = (CALL["PAYLOADS"][key] for key in DUPLEX[name])
    first_codec, first_packet = first
    second_codec, second_packet = second
    latencies = []
    packets = 0
    any_video = first_codec != "opus" or second_codec != "opus"

    async def verify(incoming, codec, data, ts, start):
        frame = await asyncio.wait_for(anext(incoming), 5)
        CALL["check_frame"](frame, codec, data, ts)
        return perf_counter_ns() - start

    async with CALL["p2p"](fixture, any_video) as (left, right, _):
        left_rx = left.iter_frames()
        right_rx = right.iter_frames()
        batch = perf_counter_ns()
        try:
            for i in range(1, n + 1):
                left_ts = i * (960 if first_codec == "opus" else 3000)
                right_ts = i * (960 if second_codec == "opus" else 3000) + 10
                sent_left = perf_counter_ns()
                packets += CALL["emit_frame"](left, first_codec, first_packet, left_ts)
                sent_right = perf_counter_ns()
                packets += CALL["emit_frame"](right, second_codec, second_packet, right_ts)
                result = await asyncio.gather(
                    verify(right_rx, first_codec, first_packet, left_ts, sent_left),
                    verify(left_rx, second_codec, second_packet, right_ts, sent_right),
                )
                latencies.append(max(result))
            elapsed = perf_counter_ns() - batch
        finally:
            await left_rx.aclose()
            await right_rx.aclose()
    return elapsed, media_metrics(latencies, 2 * n, packets, n * (len(first_packet) + len(second_packet)))


def main(args):
    if args == ["LIST"]:
        print(json.dumps(list(CASES)))
        return
    name = CASES[args[0]]
    n = int(args[1])
    if n < 1:
        raise ValueError("ITERATIONS must be positive")
    fixture = CALL["fixture"]()
    operation = duplex if name in DUPLEX else one_direction
    elapsed, metrics = asyncio.run(operation(fixture, name, n))
    print(json.dumps({"elapsed_ns": elapsed, "operations": n, "metrics": metrics}))


if __name__ == "__main__":
    main(sys.argv[1:])
