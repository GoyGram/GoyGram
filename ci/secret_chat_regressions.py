import asyncio
import os
import tempfile
import unittest
from pathlib import Path

from goygram import ext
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
        self.file_meta: dict[int, int] = {}
        self.queue: dict[str, list[dict]] = {"alice": [], "bob": []}
        self.managers: dict[str, SecretManager] = {}
        self.chat_counter = 1000

    def make_mt(self, name: str, bus: Bus):
        broker = self
        peer_name = "bob" if name == "alice" else "alice"
        uid = 101 if name == "alice" else 202
        peer_uid = 202 if name == "alice" else 101

        class FakeMT:
            async def resolve_peer(self, user):
                return ext.serialize_constructor(
                    "inputPeerUser", {"user_id": int(user), "access_hash": 777}
                )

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
                    buf.extend(kw["bytes"])
                    return {"_": "boolTrue"}
                if method == "messages.sendEncryptedFile":
                    cid = kw["peer"]["chat_id"]
                    f = kw["file"]
                    fid = int(f["id"])
                    broker.file_meta[fid] = int(f["key_fingerprint"])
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
                    broker.queue[peer_name].append(
                        {"_": "updateEncryptedChatTyping", "chat_id": kw["peer"]["chat_id"]}
                    )
                    return {"_": "boolTrue"}
                raise AssertionError(f"unexpected method: {method}")

        return FakeMT()

    async def deliver(self, target: str) -> None:
        while self.queue[target]:
            upd = self.queue[target].pop(0)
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


def _drain_bus(bus: Bus) -> list[dict]:
    out = []
    while not bus.q.empty():
        out.append(bus.q.get_nowait()["data"])
    return out


class SecretChatTests(unittest.IsolatedAsyncioTestCase):
    def test_dynamic_secret_schema_and_compact_memory(self):
        info = ext.secret_schema_info()
        self.assertGreaterEqual(info["layer"], 144)
        self.assertLess(info["bytes"], 20 * 1024)
        wire = ext.secret_serialize("decryptedMessageActionSetMessageTTL", {"ttl_seconds": 45})
        decoded = ext.secret_deserialize(wire)
        self.assertEqual(decoded, {"_": "decryptedMessageActionSetMessageTTL", "ttl_seconds": 45})

        extra_tl = (
            Path(__file__).resolve().parents[1].joinpath("ext_rust/src/secret/bootstrap_secret.tl").read_text("utf-8")
            + "\n---types---\n// layer 150\ndecryptedMessageActionCustomProbe#778899aa value:int = DecryptedMessageAction;\n"
        )
        updated = ext.load_secret_schema_tl(extra_tl)
        self.assertEqual(updated["layer"], 150)
        probe_wire = ext.secret_serialize("decryptedMessageActionCustomProbe", {"value": 1337})
        self.assertEqual(
            ext.secret_deserialize(probe_wire),
            {"_": "decryptedMessageActionCustomProbe", "value": 1337},
        )
        orig_tl = Path(__file__).resolve().parents[1].joinpath("ext_rust/src/secret/bootstrap_secret.tl").read_text("utf-8")
        ext.load_secret_schema_tl(orig_tl)

    async def test_handshake_no_auto_accept_messages_html_and_actions(self):
        broker = _LoopbackBroker()
        bus_a, bus_b = Bus(), Bus()
        alice = SecretManager(broker.make_mt("alice", bus_a), bus_a)
        bob = SecretManager(broker.make_mt("bob", bus_b), bus_b)
        broker.managers["alice"] = alice
        broker.managers["bob"] = bob
        try:
            waiting = await alice.start_chat(202)
            chat_id = waiting["chat_id"]
            self.assertEqual(waiting["state"], "waiting")

            await broker.deliver("bob")
            bob_events = _drain_bus(bus_b)
            self.assertEqual(len(bob_events), 1)
            self.assertEqual(bob_events[0]["kind"], "secret_request")
            self.assertEqual(bob_events[0]["chat_id"], chat_id)
            self.assertEqual(bob.get_chat(chat_id)["state"], "requested")

            await bob.accept_chat(chat_id)
            await broker.drain_all()

            self.assertEqual(alice.get_chat(chat_id)["state"], "ready")
            self.assertEqual(bob.get_chat(chat_id)["state"], "ready")
            self.assertEqual(alice.fingerprint(chat_id), bob.fingerprint(chat_id))
            _drain_bus(bus_a)
            _drain_bus(bus_b)

            sent = await alice.send_message(chat_id, "<b>Hi</b> <tg-spoiler>secret</tg-spoiler>", parse_mode="HTML", ttl=60)
            await broker.drain_all()
            msgs = _drain_bus(bus_b)
            self.assertEqual(len(msgs), 1)
            self.assertEqual(msgs[0]["kind"], "secret_msg")
            self.assertEqual(msgs[0]["text"], "Hi secret")
            self.assertEqual(msgs[0]["ttl"], 60)
            self.assertEqual([e["_"] for e in msgs[0]["entities"]], ["messageEntityBold", "messageEntitySpoiler"])

            await bob.set_ttl(chat_id, 15)
            await bob.read_history(chat_id, 1700000010, random_ids=[sent["random_id"]])
            await bob.delete_messages(chat_id, [sent["random_id"]])
            await bob.flush_history(chat_id)
            await bob.send_typing(chat_id)
            await broker.drain_all()
            alice_events = _drain_bus(bus_a)
            actions = [(e["kind"], e.get("action")) for e in alice_events]
            self.assertIn(("secret_update", "set_ttl"), actions)
            self.assertIn(("secret_read", "read_history"), actions)
            self.assertIn(("secret_read", "read_messages"), actions)
            self.assertIn(("secret_update", "delete_messages"), actions)
            self.assertIn(("secret_update", "flush_history"), actions)
            self.assertIn(("secret_update", "typing"), actions)
            self.assertEqual(alice.get_chat(chat_id)["ttl"], 15)

            await alice.discard_chat(chat_id, delete_history=True)
            await broker.drain_all()
            self.assertIsNone(alice.get_chat(chat_id))
            self.assertIsNone(bob.get_chat(chat_id))
        finally:
            await alice.close()
            await bob.close()

    async def test_out_of_order_resend_and_pfs_rekey(self):
        broker = _LoopbackBroker()
        bus_a, bus_b = Bus(), Bus()
        alice = SecretManager(broker.make_mt("alice", bus_a), bus_a, rekey_msg_limit=8)
        bob = SecretManager(broker.make_mt("bob", bus_b), bus_b, rekey_msg_limit=8)
        broker.managers["alice"] = alice
        broker.managers["bob"] = bob
        try:
            chat_id = (await alice.start_chat(202))["chat_id"]
            await broker.deliver("bob")
            await bob.accept_chat(chat_id)
            await broker.drain_all()
            _drain_bus(bus_a)
            _drain_bus(bus_b)
            fp_initial = alice.fingerprint(chat_id)["key_fingerprint"]

            await alice.send_message(chat_id, "m1")
            await alice.send_message(chat_id, "m2")
            await alice.send_message(chat_id, "m3")
            m1_upd = broker.queue["bob"].pop(0)
            m2_upd = broker.queue["bob"].pop(0)
            m3_upd = broker.queue["bob"].pop(0)
            broker.queue["bob"].append(m3_upd)
            await broker.deliver("bob")
            self.assertEqual(_drain_bus(bus_b), [])
            await broker.drain_all()
            received = [e["text"] for e in _drain_bus(bus_b) if e["kind"] == "secret_msg"]
            self.assertEqual(received, ["m1", "m2", "m3"])

            broker.queue["bob"].append(m1_upd)
            broker.queue["bob"].append(m2_upd)
            await broker.deliver("bob")
            self.assertEqual(_drain_bus(bus_b), [])

            for i in range(10):
                await alice.send_message(chat_id, f"rekey-{i}")
                await broker.drain_all()
            fp_rotated = alice.fingerprint(chat_id)["key_fingerprint"]
            self.assertNotEqual(fp_initial, fp_rotated)
            self.assertEqual(fp_rotated, bob.fingerprint(chat_id)["key_fingerprint"])

            await bob.send_message(chat_id, "after-rekey")
            await broker.drain_all()
            got = [e["text"] for e in _drain_bus(bus_a) if e["kind"] == "secret_msg"]
            self.assertIn("after-rekey", got)
        finally:
            await alice.close()
            await bob.close()

    async def test_streaming_encrypted_files_and_wal_persistence(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            src_file = td_path / "payload.bin"
            dst_file = td_path / "downloaded.bin"
            raw_payload = os.urandom(700 * 1024 + 13)
            src_file.write_bytes(raw_payload)

            broker = _LoopbackBroker()
            bus_a, bus_b = Bus(), Bus()
            store_a = td_path / "alice.secret"
            store_b = td_path / "bob.secret"
            alice = SecretManager(broker.make_mt("alice", bus_a), bus_a, store_path=store_a, session_name="alice")
            bob = SecretManager(broker.make_mt("bob", bus_b), bus_b, store_path=store_b, session_name="bob")
            broker.managers["alice"] = alice
            broker.managers["bob"] = bob
            try:
                chat_id = (await alice.start_chat(202))["chat_id"]
                await broker.deliver("bob")
                await bob.accept_chat(chat_id)
                await broker.drain_all()
                _drain_bus(bus_a)
                _drain_bus(bus_b)

                await alice.send_file(chat_id, src_file, caption="big doc", media_type="document")
                await broker.drain_all()
                ev = [e for e in _drain_bus(bus_b) if e["kind"] == "secret_msg"][0]
                media = ev["media"]
                file_obj = ev["file"]
                self.assertEqual(media["_"], "decryptedMessageMediaDocument")
                self.assertEqual(media["size"], len(raw_payload))
                out_path = await bob.download_file(file_obj, media["key"], media["iv"], media["size"], dst_file)
                self.assertEqual(out_path, dst_file)
                self.assertEqual(dst_file.read_bytes(), raw_payload)

                mem_bytes = b"in-memory-secret-file-12345"
                await bob.send_file(chat_id, mem_bytes, media_type="photo", w=10, h=10)
                await broker.drain_all()
                ev2 = [e for e in _drain_bus(bus_a) if e["kind"] == "secret_msg"][0]
                dec_mem = await alice.download_file(
                    ev2["file"], ev2["media"]["key"], ev2["media"]["iv"], ev2["media"]["size"]
                )
                self.assertEqual(dec_mem, mem_bytes)
                stats = alice.engine.stats()
                self.assertLess(stats["chat_struct_bytes"], 512)
            finally:
                await alice.close()
                await bob.close()

            alice2 = SecretManager(broker.make_mt("alice", bus_a), bus_a, store_path=store_a, session_name="alice")
            bob2 = SecretManager(broker.make_mt("bob", bus_b), bus_b, store_path=store_b, session_name="bob")
            broker.managers["alice"] = alice2
            broker.managers["bob"] = bob2
            try:
                self.assertEqual(alice2.get_chat(chat_id)["state"], "ready")
                self.assertEqual(bob2.get_chat(chat_id)["state"], "ready")
                self.assertEqual(alice2.fingerprint(chat_id), bob2.fingerprint(chat_id))
                await alice2.send_message(chat_id, "persisted-ok")
                await broker.drain_all()
                msgs = [e["text"] for e in _drain_bus(bus_b) if e["kind"] == "secret_msg"]
                self.assertEqual(msgs, ["persisted-ok"])
            finally:
                await alice2.close()
                await bob2.close()


if __name__ == "__main__":
    unittest.main()
