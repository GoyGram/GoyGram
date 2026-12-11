# GoyGram 0.8.37 release-wheel checks

These runs used the installed Linux x86-64 cp313-abi3 wheel, not the source checkout. Wheel SHA-256 is `44d10dd19238fac505f8cbfa8209a42a8630dbdadf128370cf8eaca5adc41f27`; installed native module SHA-256 is `17416a45fd525658603d786e96b865a529fb74b699b95e6c1688e9d9d87eb667`. Benchmarks were run successively with Linux affinity to logical CPU 7 on one host. This is not a cross-machine or confidence-interval ranking.

## AES-256-GCM

64 KiB API median, microseconds per call (lower is better). Fresh constructs the key context in each call; reused holds one context across a measured batch. Six API/backend modes, 16 randomized retained batches per cell, no warmup or discarded batches. A separate OpenSSL fixture generated expected outputs and the final output in each batch was verified. The measurements include allocated outputs; they exclude the vault's PBKDF, JSON and filesystem. Native Go is compared with Python-facing APIs and the scope is stated, not equalized away.

| API | Fresh encrypt | Fresh decrypt | Reused encrypt | Reused decrypt |
|---|---:|---:|---:|---:|
| GoyGram 0.8.37 | 10.38 | 7.75 | 9.34 | 7.42 |
| OpenSSL via Python cryptography 51.0.1 | 11.94 | 8.55 | 11.25 | 8.41 |
| Go standard library | 39.10 | 24.25 | 32.66 | 24.03 |

At 256 B reused encrypt, GoyGram and Go were effectively tied (214 and 213 ns); reused decrypt was 221 and 257 ns. This rerun is the matched three-API matrix, not a rerun of historical ring/Node.js rows. The release data identifies the installed wheel by checksum.

## AES-256-IGE

64 KiB median, microseconds per call. Seven samples per cell in public release harness; all implementations agreed on ciphertext SHA-256 for each size. The GoyGram API is one-shot. GTG and Teleproto keep a scoped key schedule; the Go harness allocates a destination. These are public API comparisons, not timings of identical lifecycle contracts. Library workers are run as separate blocks, not a cross-language paired race.

| API | Encrypt | Decrypt |
|---|---:|---:|
| GoyGram 0.8.37, built in | 70.77 | 68.58 |
| GTG Go a425eaf57, reused key | 70.97 | 79.16 |
| Teleproto 1.236.0, native reused key | 97.74 | 103.54 |
| Telethon 1.46.0 + cryptg 0.6.1 | 106.05 | 104.01 |

At 64 KiB the GoyGram and GTG encryption medians are effectively tied; GoyGram had the lower decryption median. GTG had lower medians both ways at 4 KiB (4.55/4.85 µs versus GoyGram 4.73/4.96 µs), and lower decrypt at 256 B (281 vs 315 ns). The full matrix also includes direct cryptg, Pyrogram/TgCrypto, direct TgCrypto, and Telethon's OpenSSL fallback. The GTG Go binary reports pinned commit a425eaf57 and a dirty working tree (standalone benchmark helper), not an exact upstream release binary.

## Telegram TL

Seven cases, four implementations, seven samples per cell. Verified matching encoded bytes and decoded fields/round-trip. Grammers 0.12.0 had the lowest median on all seven. GoyGram had lower medians than Telethon 1.46.0 on all seven (64 KiB upload encoding effectively close, 8.32 vs 8.53 µs). GoyGram had lower medians than Teleproto 1.236.0 on all five encode cases; Teleproto was faster on both decode cases. Example: decode update state was 0.016 µs Grammers, 0.161 Teleproto, 0.430 GoyGram and 2.744 Telethon. This is a codec test after schema installation, not startup, login or RPC.

## Cold import and memory

Seven newly started processes per package with randomized package order. The timer starts in the launched interpreter, around package import only. It does not include spawning Python or Node, resolving lazy exports, construction of a client, schema, login or readiness. RSS deltas are page-based snapshots, not a container's RSS or memory of a running client.

| Package | Import median (ms) | RSS delta (MiB) |
|---|---:|---:|
| GoyGram | 1.15 | 0.17 |
| Telethon | 297.09 | 49.75 |
| aiogram | 2839.03 | 145.61 |
| Pyrogram | 463.68 | 35.35 |
| python-telegram-bot | 137.39 | 19.42 |
| grammY | 31.99 | 5.63 |
| Telegraf | 42.84 | 5.39 |
| Teleproto | 299.06 | 68.93 |

GoyGram median total process RSS at this import boundary was 9.04 MiB. Different package entrypoints load different amounts of functionality; make no client-startup claim from this table.
