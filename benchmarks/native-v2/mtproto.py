import asyncio
import hashlib
import io
import json
import logging
import os
import resource
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter_ns

PART = 128 << 10
TOTAL = 8 * PART
STATE = (12, 4, 1797000000, 5, 0)
LOCATION = {
    "_": "inputDocumentFileLocation",
    "id": 12345,
    "access_hash": 789,
    "file_reference": b"loopback",
    "thumb_size": "",
}


def cases():
    modes = [
        ("fresh-ping", (1,)),
        ("state-burst", (1, 8, 20, 48)),
        ("upload-memory", (1, 4, 8)),
        ("upload-disk", (1, 4, 8)),
        ("download-disk", (1,)),
        ("charged-download-disk", (1, 4, 8)),
        ("download-memory", (1,)),
    ]
    return {
        f"{mode}/c{slots}/{delay}ms": (mode, slots, delay)
        for delay in (0, 5, 20)
        for mode, widths in modes
        for slots in widths
    }


def schema_install(root):
    from goygram import ext
    from goygram.schema_manager import _load_schema, _schema_layer

    api = (root / "builtin_api.tl").read_text(encoding="utf-8")
    mtp = (root / "builtin_mtproto.tl").read_text(encoding="utf-8")
    layer = _schema_layer(api)
    if layer is None:
        raise ValueError("the fixture TL layer is not declared")
    _load_schema(ext, api, mtp, layer)
    return layer


def local_route(endpoint):
    from goygram.transports.mtproto import TELEGRAM_RSA_KEYS

    host, port = endpoint["address"].rsplit(":", 1)
    if host != "127.0.0.1" or endpoint["fixture_dh"] != "live" or int(endpoint["exponent"], 16) != 65537:
        raise ValueError("only a loopback server with fresh Diffie-Hellman is accepted")
    n = endpoint["fingerprint"]
    TELEGRAM_RSA_KEYS.clear()
    TELEGRAM_RSA_KEYS[n - (1 << 64) if n >= 1 << 63 else n] = int(endpoint["modulus"], 16)
    return host, int(port)


async def client(route, layer):
    from goygram.core.bus import Bus
    from goygram.transports.mtproto import MTNet

    net = MTNet(*route, Bus())
    net.layer = layer
    await net.ensure_auth_key()
    await net.ensure_reader()
    if not net.auth_key or len(net.auth_key) != 256:
        await net.close()
        raise RuntimeError("fresh authorization failed")
    return net


def quantile(samples, fraction):
    position = (len(samples) * fraction + 99) // 100
    return sorted(samples)[position - 1]


async def state_burst(net, slots):
    latencies = []

    async def get_state():
        started = perf_counter_ns()
        reply = await net.call("updates.getState")
        elapsed = perf_counter_ns() - started
        keys = ("pts", "qts", "date", "seq", "unread_count")
        if not reply["ok"] or tuple(reply["result"][key] for key in keys) != STATE:
            raise RuntimeError("the loopback state response did not match")
        latencies.append(elapsed)

    for offset in range(0, 96, slots):
        async with asyncio.TaskGroup() as queue:
            for _ in range(min(96 - offset, slots)):
                queue.create_task(get_state())
    return latencies


async def run(route, layer, mode, slots, iterations, destination):
    from goygram.transports.charged import charged_download

    if iterations < 1:
        raise ValueError("positive iteration count required")
    elapsed = 0
    samples = []
    net = None
    sizes = 0
    rpc = 0
    payload = b"".join(hashlib.shake_256(bytes([i])).digest(PART) for i in range(8))
    fingerprint = hashlib.sha256(payload).digest()
    source = destination / "source.bin"
    if mode == "upload-disk":
        source.write_bytes(payload)
    try:
        if mode != "fresh-ping":
            net = await client(route, layer)
        for index in range(iterations):
            started = perf_counter_ns()
            if mode == "fresh-ping":
                net = await client(route, layer)
                out = await net.call("ping", ping_id=index + 1)
                elapsed += perf_counter_ns() - started
                if not out["ok"] or out["result"]["ping_id"] != index + 1:
                    raise RuntimeError("loopback pong did not match")
                rpc += 1
                await net.close()
                net = None
            elif mode == "state-burst":
                samples.extend(await state_burst(net, slots))
                elapsed += perf_counter_ns() - started
                rpc += 96
            elif mode.startswith("upload-"):
                input_file = source if mode == "upload-disk" else payload
                out = await net.upload_file(input_file, part_size=PART, concurrency=slots, file_name="source.bin")
                elapsed += perf_counter_ns() - started
                if out.get("parts") != 8 or out.get("name") != "source.bin":
                    raise RuntimeError("the upload did not acknowledge the expected file")
                rpc += 8
                sizes += TOTAL
            else:
                target = io.BytesIO() if mode == "download-memory" else destination / "download.bin"
                if mode == "charged-download-disk":
                    count = await charged_download(net, LOCATION, target, size=TOTAL, part_size=PART, connections=slots)
                    rpc += 8
                else:
                    count = await net.download_file(LOCATION, target, limit=PART)
                    rpc += 9
                elapsed += perf_counter_ns() - started
                actual = target.getvalue() if isinstance(target, io.BytesIO) else target.read_bytes()
                if count != TOTAL or hashlib.sha256(actual).digest() != fingerprint:
                    raise RuntimeError("the downloaded file did not match the fixture SHA-256")
                sizes += count
        more = {"verified_rpcs": rpc, "client_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
        if samples:
            more.update({"rpc_p50_ns": quantile(samples, 50), "rpc_p95_ns": quantile(samples, 95)})
        if sizes:
            more["verified_bytes"] = sizes
        return {"elapsed_ns": elapsed, "operations": rpc if mode == "state-burst" else iterations, "metrics": more}
    finally:
        if net is not None:
            await net.close()


def main(fixture, schema, name, count=None):
    if name == "LIST":
        print(json.dumps(list(cases())))
        return
    mode, slots, delay = cases()[name]
    layer = schema_install(Path(schema))
    for key in tuple(os.environ):
        if key.lower() in {"http_proxy", "https_proxy", "all_proxy"}:
            del os.environ[key]
    with (
        tempfile.TemporaryDirectory() as workdir,
        subprocess.Popen(
            [fixture, "file-server", str(delay)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        ) as server,
    ):
        try:
            route = local_route(json.loads(server.stdout.readline()))
            result = asyncio.run(run(route, layer, mode, slots, int(count), Path(workdir)))
            server.stdin.write("stats\n")
            server.stdin.flush()
            if int(server.stdout.readline()) != result["metrics"]["verified_rpcs"]:
                raise RuntimeError("fixture request count did not match the validated operations")
            print(json.dumps(result))
        finally:
            if server.poll() is None:
                server.terminate()


if __name__ == "__main__":
    logging.basicConfig(level=logging.CRITICAL)
    main(*sys.argv[1:])
