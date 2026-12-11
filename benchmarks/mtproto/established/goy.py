import asyncio
import json
import logging
import sys
import time
from pathlib import Path

from goygram import ext
from goygram.core.bus import Bus
from goygram.schema_manager import _load_schema, _schema_layer
from goygram.transports.mtproto import MTNet, TELEGRAM_RSA_KEYS

async def run(endpoint, slots, calls, schemas):
    api = (schemas / "builtin_api.tl").read_text(encoding="utf-8")
    mtp = (schemas / "builtin_mtproto.tl").read_text(encoding="utf-8")
    layer = _schema_layer(api)
    assert layer
    _load_schema(ext, api, mtp, layer)
    host, port = endpoint["address"].split(":")
    assert host == "127.0.0.1" and int(endpoint["exponent"], 16) == 65537
    fingerprint = endpoint["fingerprint"]
    if fingerprint >= 1 << 63:
        fingerprint -= 1 << 64
    TELEGRAM_RSA_KEYS[fingerprint] = int(endpoint["modulus"], 16)
    net = MTNet(host, int(port), Bus())
    net.layer = layer
    latencies = []
    async def rpc():
        started = time.perf_counter_ns()
        reply = await net._rpc_call("updates.getState")
        state = reply["result"]
        assert reply["ok"], reply
        assert tuple(state[k] for k in ("_", "pts", "qts", "date", "seq", "unread_count")) == (
            "updates.state", 12, 4, 1797000000, 5, 0), reply
        latencies.append(time.perf_counter_ns()-started)
    try:
        async with asyncio.timeout(50):
            assert net.auth_key is None
            auth_started = time.perf_counter_ns()
            await net.ensure_auth_key()
            await net.ensure_reader()
            auth_ns = time.perf_counter_ns() - auth_started
            assert len(net.auth_key) == 256 and net.auth_ready.is_set()
            started = time.perf_counter_ns()
            for i in range(0, calls, slots):
                width = min(calls-i, slots)
                if width == 1:
                    await rpc()
                else:
                    async with asyncio.TaskGroup() as tasks:
                        for _ in range(width):
                            tasks.create_task(rpc())
            elapsed_ns = time.perf_counter_ns() - started
            assert len(latencies) == calls
        print(json.dumps({"auth_ns": auth_ns, "elapsed_ns": elapsed_ns,
                          "latencies_ns": latencies, "calls": calls}))
    finally:
        await net.close()

if __name__ == "__main__":
    logging.basicConfig(level=logging.ERROR)
    asyncio.run(run(json.loads(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), Path(sys.argv[1])))
