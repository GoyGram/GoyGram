import asyncio
import importlib
import json
import logging
import sys
from contextlib import suppress
from hashlib import shake_256
from importlib.metadata import version
from time import perf_counter_ns
from types import SimpleNamespace

MESSAGE = "telegram loopback " * 8
STATE = (12, 4, 1797000000, 5, 0)
PART = shake_256(b"\0").digest(32 << 10)


async def run(distribution, package, endpoint, profile):
    host, port = endpoint["address"].rsplit(":", 1)
    if host != "127.0.0.1" or int(endpoint["exponent"], 16) != 65537:
        raise ValueError("expected a local fixture endpoint and RSA key")
    auth = importlib.import_module(f"{package}.session.auth")
    sessions = importlib.import_module(f"{package}.session.session")
    sdk = importlib.import_module(package)
    connections = importlib.import_module(f"{package}.connection.connection")
    transport = importlib.import_module(f"{package}.connection.transport.tcp.tcp_intermediate")
    functions = importlib.import_module(f"{package}.raw").functions
    types = importlib.import_module(f"{package}.raw").types
    rsa = importlib.import_module(f"{package}.crypto.rsa")

    class LoopbackConnection(connections.Connection):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.address = (host, int(port))

    connections.TCPAbridged = transport.TCPIntermediate
    auth.Connection = LoopbackConnection
    fingerprint = endpoint["fingerprint"]
    if fingerprint >= 1 << 63:
        fingerprint -= 1 << 64
    rsa.server_public_keys = {fingerprint: rsa.PublicKey(int(endpoint["modulus"], 16), 65537)}
    modern = distribution == "kurigram"
    if modern:
        client = sdk.Client("loopback", api_id=1, api_hash="0" * 32, in_memory=True,
                            protocol_factory=transport.TCPIntermediate)
    else:
        client = SimpleNamespace(ipv6=False, proxy=None, disconnect_handler=None)
    queries = {
        "ping": functions.Ping(ping_id=1),
        "state": functions.updates.GetState(),
        "send": functions.messages.SendMessage(peer=types.InputPeerSelf(), message=MESSAGE, random_id=1),
        "upload": functions.upload.SaveFilePart(file_id=123, file_part=0, bytes=PART),
    }
    async with asyncio.timeout(10):
        start = perf_counter_ns()
        if modern:
            identity = (client, 2, host, int(port))
            key = await auth.Auth(*identity, False).create()
        else:
            key = await auth.Auth(client, 2, False).create()
        if len(key) != 256:
            raise ValueError("authorization did not return a 256-byte key")
        if modern:
            session = sessions.Session(*identity, key, False)
            session.connection = connections.Connection(2, host, int(port), False,
                                                        protocol_factory=transport.TCPIntermediate)
        else:
            session = sessions.Session(client, 2, key, False)
            session.connection = LoopbackConnection(2, False, False, None)
        await session.connection.connect()
        receiver = asyncio.create_task(session.recv_worker())
        handshake = perf_counter_ns() - start
        try:
            reply = await session.send(queries[profile], timeout=5)
            if profile == "state":
                date = int(reply.date.timestamp()) if hasattr(reply.date, "timestamp") else reply.date
                assert (reply.pts, reply.qts, date, reply.seq, reply.unread_count) == STATE
            elif profile == "send":
                assert isinstance(reply, types.UpdateShortSentMessage) and reply.id == 1
            elif profile == "ping":
                assert isinstance(reply, types.Pong) and reply.ping_id == 1
            else:
                assert reply is True
            ready = perf_counter_ns() - start
        finally:
            receiver.cancel()
            with suppress(asyncio.CancelledError):
                await receiver
            await session.connection.close()
    print(json.dumps({"handshake_ns": handshake, "ready_ns": ready, "calls": 1, "version": version(distribution)}))


if __name__ == "__main__":
    logging.basicConfig(level=logging.CRITICAL)
    asyncio.run(run(sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), sys.argv[4]))
