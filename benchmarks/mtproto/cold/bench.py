import asyncio
from hashlib import shake_256
import json
import logging
import os
import secrets
import sys
import time
from pathlib import Path

for name in ("ALL_PROXY", "all_proxy", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
    os.environ.pop(name, None)

from goygram import ext
from goygram.core.bus import Bus
from goygram.schema_manager import _load_schema, _schema_layer
from goygram.transports.mtproto import MTNet, TELEGRAM_RSA_KEYS

MESSAGE = "telegram loopback " * 8
PART = shake_256(bytes([0])).digest(32 << 10)
STATE = {"_": "updates.state", "pts": 12, "qts": 4, "date": 1797000000, "seq": 5, "unread_count": 0}
PROFILES = {"ping", "state", "send", "upload", "batch", "dialog", "file"}
FILE_BLOCKS = [shake_256(bytes([i])).digest(128 << 10) for i in range(8)]

async def rpc(net, method, i, file_id):
    if method == "ping":
        reply = await net._rpc_call("ping", ping_id=1)
        assert reply.get("ok") and reply["result"]["ping_id"] == 1, reply
    elif method == "state":
        reply = await net._rpc_call("updates.getState")
        assert reply.get("ok"), reply
        state = reply["result"]
        assert all(state[k] == v for k, v in STATE.items()), reply
    elif method == "send":
        reply = await net._rpc_call("messages.sendMessage", peer={"_": "inputPeerSelf"},
                                    message=MESSAGE, random_id=i)
        assert reply.get("ok"), reply
        sent = reply["result"]
        assert sent["_"] == "updateShortSentMessage" and sent["id"] == i, reply
    elif method in ("upload", "file"):
        if method == "upload":
            reply = await net._rpc_call("upload.saveFilePart", file_id=123, file_part=0, bytes=PART)
        else:
            reply = await net._rpc_call("upload.saveFilePart", file_id=file_id, file_part=i,
                                        bytes=FILE_BLOCKS[i])
        assert reply.get("ok") and reply["result"] in (True, {"_": "boolTrue"}), reply
    else:
        raise ValueError(f"unknown profile {method}")

async def bench(endpoint, profile, schemas):
    if profile not in PROFILES:
        raise ValueError(f"unknown profile {profile}")
    schema_started = time.perf_counter_ns()
    api_tl = (schemas / "builtin_api.tl").read_text(encoding="utf-8")
    schema_layer = _schema_layer(api_tl)
    if schema_layer is None:
        raise ValueError("local API TL is missing its declared layer")
    _load_schema(ext, api_tl, (schemas / "builtin_mtproto.tl").read_text(encoding="utf-8"), schema_layer)
    local_schema_ns = time.perf_counter_ns() - schema_started
    host, port = endpoint["address"].split(":")
    if host != "127.0.0.1" or int(endpoint["exponent"], 16) != 65537:
        raise ValueError("expected locally generated fixture identity")
    raw_fingerprint = endpoint["fingerprint"]
    fingerprint = raw_fingerprint - (1 << 64) if raw_fingerprint >= 1 << 63 else raw_fingerprint
    TELEGRAM_RSA_KEYS[fingerprint] = int(endpoint["modulus"], 16)
    net = MTNet(host, int(port), Bus())
    net.layer = schema_layer
    waves = [[(profile, 1)]]
    file_id = 0
    if profile == "batch":
        waves = [[("state", 1), *[("send", i) for i in range(1, 5)]]]
    elif profile == "dialog":
        waves = [[("state", 1)], [("send", 1)]]
    elif profile == "file":
        file_id = secrets.randbits(62) + 124
        waves = [[("file", i) for i in range(start, start + 4)] for start in (0, 4)]
    try:
        assert net.auth_key is None and not net.auth_ready.is_set()
        async with asyncio.timeout(20):
            start = time.perf_counter_ns()
            await net.ensure_auth_key()
            handshake = time.perf_counter_ns() - start
            assert net.auth_key is not None and len(net.auth_key) == 256
            for calls in waves:
                if len(calls) == 1:
                    await rpc(net, *calls[0], file_id)
                else:
                    async with asyncio.TaskGroup() as w:
                        for request in calls:
                            w.create_task(rpc(net, *request, file_id))
            ready = time.perf_counter_ns() - start
        print(json.dumps({"schema_layer": schema_layer, "local_schema_ns": local_schema_ns, "handshake_ns": handshake, "ready_ns": ready, "calls": sum(map(len, waves))}))
    finally:
        await net.close()

if __name__ == "__main__":
    logging.basicConfig(level=logging.ERROR)
    asyncio.run(bench(json.loads(sys.argv[1]), sys.argv[2], Path(sys.argv[3])))
