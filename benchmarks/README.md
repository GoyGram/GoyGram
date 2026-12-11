# GoyGram benchmarks

The benchmark runner, local MTProto DC, Bot API server, result validation and PNG renderer are written in Rust. Python, Go and TypeScript code in this directory is only used to call libraries from those ecosystems. The old seven benchmark views are retained. [Historical 0.8.4 report](HISTORICAL.md) · [Raw data and full tables](results/) · [Reproduce](#reproduce).

## Fresh MTProto

Every sample starts with a new process and TCP socket, exchanges a fresh authorization key, and ends after the requested encrypted result is verified. No prepared authorization key, warmup calls, or external schema download. The installed local schema and SDK imports are outside the timer. A fixture delay is applied **per reply**, not as a measurement of Telegram RTT. The fixture verifies exact accepted request counts. Unsupported SDK cases are omitted, not replaced by custom raw calls. Failed attempts are listed separately and are never retried or substituted; latency is reported only for verified successes.

| Library | Fresh ping (0 ms) | First send (20 ms) | 1 MiB file (20 ms) |
| --- | ---: | ---: | ---: |
| GoyGram 0.8.36 | 140 | 285 | 296 |
| Grammers | 34 | 166 | — |
| Gogram | — | 128 | 136 |
| Telethon / cryptg | 91 | 214 | 219 |
| Telethon / OpenSSL | 89 | 337 | 438 |
| Teleproto | 319 | 407 | 283 |
| GTG | 799 | 1,850 | 694 |

Of **414** planned attempts in **21** scenarios, **411** succeeded and **3** failed. The failure report retains the SDK, workload and trial number. One client can have a quicker success median without successfully completing every trial.

### GoyGram 0.8.35 versus 0.8.36

Five interleaved fresh sessions per version and workload, separate from the full matrix. The known public DH prime is checked by exact equality; unknown primes still receive both primality tests, and no generator or public-value validation is removed.

| Workload | 0.8.35 (ms) | 0.8.36 (ms) |
| --- | ---: | ---: |
| ping · 0 ms delay | 2,044.1 | 218.7 |
| send · 0 ms delay | 2,029.4 | 229.8 |
| send · 20 ms delay | 2,110.0 | 279.7 |
| file · 20 ms delay | 2,069.2 | 303.8 |

[Paired version runs](results/mtproto-goygram-ab.json.gz).


### First message

![Time to first message from a fresh MTProto connection](12-mtproto-first-send.png)

### Multipart upload

![Time to confirm every part of a 1 MiB upload on a new session](13-mtproto-file.png)

### Key exchange and total time

![Fresh TCP connection, RSA/DH exchange, and verified ping](15-mtproto-cold.png)

![Handshake versus total cold workload time](18-fresh-handshake-and-workload.png)

[All MTProto scenarios and timings](results/mtproto-summary.csv) · [Failed trials](results/mtproto-failures.json).

## Bot API

The fixture serves real HTTP requests on loopback and checks the wire inputs and the first decoded response. Each test starts a fresh SDK process; process startup isn't timed, but the first HTTP request is. SDK output types differ: a dictionary and a tree of validated model objects have the same wire values but not the same allocation and validation cost. Raw data includes throughput, first-call timings and p95.

The table below uses zero fixture delay and the full multicohort **0.8.35** run against the Rust server. Units: median requests per second, higher is better.

| SDK | getMe (1 worker) | 50 updates (1 worker) | 50 updates (8 workers) |
| --- | ---: | ---: | ---: |
| GoyGram | 1,438 | 725 | 1,358 |
| aiogram | 1,716 | 398 | 366 |
| python-telegram-bot | 394 | 123 | 152 |
| grammY | 510 | 502 | 571 |
| Telegraf | 591 | 482 | 510 |
| tgbot | 17,710 | 1,686 | 1,961 |
| go-telegram/bot | 16,036 | — | — |

### GoyGram 0.8.36 direct mode

The default still honors proxies and `.netrc`. Set `GoyGram(bot_trust_env=False)` only for intentional direct connections. The faster path saves environment handling, not result validation.

| GoyGram mode | getMe requests/s | Median getMe latency (ms) |
| --- | ---: | ---: |
| GoyGram 0.8.35 | 987 | 0.77 |
| GoyGram 0.8.36 | 802 | 0.88 |
| GoyGram 0.8.36 / direct | 1,911 | 0.27 |

[Version and direct-mode checks](results/botapi-goygram-ab.json.gz).

![Bot API throughput by response batch size](10-botapi-updates.png)

![Bot API throughput across all workloads](11-botapi-heatmap.png)

### Go SDK

Only operations supported by both libraries are shown in the paired view. The full table keeps Go next to the other SDKs for supported cases.

![Go SDK Bot API throughput on shared methods](16-botapi-go.png)

[All Bot API medians](results/botapi-summary.csv).

## HTML parsing and splitting

### GoyGram version comparison

The charts include slower scenarios as well as faster ones. The result of the Unicode-link case is not dropped. The donut counts test cases, not real traffic.

![HTML parse and split ratios versus GoyGram 0.8.34](08-html-workloads.png)

![Distribution of faster, similar and slower HTML test cases](09-html-outcomes.png)

### Cross-language HTML entity parsing

Five implementations across Python, TypeScript and Rust receive identical markup. The adapters check text and normalized entity types, UTF-16 offsets, lengths and link targets before any timing. Unsupported or non-equivalent outputs are recorded, not timed. Splitting is excluded from this chart since SDKs do not offer an equivalent method.

39 verified library–workload pairs across 8 workloads. Selected fixture: `Plain ASCII` (median µs/call, lower is better).

| Library | Language | Latency (µs) |
| --- | ---: | ---: |
| GoyGram 0.8.36 | Python | 0.20 |
| Ferogram parsers 0.6.8 | Rust | 0.40 |
| Teleproto 1.236.0 | TypeScript | 0.42 |
| Telethon 1.46.0 | Python | 3.72 |
| mtcute HTML 0.32.8 | TypeScript | 4.76 |

![Comparable HTML entity parsing across libraries](21-html-cross-language.png)

[HTML and application workloads](results/workload-summary.csv) · [Cross-language HTML samples](results/html-comparison.json).

## TL codec

### Original codec workloads

These GoyGram views preserve the earlier standalone format. They are not cross-language scores.

![Encoding and decoding throughput for GoyGram TL operations](05-tl-codec.png)

![Latency percentiles for decoding a 356-byte TL update](06-loads-latency.png)

### Cross-language TL matrix

Python, Rust and TypeScript libraries must produce the same allocated encoded bytes or correctly decode and round-trip the same reply. Serialization inputs are prepared outside the measurement; encoding allocates a fresh result. Native static types and Python objects are not interchangeable in production, even when bytes match.

28 verified library–workload pairs across 7 workloads. Selected fixture: `long-message` (median µs/call, lower is better).

| Library | Language | Latency (µs) |
| --- | ---: | ---: |
| Grammers 0.12.0 | Rust | 0.14 |
| GoyGram 0.8.36 | Python/Rust | 1.61 |
| Telethon 1.46.0 | Python | 1.98 |
| Teleproto 1.236.0 | TypeScript | 17.64 |

![TL encoding and decoding by implementation](19-tl-cross-language.png)

[All TL samples](results/tl-comparison.json).

## Cryptography

### AES-IGE

The original encryption charts stay available. The expanded matrix adds direct Go and TypeScript libraries in separate rows and explicitly labels reused key schedules. Pyrogram delegates to its TgCrypto backend and is not an independent AES implementation. Each matrix row must agree on the same ciphertext digest and exact decryption output for the corresponding input. These are not transport timings.

![Original AES-IGE throughput](03-aes-ige-throughput.png)

![Original AES-IGE call latency](04-aes-ige-latency.png)

![Cross-language AES-IGE encryption](20-aes-ige-encrypt-matrix.png)

![Cross-language AES-IGE decryption](22-aes-ige-decrypt-matrix.png)

[Complete IGE backend measurements](results/ige-matrix.json).

### AES-GCM

Every case checks the known-answer vector and corrupt-tag behavior. Fresh and reused cipher contexts are separate categories. API-allocated outputs and Python boundary costs are part of the result; a reused native context is not the same API contract as a fresh Python call.

![GoyGram vault AES-GCM throughput](07-aes-gcm-vault.png)

![Cross-language AES-GCM and context reuse](14-gcm-cross-language.png)

[All AES-GCM measurements](results/gcm-summary.csv).

## Cold imports and memory

Each measured package load runs in its own Python or Node.js process. Interpreter startup is outside the timer; the first package load is in it. Current RSS delta is measured directly through procfs. Rust and Go are statically linked in these tests and do not offer an equivalent runtime package import, so they are not assigned made-up rows.

| Package | Runtime | Import (ms) | RSS delta (MiB) |
| --- | ---: | ---: | ---: |
| grammY | TypeScript | 32.6 | 6.1 |
| Telegraf | TypeScript | 39.4 | 5.7 |
| goygram | Python | 59.4 | 12.0 |
| python-telegram-bot | Python | 136.0 | 20.2 |
| Teleproto | TypeScript | 281.9 | 57.0 |
| telethon | Python | 295.3 | 50.6 |
| pyrogram | Python | 455.8 | 36.2 |
| aiogram | Python | 2,679.3 | 146.6 |

![Fresh Python and Node package import time](01-cold-import.png)

![Resident memory added by package imports](02-rss-memory.png)

[All import and memory samples](results/legacy-import.json).

## Reproduce

Run from the repo root on Linux. Pin workers and servers to permitted CPUs on an otherwise quiet host. Local fixtures never connect to Telegram. Install Python 3.13, Node.js, and Go only to run their respective SDK adapters. Install Rust stable for the entire benchmark infrastructure.

1. Install exactly the Python and npm SDKs in [requirements.txt](requirements.txt) and [package-lock.json](mtproto/package-lock.json). Install the release under test in its own virtual environment; keep older versions in separate environments. Install the optional Python AES-GCM comparator in a separate environment with [its own requirements](native/rust/requirements.txt).
2. Run `benchmarks/mtproto/build.sh /tmp/goy-fixture` to build the Rust DC, prepare a local pinned TL schema, and build the thin GTG Go adapters. The Git checkout and all dependency resolution finish before timing.
3. Build `stand`, `renderer`, `html`, `tl/grammers`, `native/rust`, `mtproto/bot-stand`, and `mtproto/bot-stand/tgbot` with `cargo build --release --locked --manifest-path benchmarks/<crate>/Cargo.toml`. The [Grammers cold adapter](mtproto/cold/grammers/README.md) needs its mock identity patch before building.
4. Build the thin Go adapters in `mtproto/go-botapi` and `mtproto/cold/gogram` and the Go AES-GCM worker in `native/aes_gcm.go`. See [example configs](config/) for eligible methods, pinned library versions, and worker arguments.

```sh
cargo run --release --locked --manifest-path benchmarks/stand/Cargo.toml -- cold /path/to/cold.json benchmarks/results/mtproto.json.gz
cargo run --release --locked --manifest-path benchmarks/stand/Cargo.toml -- tl /path/to/tl.json benchmarks/results/tl-comparison.json
cargo run --release --locked --manifest-path benchmarks/stand/Cargo.toml -- imports /path/to/imports.json benchmarks/results/legacy-import.json
cargo run --release --locked --manifest-path benchmarks/stand/Cargo.toml -- ige /path/to/ige.json benchmarks/results/ige-matrix.json
cargo run --release --locked --manifest-path benchmarks/stand/Cargo.toml -- samples /path/to/gcm.json benchmarks/results/gcm-cross-language.json
cargo run --release --locked --manifest-path benchmarks/mtproto/bot-stand/Cargo.toml -- /path/to/botapi.json
cargo run --release --locked --manifest-path benchmarks/renderer/Cargo.toml -- benchmarks/results benchmarks benchmarks/results
```

To independently reproduce the original GoyGram-only application views, use `workloads.py` and `bench_codec.py` as local SDK workers with the published versions and the same prepared schema. The [published 0.8.35 snapshot](https://github.com/GoyGram/GoyGram/tree/v0.8.35/benchmarks) preserves old artifacts without moving its tag.
