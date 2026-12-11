# Fresh-key MTProto loopback scenario runner

Every sample enters its timed scope just before opening an Intermediate TCP connection, negotiates a fresh transport key over the actual RSA/DH exchange, and validates every encrypted workload reply. Each client process terminates afterward; do not run warmup requests or reuse a process between samples. Imports, offline TL schema loading, mock RSA identity generation and cleanup are outside the timing. No Telegram account login, SDK-level application initialization, session persistence, DNS, TLS proxy or live Internet is measured.

Profiles:
- `ping`: encrypted `ping`, verify matching `pong`.
- `state`: `updates.getState`, verify returned fields.
- `send`: send one UTF-8/ASCII fixture text to `inputPeerSelf`, verify echoed result ID.
- `upload`: send and acknowledge one 32 KiB `upload.saveFilePart`.
- `batch`: run one state request plus four sends concurrently on the same newly negotiated session.
- `dialog`: get state and wait for its reply before the first send.
- `file`: send and acknowledge 1 MiB as eight 128 KiB `upload.saveFilePart` requests in two waves of four. The fixture validates part IDs and payload SHA-256 and rejects repeated parts while assembling. No final media send, data-center migration, extra connection or disk I/O.

Use the same delay for all clients within a profile. File parts use deterministic SHAKE-256 bytes (one index byte as input), avoiding a compression advantage for the synthetic payload. The fixture sleeps once per outgoing plaintext handshake reply and once per outgoing encrypted reply, outside its write lock. This is a fixed application-layer round-trip delay model, not true WAN shaping (no loss, jitter, asymmetry, or reduced bandwidth). Fixture accepts the RSA padding/constructor styles used by the clients with integrity checks, unchanged client verification, and a genuine eight-byte 0x17ed48941a08f981 semiprime and Telegram’s [published 2048-bit DH group with generator 3](https://core.telegram.org/mtproto/samples-auth_key). The only client-side trust injection is the ephemeral fixture public key. Never add it to a production key list.

Build from the matching GTG checkout:
```
git -C /path/to/GTG apply /path/to/cold/fixture-container.patch
python /path/to/cold/fixture_overlay.py /path/to/GTG
cd /path/to/GTG
go build -overlay /path/to/cold/overlay.json -o /path/to/cold/cold-final ./cmd/g35cold
```

Run `cold-final server DELAY_MS` and read its first line as the identity JSON. Keep stdin open; write `stop` or close stdin to shut down. `stats` reports recognized non-ping application calls. Invoke GTG as `cold-final ENDPOINT_JSON PROFILE` and GoyGram as `/isolated/venv/bin/python bench.py ENDPOINT_JSON PROFILE SCHEMA_DIR`. Load the pinned layer-236 `builtin_api.tl` and `builtin_mtproto.tl` from disk. Each result is one JSON object with `handshake_ns` from pre-connect to DH proof, `ready_ns` from pre-connect to all workload replies, and `calls`.
