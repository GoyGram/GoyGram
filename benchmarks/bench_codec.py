import hashlib
import re
from time import perf_counter_ns

from bench_common import args, emit, percentile, row, throughput


def inline_keyboard(modern):
    if modern:
        buttons = [
            {"_": "keyboardInlineButton", "text": "ok", "type": {"_": "inlineButtonTypeCallback", "data": b"pong"}},
            {"_": "keyboardInlineButton", "text": "link", "type": {"_": "inlineButtonTypeUrl", "url": "https://t.me"}},
        ]
        row_type = "keyboardInlineButtonRow"
    else:
        buttons = [
            {"_": "keyboardButtonCallback", "text": "ok", "data": b"pong"},
            {"_": "keyboardButtonUrl", "text": "link", "url": "https://t.me"},
        ]
        row_type = "keyboardButtonRow"
    return {"_": "replyInlineMarkup", "rows": [{"_": row_type, "buttons": buttons}]}


def main():
    options = args(timing=True, latency=True, schema=True)
    import goygram.ext as rx
    from goygram.schema_manager import _load_schema, init_schema

    if options.schema is None:
        init_schema(rx)
        from goygram.types.kbd import kbd_to_tl

        keyboard = kbd_to_tl({"inline_keyboard": [[{"text": "ok", "callback_data": "pong"}, {"text": "link", "url": "https://t.me"}]]})
        schema_fixture = {"mode": "network_or_cache"}
    else:
        api_path = options.schema / "builtin_api.tl"
        mtproto_path = options.schema / "builtin_mtproto.tl"
        api = api_path.read_bytes()
        mtproto = mtproto_path.read_bytes()
        api_text = api.decode()
        layer = re.search(r"^\s*//\s*LAYER\s+(\d+)\s*$", api_text, re.MULTILINE)
        if layer is None:
            raise ValueError(f"No // LAYER marker in {api_path}")
        _load_schema(rx, api_text, mtproto.decode(), int(layer[1]))
        keyboard = inline_keyboard(bool(re.search(r"^keyboardInlineButtonRow#", api_text, re.MULTILINE)))
        schema_fixture = {
            "mode": "offline",
            "api_sha256": hashlib.sha256(api).hexdigest(),
            "mtproto_sha256": hashlib.sha256(mtproto).hexdigest(),
        }

    peer = {"_": "peerUser", "user_id": 1}
    text = "ping payload " * 14
    message = {
        "_": "message",
        "id": 42,
        "from_id": peer,
        "peer_id": peer,
        "date": 1700000000,
        "message": text,
        "fwd_from": {"_": "messageFwdHeader", "from_id": peer, "date": 1699990000},
        "reply_markup": keyboard,
    }
    update = {"_": "updateNewMessage", "message": message, "pts": 1, "pts_count": 1}
    plain = rx.dumps({"_": "message", "id": 42, "peer_id": peer, "date": 1700000000, "message": "bench " * 4})
    packet = rx.dumps(update)
    if rx.dumps(rx.loads(packet)) != packet:
        raise RuntimeError("TL update round-trip check failed")
    pong = {"_": "message", "id": 43, "peer_id": peer, "date": 1700000001, "message": "pong"}
    send = {
        "peer": {"_": "inputPeerUser", "user_id": 1, "access_hash": 1},
        "message": text,
        "random_id": 628561012758,
    }
    key = bytes(range(32))
    iv = bytes(range(32, 64))
    padding = packet + bytes(-len(packet) % 16)
    nonce = bytes(range(12))
    blob = bytes(range(256)) * 16
    ciphertext = rx.aes_gcm_encrypt(key, nonce, blob, b"")
    if rx.aes_gcm_decrypt(key, nonce, ciphertext, b"") != blob:
        raise RuntimeError("AES-GCM round-trip check failed")
    if rx.aes_ige_dec(rx.aes_ige_enc(padding, key, iv), key, iv) != padding:
        raise RuntimeError("AES-IGE round-trip check failed")

    def legacy_echo():
        rx.loads(packet)
        rx.dumps(pong)

    cases = {
        "serialize_messages_sendMessage": (None, lambda: rx.serialize_method("messages.sendMessage", send)),
        "loads_message": (len(plain), lambda: rx.loads(plain)),
        "dumps_updateNewMessage": (len(packet), lambda: rx.dumps(update)),
        "loads_updateNewMessage": (len(packet), lambda: rx.loads(packet)),
        "legacy_decode_update_encode_pong": (len(packet), legacy_echo),
        "roundtrip_updateNewMessage": (len(packet), lambda: rx.dumps(rx.loads(packet))),
        "ige_encrypt_decrypt_packet": (len(padding), lambda: rx.aes_ige_dec(rx.aes_ige_enc(padding, key, iv), key, iv)),
        "gcm_encrypt": (len(blob), lambda: rx.aes_gcm_encrypt(key, nonce, blob, b"")),
        "gcm_decrypt": (len(blob), lambda: rx.aes_gcm_decrypt(key, nonce, ciphertext, b"")),
    }
    names = list(cases)
    samples = {name: [] for name in names}
    latency = []
    for repeat in range(options.runs):
        offset = repeat % len(names)
        for name in names[offset:] + names[:offset]:
            samples[name].append(throughput(cases[name][1], options.seconds))
        durations = []
        for _ in range(options.latency_samples):
            start = perf_counter_ns()
            rx.loads(packet)
            durations.append((perf_counter_ns() - start) / 1000)
        latency.append(durations)
    rows = [row(name, "goygram", "throughput", "ops/s", samples[name], backend="native Rust", size_bytes=cases[name][0])
            for name in names]
    for name, q in (("p50", .5), ("p95", .95), ("p99", .99), ("p99.9", .999)):
        rows.append(row("loads_updateNewMessage", "goygram", name, "us",
                        [percentile(run, q) for run in latency], backend="native Rust", size_bytes=len(packet)))
    emit("codec", options, ("goygram",), rows, extension=rx.__file__, schema=rx.schema_info(), schema_fixture=schema_fixture)


if __name__ == "__main__":
    main()
