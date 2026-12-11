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



## Charts

| Original coverage | New views |
| --- | --- |
| [01 Cold imports](01-cold-import.png) | [08 HTML workloads: speedup dot plot](08-html-workloads.png) |
| [02 RSS delta](02-rss-memory.png) | [09 HTML outcome breakdown](09-html-outcomes.png) |
| [03 AES-IGE throughput](03-aes-ige-throughput.png) | [10 Bot API update-batch scaling](10-botapi-updates.png) |
| [04 AES-IGE latency](04-aes-ige-latency.png) | [11 Bot API throughput heatmap](11-botapi-heatmap.png) |
| [05 TL codec throughput](05-tl-codec.png) | [12 Fresh MTProto message](12-mtproto-first-send.png) |
| [06 Realistic TL decode percentiles](06-loads-latency.png) | [13 Whole upload wall time](13-mtproto-file.png) |
| [07 Vault AES-GCM](07-aes-gcm-vault.png) | [14 Cross-language AES-GCM](14-gcm-cross-language.png) |
| | [15 Fresh MTProto key exchange](15-mtproto-cold.png) |
| | [16 Go Bot API SDK](16-botapi-go.png) |
| | [17 C++ Bot API SDK](17-botapi-cpp.png) |
| | [18 Handshake versus total workload](18-fresh-handshake-and-workload.png) |

The donut shows the share of the fixed HTML cases, not representative traffic share. No 3D perspective is used because it distorts slice proportions.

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
