import asyncio
import hashlib
import io
import json
import logging
import os
import resource
import runpy
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter_ns

from rsa import PublicKey
from telethon import TelegramClient, connection, functions, types
from telethon.crypto import aes, rsa
from telethon.network import MTProtoSender
from telethon.sessions import MemorySession

BASE = runpy.run_path(str(Path(__file__).parents[1] / "mtproto.py"))
PART, TOTAL, STATE = (BASE[key] for key in ("PART", "TOTAL", "STATE"))
LOCATION = types.InputDocumentFileLocation(12345, 789, b"loopback", "")


def route(endpoint):
    host, port = endpoint["address"].rsplit(":", 1)
    if host != "127.0.0.1" or endpoint["fixture_dh"] != "live" or int(endpoint["exponent"], 16) != 65537:
        raise ValueError("the benchmark accepts only the fresh-key loopback fixture")
    key = PublicKey(int(endpoint["modulus"], 16), 65537)
    if rsa._compute_fingerprint(key) & ((1 << 64) - 1) != endpoint["fingerprint"]:
        raise RuntimeError("local test RSA identity mismatch")
    rsa._server_keys.clear()
    rsa.add_key(key.save_pkcs1(), old=False)
    return host, int(port)


def holder(host, port):
    session = MemorySession()
    session.set_dc(2, host, port)
    return TelegramClient(
        session, 1, "local-fixture",
        connection=connection.ConnectionTcpIntermediate,
        connection_retries=0,
        auto_reconnect=False,
    )


async def connect(client, host, port, shared_key=None):
    if shared_key is None:
        sender = client._sender
        if sender.auth_key:
            raise RuntimeError("fresh authorization unexpectedly has a key")
    else:
        sender = MTProtoSender(shared_key, loggers=client._log, retries=0, auto_reconnect=False)
    link = client._connection(host, port, 2, loggers=client._log)
    if not await sender.connect(link) or not sender.auth_key or len(sender.auth_key.key) != 256:
        await sender.disconnect()
        raise RuntimeError("local authorization failed")
    return sender


async def state_burst(sender, width):
    latencies = []

    async def once():
        start = perf_counter_ns()
        reply = await sender.send(functions.updates.GetStateRequest())
        elapsed = perf_counter_ns() - start
        fields = (reply.pts, reply.qts, int(reply.date.timestamp()), reply.seq, reply.unread_count)
        if not isinstance(reply, types.updates.State) or fields != STATE:
            raise RuntimeError("the encrypted state reply did not match")
        latencies.append(elapsed)

    for offset in range(0, 96, width):
        async with asyncio.TaskGroup() as queue:
            for _ in range(min(96 - offset, width)):
                queue.create_task(once())
    return latencies


async def upload(sender, mode, width, path, payload):
    file_id = secrets.randbelow((1 << 62) - 124) + 124

    async def send(index, data):
        if await sender.send(functions.upload.SaveFilePartRequest(file_id, index, data)) is not True:
            raise RuntimeError("the loopback server did not acknowledge a file part")

    if mode == "upload-disk":
        handle = await asyncio.to_thread(path.open, "rb")
    else:
        handle = io.BytesIO(payload)
    try:
        for index in range(0, 8, width):
            async with asyncio.TaskGroup() as queue:
                for i in range(index, min(8, index + width)):
                    chunk = await asyncio.to_thread(handle.read, PART) if mode == "upload-disk" else handle.read(PART)
                    if len(chunk) != PART:
                        raise RuntimeError("unexpected file part size")
                    queue.create_task(send(i, chunk))
    finally:
        if mode == "upload-disk":
            await asyncio.to_thread(handle.close)
        else:
            handle.close()


async def get_chunk(sender, index):
    reply = await sender.send(functions.upload.GetFileRequest(LOCATION, index * PART, PART))
    if not isinstance(reply, types.upload.File):
        raise RuntimeError("unexpected file reply")
    if len(reply.bytes) != (PART if index < 8 else 0):
        raise RuntimeError("the fixture returned an incorrect chunk length")
    return reply.bytes


async def download(client, home, host, port, mode, width, output_path):
    parallel = mode == "charged-download-disk"
    in_memory = mode == "download-memory"
    handle = io.BytesIO() if in_memory else await asyncio.to_thread(output_path.open, "wb")
    auxiliary = []

    async def append(chunk):
        if in_memory:
            handle.write(chunk)
        else:
            await asyncio.to_thread(handle.write, chunk)

    try:
        await append(await get_chunk(home, 0))
        if parallel and width > 1:
            shared = home.auth_key
            tasks = [asyncio.create_task(connect(client, host, port, shared)) for _ in range(min(width, 7))]
            try:
                auxiliary.extend(await asyncio.gather(*tasks))
            except BaseException:
                for task in tasks:
                    task.cancel()
                results = await asyncio.gather(*tasks, return_exceptions=True)
                auxiliary.extend(r for r in results if isinstance(r, MTProtoSender))
                raise
        links = auxiliary or [home]
        upper = 8 if parallel else 9
        for offset in range(1, upper, len(links)):
            parts = await asyncio.gather(*(get_chunk(link, i) for i, link in zip(range(offset, upper), links)))
            for data in parts:
                await append(data)
        if in_memory:
            return handle.getvalue()
    finally:
        try:
            if auxiliary:
                await asyncio.gather(*(link.disconnect() for link in auxiliary))
        finally:
            if in_memory:
                handle.close()
            else:
                await asyncio.to_thread(handle.close)


async def run(host, port, mode, width, iterations, directory):
    if not aes.cryptg:
        raise RuntimeError("the pinned cryptg backend was not loaded")
    elapsed = 0
    samples = []
    calls = 0
    byte_count = 0
    home = None
    content = b"".join(hashlib.shake_256(bytes([i])).digest(PART) for i in range(8))
    fingerprint = hashlib.sha256(content).digest()
    source = directory / "source.bin"
    target = directory / "download.bin"
    if mode == "upload-disk":
        source.write_bytes(content)
    try:
        if mode != "fresh-ping":
            client = holder(host, port)
            home = await connect(client, host, port)
        for i in range(iterations):
            start = perf_counter_ns()
            if mode == "fresh-ping":
                client = holder(host, port)
                home = await connect(client, host, port)
                result = await home.send(functions.PingRequest(i + 1))
                elapsed += perf_counter_ns() - start
                if not isinstance(result, types.Pong) or result.ping_id != i + 1:
                    raise RuntimeError("the first pong did not match")
                await home.disconnect()
                home = None
                calls += 1
            elif mode == "state-burst":
                samples.extend(await state_burst(home, width))
                elapsed += perf_counter_ns() - start
                calls += 96
            elif mode.startswith("upload-"):
                await upload(home, mode, width, source, content)
                elapsed += perf_counter_ns() - start
                calls += 8
                byte_count += TOTAL
            else:
                result = await download(client, home, host, port, mode, width, target)
                elapsed += perf_counter_ns() - start
                output = target.read_bytes() if result is None else result
                if len(output) != TOTAL or hashlib.sha256(output).digest() != fingerprint:
                    raise RuntimeError("the downloaded file did not match the SHA-256")
                calls += 8 if mode == "charged-download-disk" else 9
                byte_count += len(output)
        metrics = {"verified_rpcs": calls, "client_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
        if samples:
            metrics.update(rpc_p50_ns=BASE["quantile"](samples, 50), rpc_p95_ns=BASE["quantile"](samples, 95))
        if byte_count:
            metrics["verified_bytes"] = byte_count
        return {"elapsed_ns": elapsed, "operations": calls if samples else iterations, "metrics": metrics}
    finally:
        if home is not None:
            await home.disconnect()


def main(fixture, name, count=None):
    cases = BASE["cases"]()
    if name == "LIST":
        print(json.dumps(list(cases)))
        return
    mode, width, delay = cases[name]
    if int(count) < 1:
        raise ValueError("ITERATIONS must be positive")
    for key in tuple(os.environ):
        if key.lower() in {"http_proxy", "https_proxy", "all_proxy"}:
            del os.environ[key]
    with tempfile.TemporaryDirectory() as temporary, subprocess.Popen(
        [fixture, "file-server", str(delay)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as server:
        try:
            host, port = route(json.loads(server.stdout.readline()))
            sample = asyncio.run(run(host, port, mode, width, int(count), Path(temporary)))
            server.stdin.write("stats\n")
            server.stdin.flush()
            if int(server.stdout.readline()) != sample["metrics"]["verified_rpcs"]:
                raise RuntimeError("the wire request count did not match the benchmark")
            print(json.dumps(sample))
        finally:
            if server.poll() is None:
                server.terminate()


if __name__ == "__main__":
    logging.basicConfig(level=logging.CRITICAL)
    main(*sys.argv[1:])
