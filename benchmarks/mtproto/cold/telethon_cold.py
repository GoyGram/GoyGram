import asyncio
from hashlib import shake_256
import json
import os
import secrets
import sys
import time

from rsa import PublicKey
from telethon import TelegramClient, connection, functions, types
from telethon.crypto import aes, rsa
from telethon.sessions import MemorySession

PART = shake_256(b"\x00").digest(32768)
MESSAGE = "telegram loopback " * 8
FILE_PARTS = [shake_256(bytes([i])).digest(131072) for i in range(8)]

def crypto_backend():
    backend = os.environ.get("BENCH_CRYPTO", "cryptg")
    if backend == "pure":
        aes.cryptg = None
        aes.libssl.encrypt_ige = None
        aes.libssl.decrypt_ige = None
    elif backend == "libssl":
        aes.cryptg = None
        if not aes.libssl.encrypt_ige or not aes.libssl.decrypt_ige:
            raise RuntimeError("OpenSSL AES IGE unavailable")
    elif backend == "cryptg":
        if not aes.cryptg:
            raise RuntimeError("cryptg requested but unavailable")
    else:
        raise ValueError(backend)
    return backend


async def bench(endpoint, workload, n):
    backend = crypto_backend()
    host, port = endpoint["address"].rsplit(":", 1)
    if host not in {"127.0.0.1", "::1"}:
        raise ValueError("only loopback fixture")
    key = PublicKey(int(endpoint["modulus"], 16), int(endpoint["exponent"], 16))
    rsa.add_key(key.save_pkcs1(), old=False)
    sender_key_fp = rsa._compute_fingerprint(key) & ((1 << 64) - 1)
    if sender_key_fp != int(endpoint["fingerprint"]):
        raise RuntimeError("fixture RSA fingerprint mismatch")
    result = []
    for _ in range(n):
        session = MemorySession()
        session.set_dc(2, host, int(port))
        c = TelegramClient(session, 1, "fixture", connection=connection.ConnectionTcpIntermediate,
                           receive_updates=True, connection_retries=0, auto_reconnect=False)
        sender = c._sender

        async def state():
            r = await c(functions.updates.GetStateRequest())
            assert isinstance(r, types.updates.State) and (r.pts, r.qts, int(r.date.timestamp()), r.seq, r.unread_count) == (12, 4, 1797000000, 5, 0), r

        async def send(i):
            r = await c(functions.messages.SendMessageRequest(peer=types.InputPeerSelf(), message=MESSAGE, random_id=i))
            assert isinstance(r, types.UpdateShortSentMessage) and r.id == i, r

        try:
            assert not sender.auth_key
            dc = c._connection(host, int(port), 2, loggers=c._log)
            async with asyncio.timeout(20):
                start = time.perf_counter_ns()
                assert await sender.connect(dc)
                handshake = time.perf_counter_ns() - start
                assert sender.auth_key and len(sender.auth_key.key) == 256
                if workload == "ping":
                    r = await sender.send(functions.PingRequest(ping_id=1))
                    assert isinstance(r, types.Pong) and r.ping_id == 1, r
                elif workload == "state":
                    await state()
                elif workload == "send":
                    await send(1)
                elif workload == "dialog":
                    await state()
                    await send(1)
                elif workload == "upload":
                    r = await c(functions.upload.SaveFilePartRequest(file_id=123, file_part=0, bytes=PART))
                    assert r is True, r
                elif workload == "file":
                    file_id = 124+secrets.randbelow(1<<48)
                    async def upload(i):
                        r = await c(functions.upload.SaveFilePartRequest(file_id=file_id, file_part=i, bytes=FILE_PARTS[i]))
                        assert r is True, r
                    for offset in (0,4):
                        await asyncio.gather(*(upload(i) for i in range(offset,offset+4)))
                elif workload == "batch":
                    await asyncio.gather(state(), *(send(i) for i in range(1, 5)))
                else:
                    raise ValueError(workload)
                ready = time.perf_counter_ns() - start
            result.append(dict(handshake_ns=handshake, ready_ns=ready, calls={"batch":5,"dialog":2,"file":8}.get(workload,1), crypto=backend))
        finally:
            await c.disconnect()
    print(json.dumps(result))


if __name__ == "__main__":
    asyncio.run(bench(json.loads(sys.argv[1]), sys.argv[2], int(sys.argv[3])))
