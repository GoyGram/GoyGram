import asyncio
import base64
import hashlib
import json
import os
import sys
import tempfile
from collections import deque
from pathlib import Path
from time import perf_counter_ns

from goygram import ext, schema_manager
from goygram.core.bus import Bus
from goygram.secret import SecretManager

TELEGRAM_P = bytes.fromhex(
    "c71caeb9c6b1c9048e6c522f70f13f73980d40238e3e21c14934d037563d930f"
    "48198a0aa7c14058229493d22530f4dbfa336f6e0ac925139543aed44cce7c37"
    "20fd51f69458705ac68cd4fe6b6b13abdc9746512969328454f18faf8c595f64"
    "2477fe96bb2a941d5bcd1d4ac8cc49880708fa9b378e3c4f3a9060bee67cf9a4"
    "a4a695811051907e162753b56b0f6b410dba74d8a84b2a14b3144e0ef1284754"
    "fd17ed950d5965b4b9dd46582db1178d169c6bc465b0d6ff9ca3928fef5b9ae4"
    "e418fc15e83ebea0f87fa9ff5eed70050ded2849f47bf959d956850ce929851f"
    "0d8115f635b105ee2e4e15d04b2454bf6f4fadf034b10403119cd8e3b92fcc5b"
)


class _LoopbackBroker:
    def __init__(self) -> None:
        self.files: dict[int, bytearray] = {}
        self.file_parts: dict[int, int] = {}
        self.queue = {"alice": deque(), "bob": deque()}
        self.managers: dict[str, SecretManager] = {}
        self.chat_counter = 1000

    def make_mt(self, name: str, bus: Bus):
        broker = self
        peer_name = "bob" if name == "alice" else "alice"
        uid = 101 if name == "alice" else 202
        peer_uid = 202 if name == "alice" else 101

        class FakeMT:
            async def resolve_peer(self, user):
                return ext.serialize_constructor("inputPeerUser", {"user_id": int(user), "access_hash": 777})

            def emit_update(self, ev):
                bus.q.put_nowait({"src": "mt", "data": ev})

            async def call(self, method: str, **kw):
                if method == "messages.getDhConfig":
                    if kw.get("version") == 13:
                        return {"_": "messages.dhConfigNotModified", "random": os.urandom(256)}
                    return {"_": "messages.dhConfig", "g": 3, "p": TELEGRAM_P, "version": 13, "random": os.urandom(256)}
                if method == "messages.requestEncryption":
                    broker.chat_counter += 1
                    cid = broker.chat_counter
                    broker.queue[peer_name].append(
                        {
                            "_": "updateEncryption",
                            "date": 1700000001,
                            "chat": {
                                "_": "encryptedChatRequested",
                                "id": cid,
                                "access_hash": 555000 + cid,
                                "date": 1700000001,
                                "admin_id": uid,
                                "participant_id": peer_uid,
                                "g_a": kw["g_a"],
                            },
                        }
                    )
                    return {
                        "_": "encryptedChatWaiting",
                        "id": cid,
                        "access_hash": 555000 + cid,
                        "date": 1700000001,
                        "admin_id": uid,
                        "participant_id": peer_uid,
                    }
                if method == "messages.acceptEncryption":
                    cid = kw["peer"]["chat_id"]
                    ah = kw["peer"]["access_hash"]
                    broker.queue[peer_name].append(
                        {
                            "_": "updateEncryption",
                            "date": 1700000002,
                            "chat": {
                                "_": "encryptedChat",
                                "id": cid,
                                "access_hash": ah,
                                "date": 1700000002,
                                "admin_id": peer_uid,
                                "participant_id": uid,
                                "g_a_or_b": kw["g_b"],
                                "key_fingerprint": kw["key_fingerprint"],
                            },
                        }
                    )
                    return {"_": "encryptedChat", "id": cid, "access_hash": ah}
                if method == "messages.discardEncryption":
                    cid = kw["chat_id"]
                    broker.queue[peer_name].append(
                        {
                            "_": "updateEncryption",
                            "date": 1700000099,
                            "chat": {
                                "_": "encryptedChatDiscarded",
                                "id": cid,
                                "history_deleted": bool(kw.get("delete_history", False)),
                            },
                        }
                    )
                    return {"_": "boolTrue"}
                if method in {"messages.sendEncrypted", "messages.sendEncryptedService"}:
                    cid = kw["peer"]["chat_id"]
                    mtype = "encryptedMessageService" if method.endswith("Service") else "encryptedMessage"
                    broker.queue[peer_name].append(
                        {
                            "_": "updateNewEncryptedMessage",
                            "message": {
                                "_": mtype,
                                "random_id": kw["random_id"],
                                "chat_id": cid,
                                "date": 1700000010,
                                "bytes": kw["data"],
                            },
                        }
                    )
                    return {"_": "messages.sentEncryptedMessage", "date": 1700000010}
                if method in {"upload.saveFilePart", "upload.saveBigFilePart"}:
                    fid = int(kw["file_id"])
                    buf = broker.files.setdefault(fid, bytearray())
                    part = int(kw["file_part"])
                    assert part == broker.file_parts.get(fid, 0)
                    broker.file_parts[fid] = part + 1
                    buf.extend(kw["bytes"])
                    return {"_": "boolTrue"}
                if method == "messages.sendEncryptedFile":
                    cid = kw["peer"]["chat_id"]
                    f = kw["file"]
                    fid = int(f["id"])
                    assert f["parts"] == broker.file_parts.pop(fid)
                    broker.queue[peer_name].append(
                        {
                            "_": "updateNewEncryptedMessage",
                            "message": {
                                "_": "encryptedMessage",
                                "random_id": kw["random_id"],
                                "chat_id": cid,
                                "date": 1700000020,
                                "bytes": kw["data"],
                                "file": {
                                    "_": "encryptedFile",
                                    "id": fid,
                                    "access_hash": 999,
                                    "size": len(broker.files[fid]),
                                    "dc_id": 2,
                                    "key_fingerprint": int(f["key_fingerprint"]),
                                },
                            },
                        }
                    )
                    return {"_": "messages.sentEncryptedFile", "date": 1700000020}
                if method == "upload.getFile":
                    fid = int(kw["location"]["id"])
                    off = int(kw["offset"])
                    lim = int(kw["limit"])
                    data = bytes(broker.files[fid][off : off + lim])
                    return {"_": "upload.file", "bytes": data}
                if method == "messages.readEncryptedHistory":
                    broker.queue[peer_name].append(
                        {
                            "_": "updateEncryptedMessagesRead",
                            "chat_id": kw["peer"]["chat_id"],
                            "max_date": kw["max_date"],
                            "date": 1700000030,
                        }
                    )
                    return {"_": "boolTrue"}
                if method == "messages.setEncryptedTyping":
                    broker.queue[peer_name].append({"_": "updateEncryptedChatTyping", "chat_id": kw["peer"]["chat_id"]})
                    return {"_": "boolTrue"}
                raise AssertionError(f"unexpected method: {method}")

        return FakeMT()

    async def deliver(self, target: str) -> None:
        while self.queue[target]:
            upd = self.queue[target].popleft()
            self.managers[target].handle_update(upd)
            await asyncio.sleep(0)

    async def drain_all(self) -> None:
        for _ in range(12):
            if not self.queue["alice"] and not self.queue["bob"]:
                await asyncio.sleep(0)
                if not self.queue["alice"] and not self.queue["bob"]:
                    return
            await self.deliver("bob")
            await self.deliver("alice")
        raise RuntimeError("fixture did not settle")


TEXT_CASES = {
    "secret-text-64b": 64,
    "secret-text-1024b": 1024,
    "secret-text-4096b": 4096,
}
FILE_CASES = {
    "secret-file-memory-65549b": (65549, False),
    "secret-file-disk-716813b": (716813, True),
    "secret-file-disk-11534349b": (11534349, True),
}
CASES = [
    "secret-establish",
    "secret-accept-first-text",
    "secret-default-rekey",
    "secret-persisted-reopen",
    "secret-ttl-read-delete",
    "secret-order-gap-recovery",
    "secret-text-batch-32",
    *TEXT_CASES,
    *FILE_CASES,
]


class Peers:
    def __init__(self, directory=None):
        self.directory = directory
        self.broker = _LoopbackBroker()
        self.buses = {"alice": Bus(), "bob": Bus()}
        self.open()

    def open(self):
        for name, bus in self.buses.items():
            path = self.directory / (name + ".secret") if self.directory else None
            self.broker.managers[name] = SecretManager(
                self.broker.make_mt(name, bus), bus, store_path=path, session_name=name
            )

    @property
    def alice(self):
        return self.broker.managers["alice"]

    @property
    def bob(self):
        return self.broker.managers["bob"]

    def events(self, peer):
        queue = self.buses[peer].q
        return [queue.get_nowait()["data"] for _ in range(queue.qsize())]

    def messages(self, peer):
        return [event for event in self.events(peer) if event["kind"] == "secret_msg"]

    async def request(self):
        waiting = await self.alice.start_chat(202)
        chat_id = waiting["chat_id"]
        assert waiting["state"] == "waiting"
        await self.broker.deliver("bob")
        assert self.bob.get_chat(chat_id)["state"] == "requested"
        assert [(e["kind"], e["chat_id"]) for e in self.events("bob")] == [("secret_request", chat_id)]
        return chat_id

    def verify_ready(self, chat_id):
        assert self.alice.get_chat(chat_id)["state"] == "ready"
        assert self.bob.get_chat(chat_id)["state"] == "ready"
        assert self.alice.fingerprint(chat_id) == self.bob.fingerprint(chat_id)

    async def accept(self, chat_id):
        await self.bob.accept_chat(chat_id)
        await self.broker.drain_all()
        self.verify_ready(chat_id)
        for name in self.buses:
            self.events(name)

    async def ready(self):
        chat_id = await self.request()
        await self.accept(chat_id)
        return chat_id

    async def verify_text(self, chat_id, text, sender="alice"):
        peer = "bob" if sender == "alice" else "alice"
        sent = await self.broker.managers[sender].send_message(chat_id, text)
        await self.broker.drain_all()
        assert [(e["random_id"], e["text"]) for e in self.messages(peer)] == [(sent["random_id"], text)]

    async def close(self):
        for manager in self.broker.managers.values():
            await manager.close()
        self.broker.managers.clear()


async def verify_file(peers, chat_id, source, destination, length, expected_hash, raw_prefix):
    sent = await peers.alice.send_file(chat_id, source, caption="local file", media_type="document")
    await peers.broker.drain_all()
    (event,) = peers.messages("bob")
    media, file = event["media"], event["file"]
    assert event["random_id"] == sent["random_id"]
    assert media["caption"] == "local file"
    assert media["_"] == "decryptedMessageMediaDocument" and media["size"] == length
    ciphertext = peers.broker.files[file["id"]]
    assert len(ciphertext) == ((length + 15) & ~15)
    assert ciphertext[: len(raw_prefix)] != raw_prefix
    received = await peers.bob.download_file(file, media["key"], media["iv"], length, destination)
    if destination is None:
        assert len(received) == length
        digest = hashlib.sha256(received).digest()
    else:
        assert received == destination and received.stat().st_size == length
        with received.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").digest()
    assert digest == expected_hash
    del peers.broker.files[file["id"]]


async def verify_gap(peers, chat_id):
    phrases = ["gap first", "gap second", "gap third"]
    ids = [(await peers.alice.send_message(chat_id, text))["random_id"] for text in phrases]
    queued = peers.broker.queue["bob"]
    assert len(queued) == 3
    queued.popleft()
    queued.popleft()
    await peers.broker.deliver("bob")
    assert peers.messages("bob") == []
    await peers.broker.drain_all()
    assert [(e["random_id"], e["text"]) for e in peers.messages("bob")] == list(zip(ids, phrases))


async def verify_rekey(peers, chat_id):
    original = peers.alice.fingerprint(chat_id)["key_fingerprint"]
    for index in range(128):
        await peers.verify_text(chat_id, "begin rotation %d" % index)
        if peers.alice.fingerprint(chat_id)["key_fingerprint"] != original:
            break
    else:
        raise AssertionError("The default rekey threshold was not reached")
    peers.verify_ready(chat_id)
    await peers.verify_text(chat_id, "after rotation", sender="bob")
    return index + 1


async def verify_controls(peers, chat_id, target):
    await peers.bob.set_ttl(chat_id, 30)
    await peers.bob.read_history(chat_id, 1700000010, random_ids=[target])
    await peers.bob.delete_messages(chat_id, [target])
    await peers.broker.drain_all()
    events = {e.get("action"): e for e in peers.events("alice")}
    assert {"set_ttl", "read_history", "read_messages", "delete_messages"} <= events.keys()
    assert events["set_ttl"]["ttl"] == 30
    assert events["read_history"]["max_date"] == 1700000010
    assert events["read_messages"]["random_ids"] == events["delete_messages"]["random_ids"] == [target]
    assert peers.alice.get_chat(chat_id)["ttl"] == 30


async def run(case, iterations, directory):
    elapsed = 0
    payload_bytes = 0
    rekey_messages = 0
    operations = iterations
    payload = TEXT_CASES.get(case, 0)
    if payload:
        text = "é" * (payload // 2)
    elif case in FILE_CASES:
        length, disk = FILE_CASES[case]
        raw = os.urandom(length)
        expected_hash = hashlib.sha256(raw).digest()
        raw_prefix = raw[:64]
        destination = directory / "download.bin" if disk else None
        if disk:
            source = directory / "upload.bin"
            source.write_bytes(raw)
        else:
            source = raw

    if payload or case in FILE_CASES or case in {"secret-order-gap-recovery", "secret-text-batch-32"}:
        peers = Peers()
        try:
            chat_id = await peers.ready()
            if case == "secret-text-batch-32":
                operations *= 32
                messages = [f"local batch {index:02d} " + "🔔" * 24 for index in range(32)]
                batch_bytes = sum(len(text.encode("utf-8")) for text in messages)
            started = perf_counter_ns()
            for _ in range(iterations):
                if case in FILE_CASES:
                    await verify_file(peers, chat_id, source, destination, length, expected_hash, raw_prefix)
                    payload_bytes += length
                elif case == "secret-order-gap-recovery":
                    await verify_gap(peers, chat_id)
                elif case == "secret-text-batch-32":
                    sent = [(await peers.alice.send_message(chat_id, text))["random_id"] for text in messages]
                    await peers.broker.drain_all()
                    assert [(e["random_id"], e["text"]) for e in peers.messages("bob")] == list(zip(sent, messages))
                    payload_bytes += batch_bytes
                else:
                    await peers.verify_text(chat_id, text)
                    payload_bytes += payload
            elapsed = perf_counter_ns() - started
        finally:
            await peers.close()
    else:
        for iteration in range(iterations):
            persistence = case == "secret-persisted-reopen"
            state_path = directory / str(iteration) if persistence else None
            if state_path:
                state_path.mkdir()
            peers = Peers(state_path)
            try:
                if case == "secret-establish":
                    started = perf_counter_ns()
                    await peers.ready()
                elif case == "secret-accept-first-text":
                    chat_id = await peers.request()
                    started = perf_counter_ns()
                    await peers.accept(chat_id)
                    await peers.verify_text(chat_id, "first accepted message")
                else:
                    chat_id = await peers.ready()
                    target = None
                    if case == "secret-ttl-read-delete":
                        target = (await peers.alice.send_message(chat_id, "read and remove"))["random_id"]
                        await peers.broker.drain_all()
                        assert len(peers.messages("bob")) == 1
                    started = perf_counter_ns()
                    if case == "secret-default-rekey":
                        rekey_messages += await verify_rekey(peers, chat_id)
                    elif persistence:
                        await peers.close()
                        peers.open()
                        peers.verify_ready(chat_id)
                        await peers.verify_text(chat_id, "message after restart")
                    else:
                        await verify_controls(peers, chat_id, target)
                elapsed += perf_counter_ns() - started
            finally:
                await peers.close()

    metrics = {}
    if payload_bytes:
        metrics["verified_bytes"] = payload_bytes
    if rekey_messages:
        metrics["messages_until_rekey"] = rekey_messages
    return {"elapsed_ns": elapsed, "operations": operations, "metrics": metrics}


def main():
    if not __debug__:
        raise SystemExit("Secret-chat benchmark requires assertions")
    if sys.argv[1:] == ["LIST"]:
        print(json.dumps(CASES))
        return
    case, raw_iterations = sys.argv[1:]
    if case not in CASES:
        raise SystemExit("Unknown secret-chat case: " + case)
    iterations = int(raw_iterations)
    if iterations <= 0:
        raise SystemExit("Iterations must be positive")
    os.environ["GOYGRAM_VAULT_KEY"] = base64.urlsafe_b64encode(bytes(range(32))).decode()
    with tempfile.TemporaryDirectory(prefix="goygram-secret-bench-") as directory:
        owned_directory = Path(directory)
        schema_manager.CACHE_SECRET_PATH = owned_directory / "uncached-secret.tl"
        print(json.dumps(asyncio.run(run(case, iterations, owned_directory))))


if __name__ == "__main__":
    main()
