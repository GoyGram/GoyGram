import asyncio
import json
import sys
from collections import deque
from time import perf_counter_ns

from tg_secret import ChatRequestResult, ChatState, ParseMode, SecretClientAdapter, TelegramSecretClient
from tg_secret.client_adapters.base_adapter import (
    DhConfigA,
    DhConfigNotModifiedA,
    EncryptedChatA,
    EncryptedChatRequestedA,
    EncryptedChatWaitingA,
    EncryptedMessageA,
    EncryptedMessageServiceA,
    InputPeerUserA,
)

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

TEXT = {"secret-text-64b": 64, "secret-text-1024b": 1024, "secret-text-4096b": 4096}
CASES = [
    "secret-establish", "secret-accept-first-text", "secret-default-rekey",
    "secret-text-batch-32", *TEXT,
]
DATE = 1700000001
CHAT_ID = 1001


class LocalPeer(SecretClientAdapter):
    def __init__(self, uid):
        self.uid = uid
        self.queue = deque()
        self.qts = 0

    def get_event_loop(self):
        return asyncio.get_running_loop()

    def get_session_name(self):
        return str(self.uid)

    def set_encrypted_message_handler(self, fn):
        self.on_encrypted = fn

    def set_chat_update_handler(self, fn):
        self.on_ready = fn

    def set_chat_requested_handler(self, fn):
        self.on_request = fn

    def set_chat_discarded_handler(self, fn):
        self.on_discard = fn

    async def get_dh_config(self, version):
        return DhConfigNotModifiedA() if version == 13 else DhConfigA(13, TELEGRAM_P, 3)

    async def resolve_user(self, uid):
        assert uid == self.other.uid
        return InputPeerUserA(uid, 777)

    async def request_encryption(self, peer, random_id, public_value):
        assert peer.id == self.other.uid
        self.other.request_public = public_value
        self.other.queue.append((self.other.on_request, EncryptedChatRequestedA(
            CHAT_ID, 555000 + CHAT_ID, DATE, self.uid, peer.id, public_value,
        )))
        return EncryptedChatWaitingA(CHAT_ID, 555000 + CHAT_ID, DATE, self.uid, peer.id)

    async def accept_encryption(self, chat_id, access_hash, public_value, fingerprint):
        assert chat_id == CHAT_ID and access_hash == 555000 + CHAT_ID
        self.other.queue.append((self.other.on_ready, EncryptedChatA(chat_id, public_value, fingerprint)))
        return EncryptedChatA(chat_id, self.request_public, fingerprint)

    async def discard_encryption(self, chat_id, delete_history):
        raise AssertionError("Unexpected secret-chat discard")

    async def send_encrypted(self, peer, random_id, data, silent):
        assert peer.chat_id == CHAT_ID and peer.access_hash == 555000 + CHAT_ID
        message = EncryptedMessageA(random_id, peer.chat_id, DATE, data, None)
        self.other.queue.append((self.other.deliver_message, message))

    async def send_encrypted_service(self, peer, random_id, data):
        assert peer.chat_id == CHAT_ID and peer.access_hash == 555000 + CHAT_ID
        message = EncryptedMessageServiceA(random_id, peer.chat_id, DATE, data)
        self.other.queue.append((self.other.deliver_message, message))

    async def deliver_message(self, message):
        self.qts += 1
        await self.on_encrypted(message, self.qts)

    async def ack_qts(self, qts):
        assert qts == self.qts

    async def parse_entities_for_layer(self, text, layer, mode):
        assert mode is ParseMode.DISABLED
        return text, []

    async def send_encrypted_file(self, *_args):
        raise AssertionError("Files not benchmarked")

    async def upload_file(self, *_args):
        raise AssertionError("Files not benchmarked")

    async def get_file_mime(self, *_args):
        raise AssertionError("Files not benchmarked")

    async def deliver(self):
        while self.queue:
            handler, update = self.queue.popleft()
            await handler(update)
            await asyncio.sleep(0)


class Exchange:
    def __init__(self):
        self.adapter_alice, self.adapter_bob = LocalPeer(101), LocalPeer(202)
        self.adapter_alice.other, self.adapter_bob.other = self.adapter_bob, self.adapter_alice
        self.alice = TelegramSecretClient(self.adapter_alice, in_memory=True)
        self.bob = TelegramSecretClient(self.adapter_bob, in_memory=True)
        self.request_received = asyncio.Event()
        self.accept_requested = asyncio.Event()
        self.bob.on_request(self.accept)
        self.inbox_alice, self.inbox_bob = [], []

        async def receive_alice(message):
            self.inbox_alice.append((message.id, message.text))

        async def receive_bob(message):
            self.inbox_bob.append((message.id, message.text))

        self.alice.on_new_message(receive_alice)
        self.bob.on_new_message(receive_bob)

    async def accept(self, chat):
        assert chat.state is ChatState.REQUESTED and chat.peer_id == 101
        self.request_received.set()
        await self.accept_requested.wait()
        return ChatRequestResult.ACCEPT

    async def start(self):
        await self.alice.start()
        await self.bob.start()

    async def stop(self):
        await self.alice.stop()
        await self.bob.stop()

    async def request(self):
        chat = await self.alice.request_encryption(202)
        assert chat.id == CHAT_ID and chat.state is ChatState.WAITING
        assert await self.bob.get_chat(CHAT_ID) is None


    async def fingerprint(self, client):
        return (await client._storage.get_chat(CHAT_ID)).key_fp

    async def verify_ready(self):
        assert (await self.alice.get_chat(CHAT_ID)).state is ChatState.READY
        assert (await self.bob.get_chat(CHAT_ID)).state is ChatState.READY
        assert await self.fingerprint(self.alice) == await self.fingerprint(self.bob)

    async def make_ready(self):
        self.accept_requested.set()
        await self.drain()
        await self.verify_ready()

    async def drain(self):
        for _ in range(12):
            if not (self.adapter_alice.queue or self.adapter_bob.queue):
                await asyncio.sleep(0)
                if not (self.adapter_alice.queue or self.adapter_bob.queue):
                    return
            await self.adapter_bob.deliver()
            await self.adapter_alice.deliver()
        raise AssertionError("Secret updates did not settle")

    async def send(self, text, reverse=False):
        client = self.bob if reverse else self.alice
        return (await client.send_text_message(CHAT_ID, text, parse_mode=ParseMode.DISABLED)).id

    async def check_text(self, text, reverse=False):
        inbox = self.inbox_alice if reverse else self.inbox_bob
        rid = await self.send(text, reverse)
        await self.drain()
        assert inbox == [(rid, text)], inbox
        inbox.clear()


async def exercise(case, iterations):
    elapsed = 0
    metrics = {}
    operations = iterations
    if case == "secret-text-batch-32" or case in TEXT:
        peers = Exchange()
        await peers.start()
        try:
            await peers.request()
            await peers.make_ready()
            if case == "secret-text-batch-32":
                messages = [f"local batch {index:02d} " + "🔔" * 24 for index in range(32)]
                operations *= len(messages)
            else:
                messages = ["é" * (TEXT[case] // 2)]
            started = perf_counter_ns()
            for _ in range(iterations):
                ids = [await peers.send(text) for text in messages]
                await peers.drain()
                assert peers.inbox_bob == list(zip(ids, messages)), peers.inbox_bob
                peers.inbox_bob.clear()
            elapsed = perf_counter_ns() - started
            metrics["verified_bytes"] = sum(len(text.encode("utf-8")) for text in messages) * iterations
        finally:
            await peers.stop()
    else:
        for _ in range(iterations):
            peers = Exchange()
            await peers.start()
            try:
                if case == "secret-establish":
                    started = perf_counter_ns()
                    await peers.request()
                    await peers.make_ready()
                elif case == "secret-accept-first-text":
                    await peers.request()
                    task = asyncio.create_task(peers.adapter_bob.deliver())
                    try:
                        await asyncio.wait_for(peers.request_received.wait(), timeout=10)
                        assert (await peers.bob.get_chat(CHAT_ID)).state is ChatState.REQUESTED
                        started = perf_counter_ns()
                        peers.accept_requested.set()
                        await task
                        await peers.drain()
                        await peers.verify_ready()
                        await peers.check_text("first accepted message")
                    finally:
                        if not task.done():
                            task.cancel()
                            await asyncio.gather(task, return_exceptions=True)
                else:
                    await peers.request()
                    await peers.make_ready()
                    original = await peers.fingerprint(peers.bob)
                    started = perf_counter_ns()
                    for index in range(128):
                        await peers.check_text("begin rotation %d" % index)
                        if await peers.fingerprint(peers.bob) != original:
                            break
                    else:
                        raise AssertionError("The default rekey threshold was not reached")
                    await peers.check_text("after rotation", reverse=True)
                    await peers.verify_ready()
                    metrics["messages_until_rekey"] = metrics.get("messages_until_rekey", 0) + index + 1
                elapsed += perf_counter_ns() - started
            finally:
                await peers.stop()
    return {"elapsed_ns": elapsed, "operations": operations, "metrics": metrics}


def main():
    if not __debug__:
        raise SystemExit("Secret-chat benchmark requires assertions")
    if sys.argv[1:] == ["LIST"]:
        print(json.dumps(CASES))
        return
    case, raw_iterations = sys.argv[1:]
    iterations = int(raw_iterations)
    if case not in CASES or iterations <= 0:
        raise SystemExit("Unsupported case or invalid iteration count")
    print(json.dumps(asyncio.run(exercise(case, iterations))))


if __name__ == "__main__":
    main()
