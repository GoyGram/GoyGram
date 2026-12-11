# GoyGram 0.8.35 benchmarks

These benchmarks separate end-to-end client work from isolated formatting, serialization and crypto. There is no overall winner or combined score. Every measured case, including losses, is in [the raw results](results/). [The 0.8.4 archive](HISTORICAL.md) is preserved; all seven original charts were regenerated for 0.8.35.

## What each suite measures

| Suite | Same work for each system | What is excluded |
| --- | --- | --- |
| Bot API | Real HTTP requests over loopback: bot/chat information, sending text and keyboards, editing, callback replies, deletes and fetching update batches. Fixture checks request fields, reply data and total accepted calls. Each run uses a fresh HTTP client and measures its first request. | Telegram servers, TLS, long-poll idle time, event handlers and storage. |
| Fresh MTProto | Real encrypted TCP Intermediate, from a new socket through RSA/Diffie–Hellman and verified results. Each sample gets a new session key and sends its workload immediately. Includes ping, reading update state, sending a message, file parts, mixed RPC bursts and dependent requests. | Process startup, preloaded **local** schema parsing and the fixture's identity generation. No pre-shared session key or warmup RPCs. |
| Fresh multipart transfer | Take the same 1 MiB payload through fresh key exchange and confirm every file part in two waves of four. | CDN, disk-cache cold start and file delivery to a real Telegram peer. |
| Application workloads | HTML parsing and splitting for 12 text/markup fixtures, and TL encode/decode/round trip for three updates. The two GoyGram versions must produce the same output for a speed ratio. | Network calls and unrelated application work. |
| Crypto primitives | Allocated ciphertext/plaintext with identical inputs. AES-IGE checks matching ciphertext and decryption; AES-GCM validates a known answer and distinguishes new from reusable contexts. | Telegram request, session or SDK speed. Fixed keys and nonces are for deterministic local fixtures only. |
| Cold import | Fresh process with imports from the installed environment. Current RSS delta is measured before and after import in the same process; absolute RSS is in the raw output. | Full client startup, idle session footprint, memory leaks and cold filesystem caches. |

A configured **20 ms** means the fixture sleeps 20 ms before a response, **not** measured internet RTT. At zero delay, loopback, event-loop scheduling, serialization and parser overhead dominate. The delay is applied to both unencrypted key-exchange replies and encrypted replies. There is no live Telegram traffic, real account, phone number, or bot token in the suite.

## Read the results

- [Bot API medians: throughput, first serial call, and p95](results/botapi-summary.csv)
- [MTProto medians: handshake, total, and operation time](results/mtproto-summary.csv) (21 scenarios, 360 uninstrumented samples)
- [Application workloads: per-case timings and equal-output speed ratios](results/workload-summary.csv)
- [AES-GCM modes and sizes](results/gcm-summary.csv) and [AES-IGE backends](results/ige-matrix.json)
- [Runtime, dependency and schema metadata](results/environment.json)

### What wins, and where it loses

- **Bot API:** GoyGram had the highest measured batch throughput by more than 5% in **13 of 29** common cases. In 8 cases it was within 5% of the best alternative, and in 8 it was more than 5% slower. Fetching 50 updates at a time over zero-delay loopback was **884 vs 275 requests/s** for the best alternative in that case. Conversely, for a single outstanding `getMe`, it was **1,060 vs 2,262 requests/s**. Parsing a larger update batch into Python dictionaries avoids building a tree of typed SDK models; the tiny `getMe` response doesn't leave the same opportunity. Individual HTTP or event-loop overheads were not profiled.
- **HTML versus 0.8.34:** 23 of 24 cases improved by more than 5% with matching output. Plain text benefits from the fast path that avoids tokenizing markup that isn't present. A short Unicode link took **1.54× as long**; the revised parser does more quote-aware scanning and UTF-16/entity bookkeeping. The isolated chart doesn't imply the same speedups for network requests.
- **Native crypto:** With an already constructed native cipher context, some direct C++, Go or Rust AES-GCM calls are faster. Look at the fresh-context rows before attributing the difference to the cipher implementation alone. GoyGram's Python API constructs a cipher and returns a new Python bytes object on every call.
- **Fresh MTProto:** The cold exchange is the main GoyGram loss. A separate instrumented loopback run spent **1,446 ms of 1,609 ms** checking the DH prime and its subgroup prime in Python. Only total timings from uninstrumented samples are used in cross-library comparisons, and they include key negotiation for every library. At 20 ms per fixture reply, GoyGram took **1,728 ms** to the first message response versus **128 ms** for the fastest client in that case. For the 1 MiB transfer it was **1,691 ms vs 228 ms**, including the same fresh key exchange.

## MTProto: fresh sessions

Every measurement starts before opening the TCP connection, includes fresh RSA/Diffie–Hellman negotiation and ends with a verified reply. No stored session, warmup request or internet schema download. The fixture delays every server reply, including handshake replies. These are **median milliseconds**, lower is better. A dash means the implementation was not measured for that case.

| Client | Connect + ping (0 ms) | First message (20 ms) | 1 MiB upload (20 ms) |
| --- | ---: | ---: | ---: |
| GoyGram 0.8.35 | 3,258 | 1,728 | 1,691 |
| Grammers | 47 | 128 | — |
| Telethon / cryptg | 176 | 167 | 228 |
| Telethon / OpenSSL | 304 | 182 | 355 |
| Teleproto | 349 | 297 | 323 |
| GTG | 1,046 | 671 | 608 |

### First message
![Time to first message from a fresh MTProto connection at 0, 20 and 80 ms fixture delays](12-mtproto-first-send.png)

### Multipart upload
![Time to confirm eight 128 KiB parts, including fresh key exchange](13-mtproto-file.png)

### Fresh key exchange and its share of the total
The key exchange is the main bottleneck for GoyGram in these tests. In a separate instrumented run, Python’s DH prime checks took **1,446 ms of 1,609 ms**. That run is not used in the comparison charts.

![Fresh MTProto connection, key exchange and verified ping at zero fixture delay](15-mtproto-cold.png)

![Measured handshake time versus total cold workload time at zero fixture delay](18-fresh-handshake-and-workload.png)

[All 21 scenarios and their timings](results/mtproto-summary.csv).

## Bot API: HTTP requests

Median requests per second on the same loopback fixture; higher is better. The first request of each batch is measured. SDKs may return different representations of the same verified payload: parsing typed objects isn’t the same work as returning dictionaries.

| Scenario | GoyGram | aiogram | python-telegram-bot | grammY | Telegraf |
| --- | ---: | ---: | ---: | ---: | ---: |
| `getMe` · 1 worker · 0 ms | 1,060 | 2,262 | 587 | 267 | 308 |
| Send Unicode · 1 worker · 0 ms | 1,101 | 1,201 | 533 | 383 | 371 |
| Fetch 50 updates · 1 worker · 0 ms | 884 | 275 | 120 | 257 | 232 |
| Fetch 100 updates · 1 worker · 0 ms | 711 | 250 | 98 | 318 | 274 |
| Fetch 50 updates · 20 workers · 20 ms | 510 | 315 | 158 | 313 | 310 |

### Update batch size and the full workload matrix
![Bot API throughput as the number of updates in each response increases](10-botapi-updates.png)

![Bot API throughput relative to GoyGram across the complete workload matrix](11-botapi-heatmap.png)

### Go and C++ SDKs
These are separate paired runs against GoyGram, restricted to operations both SDKs support.

| Scenario | GoyGram | go-telegram/bot |
| --- | ---: | ---: |
| `getMe` · 1 worker · 0 ms | 1,239 | 4,210 |
| Send HTML and keyboard · 8 workers · 0 ms | 1,508 | 582 |

![Bot API throughput for GoyGram and go-telegram/bot on shared operations](16-botapi-go.png)

| Scenario | GoyGram | tgbot-cpp |
| --- | ---: | ---: |
| Send HTML and keyboard · 8 workers · 0 ms | 1,587 | 517 |
| Fetch 50 updates · 8 workers · 0 ms | 1,341 | 355 |

![Bot API throughput for GoyGram and tgbot-cpp on shared operations](17-botapi-cpp.png)

Full tables: [Python and JS](results/botapi-summary.csv) · [Go](results/botapi-go-summary.csv) · [C++](results/botapi-cpp-summary.csv).

## HTML parsing and splitting

Only matching output is compared. Version 0.8.35 was more than 5% faster in **23 of 24** cases. It was slower on a short Unicode link; the result is shown in both charts.

| Case | 0.8.34 (µs) | 0.8.35 (µs) | Speed ratio |
| --- | ---: | ---: | ---: |
| html-parse/long-report | 941.45 | 5.50 | 171.31× |
| html-split/rich-digest | 348.31 | 177.44 | 1.96× |
| html-parse/unicode-link | 5.00 | 7.69 | 0.65× |

![HTML parsing and splitting speed ratios versus 0.8.34 across all matched cases](08-html-workloads.png)

![Share of the 24 measured HTML cases that were faster, unchanged within 5%, or slower](09-html-outcomes.png)

The chart counts test cases, not actual traffic. [Every HTML and application workload](results/workload-summary.csv).

## TL codec

### Encoding and decoding throughput
| Operation | Operations/s |
| --- | ---: |
| Serialize `messages.sendMessage` | 534,123 |
| Decode a 60-byte message | 517,464 |
| Encode a 356-byte update | 124,634 |
| Decode a 356-byte update | 181,172 |
| Decode update, then encode a pong | 109,429 |
| Round-trip a 356-byte update | 72,543 |
| AES-IGE encrypt and decrypt a 368-byte packet | 1,022,889 |

![Throughput for TL encoding, decoding and round-trips](05-tl-codec.png)

### Update decode latency
| Percentile | Latency (µs) |
| --- | ---: |
| p50 | 4.51 |
| p95 | 4.81 |
| p99 | 33.48 |
| p99.9 | 189.06 |

![Latency percentiles for decoding a 356-byte TL update](06-loads-latency.png)

## Cryptography

### AES-IGE throughput and latency
Pyrogram uses the TgCrypto backend in this run. Its row measures the wrapper, not a separate cipher implementation. Telethon uses optional `cryptg` in this table; other backends are in the [full comparison](results/ige-matrix.json).

| Implementation | 256 B (MB/s) | 4 KiB (MB/s) | 64 KiB (MB/s) | 256 B (µs/call) |
| --- | ---: | ---: | ---: | ---: |
| GoyGram | 619.5 | 865.9 | 840.0 | 0.33 |
| Telethon + cryptg | 326.4 | 542.4 | 595.2 | 0.75 |
| TgCrypto | 116.1 | 139.9 | 146.0 | 2.19 |
| Pyrogram + TgCrypto | 111.9 | 144.4 | 144.1 | 1.90 |

![AES-IGE throughput by library at 256 bytes, 4 KiB and 64 KiB](03-aes-ige-throughput.png)

![AES-IGE encryption latency for a 256-byte input](04-aes-ige-latency.png)

### AES-GCM: vault and native implementations

| GoyGram vault operation, 4 KiB | Operations/s |
| --- | ---: |
| Encrypt | 216,360 |
| Decrypt | 212,836 |

![GoyGram AES-GCM vault encryption and decryption throughput](07-aes-gcm-vault.png)

Native comparisons distinguish fresh and reused cipher contexts. These are isolated crypto calls, not Telegram SDK timings. [All AES-GCM measurements](results/gcm-summary.csv).

![AES-GCM across C++, Go, Rust, Node.js and GoyGram, with context policies labeled separately](14-gcm-cross-language.png)

## Cold imports and memory

Fresh Python processes importing installed packages, not full client startup. RSS is the change in current resident memory before and after the import.

| Package | Import (ms) | RSS added (MiB) |
| --- | ---: | ---: |
| GoyGram | 66.7 | 12.7 |
| python-telegram-bot | 146.3 | 21.0 |
| Telethon | 342.7 | 51.3 |
| Pyrogram | 473.9 | 36.9 |
| aiogram | 2,746.5 | 147.3 |

![Median cold Python import time by Telegram library](01-cold-import.png)

![Median resident memory added by importing each library](02-rss-memory.png)

## Method

- Pin libraries and schemas; use one client CPU and a separate fixture CPU for fresh MTProto. The Bot API runner keeps its server and clients on the same assigned CPU; persistent SDK processes record timing in their own runtime, outside orchestration IPC. No client runs concurrently with its comparators.
- Alternate or shuffle implementation order with a fixed seed, do not issue unmeasured network requests to prime connections, compare medians across repeated runs, and keep raw timings. Bot API p95 is the median of each run's nearest-rank p95. Replications are on one shared cloud host, not a cloud fleet. Sub-5% deltas are not reliable wins here, and even larger deltas should be rerun on hardware relevant to your deployment.
- Bot API SDKs produce different public representations. A validated Python object is more work than a dictionary, even when the same HTTP operation succeeds. Neither typed validation nor raw crypto throughput is proof of a faster complete application.
- The IGE table explicitly names each backend. Telethon with optional `cryptg` and Telethon on OpenSSL are separate rows. Pyrogram's TgCrypto wrapper is not an independent AES implementation; both the legacy wrapper row and direct TgCrypto row are retained. Kurigram is installed in separate environments because it uses the same `pyrogram` import namespace; both its optional native module and its pure-Python fallback are reported.
- The local DC is a small fixture, not an implementation of Telegram. It matches RPC responses to child message IDs, recognizes wrappers carrying independent calls, and applies the fixed delay to those requests concurrently. This avoids rewarding clients for not sending a container. Its permissive wrapper handling does not test ordered dependencies.
- The fixture generates its own RSA key and verifies each new exchange. The benchmark clients receive only its public key as trust input, not an existing session. Each timed trial starts a new process, preventing DH-validation caches from priming the next trial. The DC uses the public DH group from the [Telegram protocol example](https://core.telegram.org/mtproto/samples-auth_key), not a saved session key. Local schema loading and Internet dependency resolution are outside the timer.
- C++ OpenSSL, Go standard-library crypto, Rust `aes-gcm`, Node crypto and GoyGram's Python/Rust API are measured separately. The GoyGram GCM binding constructs its cipher per call and copies the result into Python bytes. Faster reused native contexts are a different API contract, not a shortcut that GoyGram exposes in this call. TDLib's public JSON API is not equivalent to raw MTProto method invocation and is not placed in that table.

## Reproduce

Linux, Python 3.13, Rust and a C/C++ compiler. Python development headers are required to build TgCrypto on Python builds without a wheel. Go 1.27.4 is used for the MTProto fixture. Node 24 is used for the JS SDKs. Versions are pinned in [requirements.txt](requirements.txt), the npm lock, Cargo locks and [environment metadata](results/environment.json). Use separate virtual environments for the 0.8.34 wheel and Kurigram. Choose available logical CPUs and run on an otherwise quiet host.

```bash
python3.13 -m venv /tmp/goy35-bench
P=/tmp/goy35-bench/bin/python
"$P" -m pip install . -r benchmarks/requirements.txt
python3.13 -m venv /tmp/goy34-bench
P_OLD=/tmp/goy34-bench/bin/python
"$P_OLD" -m pip install goygram==0.8.34
npm ci --ignore-scripts --prefix benchmarks/mtproto
benchmarks/mtproto/build.sh /tmp/goy-fixture
CPU=0
SERVER_CPU=1
OUT=benchmarks/results

taskset -c "$CPU" "$P" benchmarks/bench_import.py --runs 7 --json > "$OUT/legacy-import.json"
taskset -c "$CPU" "$P" benchmarks/bench_crypto.py --runs 7 --json > "$OUT/legacy-crypto.json"
taskset -c "$CPU" "$P" benchmarks/bench_codec.py --runs 7 --schema /tmp/goy-fixture --json > "$OUT/legacy-codec.json"
taskset -c "$CPU" "$P_OLD" benchmarks/workloads.py --schema /tmp/goy-fixture --output "$OUT/workloads-0.8.34.json"
taskset -c "$CPU" "$P" benchmarks/workloads.py --schema /tmp/goy-fixture --output "$OUT/workloads-0.8.35.json"
taskset -c "$CPU" "$P" benchmarks/botapi_matrix.py --requests 30 --repeats 5 --output /tmp/goy-botapi.json --resume
gzip -nc /tmp/goy-botapi.json > "$OUT/botapi.json.gz"

"$P" benchmarks/mtproto/cold/matrix.py --server /tmp/goy-fixture/cold --schema /tmp/goy-fixture \
    --python "$P" --client-cpu "$CPU" --server-cpu "$SERVER_CPU" --output "$OUT/mtproto.json.gz"

g++ -std=c++17 -O3 benchmarks/native/aes_gcm.cpp -lcrypto -o /tmp/gcm-cpp
go build -o /tmp/gcm-go benchmarks/native/aes_gcm.go
cargo build --locked --release --manifest-path benchmarks/native/rust/Cargo.toml
BENCH_ITERS=5000 BENCH_SAMPLES=7 taskset -c "$CPU" /tmp/gcm-cpp > "$OUT/gcm-cpp.json"
BENCH_ITERS=5000 BENCH_SAMPLES=7 taskset -c "$CPU" /tmp/gcm-go > "$OUT/gcm-go.json"
BENCH_ITERS=5000 BENCH_SAMPLES=7 taskset -c "$CPU" node benchmarks/native/aes_gcm.js > "$OUT/gcm-js.json"
BENCH_ITERS=5000 BENCH_SAMPLES=7 taskset -c "$CPU" benchmarks/native/rust/target/release/goygram-bench-aes-gcm > "$OUT/gcm-rust.json"
"$P" benchmarks/render.py
```

See the [fresh-auth runner](mtproto/cold/README.md), [Telethon and Teleproto adapters](mtproto/cold/ADAPTERS.md), and [Grammers build](mtproto/cold/grammers/README.md). For all participants, pass repeated `--adapter NAME PROFILE_LIST JSON_COMMAND` options to the cold matrix. An example and the exact pinned commands are in [the matrix instructions](mtproto/cold/MATRIX.md). Separate Go and C++ Bot API cohorts compare only mutually supported methods in otherwise identical scenarios. For the detailed IGE matrix, run `ige_matrix.py` once in the main environment and with `--kurigram` in two isolated environments: `kurigram==2.2.28` alone, and with `kuricrypt==0.1.2`. Only merge rows with identical ciphertext hashes for each input size.
