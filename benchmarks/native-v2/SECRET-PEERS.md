# GoyGram 2.0.0 secret-chat peers

The Rust runner randomizes adapter/case order every repetition. These are two-peer application-layer measurements: fake Telegram RPCs relay real SDK ciphertext; neither account connects to Telegram. They are not socket, live Telegram, or MTProto transport metrics.

| Case | Competitor | Comparability |
|---|---|---|
| secret-establish | tg-secret | Both peers generate new DH keys and agree on their fingerprint; different validation policies. |
| secret-accept-first-text | tg-secret | Starts at explicit recipient acceptance with the request already delivered; ends at exact recipient text and ID verification. |
| secret-default-rekey | tg-secret | Both verify a key change, matching fingerprints, and reverse delivery. Each uses its own default trigger and counts initiating messages; report measured traffic and duration, not a speed ranking. |
| secret-persisted-reopen | tg-secret-core | Close/reopen both encrypted stores in the same process, with their vaults already unlocked, then verified delivery. Node also performs SDK update-state initialization through the local fixture. |
| secret-ttl-read-delete | WTelegramClient | Both deliver the exact TTL, read date, read IDs, and delete IDs. GoyGram also updates stored TTL automatically; WTelegram surfaces decrypted actions and the worker records the recipient TTL in application state within the timed path. Not a state-management speed ranking. |
| secret-order-gap-recovery | tg-secret-core | Two ordinary messages temporarily withheld, then recovered by each manager and verified by recipient in correct order. |
| secret-text-batch-32 | tg-secret | Two 32-message batches per repeat, below both default automatic rekey thresholds. The earlier 12-batch cohort crossed rekeys, and tg-secret failed 5 of 7 samples; preserve these failures without a selective ranking. |
| secret-text-64b | tg-secret | Exact same UTF-8 payload and recipient verification. |
| secret-text-1024b | tg-secret | Exact same UTF-8 payload and recipient verification. |
| secret-text-4096b | tg-secret | Exact same UTF-8 payload and recipient verification. |
| secret-file-memory-65549b | WTelegramClient | Exact in-memory document upload/download, SHA-256 verified by recipient. |
| secret-file-disk-716813b | tg-secret-core | Both produce a verified plaintext destination file; Node buffers the file and additionally writes encrypted local media before opening the plaintext copy. End-user workflow timing, not pure transport or streaming ranking. |
| secret-file-disk-11534349b | tg-secret-core | Same caveat as the smaller disk file; the big file path is exercised. |

## Adapters

- `secret_chat_tgsecret.py` loads the published `tg-secret==0.1.3` using its documented client adapter boundary. Install `cryptg==0.6.1` (the AES-IGE backend used here), and `kurigram==2.2.28` to satisfy the package's Pyrogram import. Kurigram itself does not send requests in this benchmark. GoyGram and tg-secret use CPython 3.13.18 in isolated environments.
- `secret_chat_node.mjs` uses `tg-secret-core@0.1.1` and the locked Teleproto dependency on Node 24.24.0. Point `TG_SECRET_NPM_ROOT` at a directory with both packages installed by the checked package lock. It uses the published SDK manager, vault, encrypted store, handshake, cryptography and gap recovery. The local adaptor only replaces network traffic and assigns fixture file part boundaries; it does not simulate Telegram network throughput. Access to the SDK manager update chain waits for actual handler completion.
- `secret-wtelegram` uses NuGet `WTelegramClient 4.4.13` and .NET 10.0.16. Its fixture loads only the known public DH group through the SDK store before opening chats, not a prepared secret-chat key. It supplies a synthetic DC solely so file helpers stay on the mock client and throws immediately if the library tries to open a socket. Crypto and file streaming are the actual SDK methods.

TDLib publicly exposes real secret chats, but no test-server override for an in-process raw signaling fixture. Its public `use_test_dc` selects Telegram's real test servers. No TDLib secret-chat timings were fabricated, inferred from crypto primitive measurements, or taken against live accounts.
