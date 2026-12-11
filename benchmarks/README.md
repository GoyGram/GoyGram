# GoyGram benchmarks

[Fresh MTProto](#fresh-mtproto) · [Established MTProto](#established-mtproto) · [Local schema](#local-schema-setup) · [Bot API](#bot-api) · [HTML](#html-entity-parsing) · [TL codec](#tl-codec) · [Cryptography](#cryptography) · [Imports and memory](#cold-imports-and-memory) · [Reproduce](#reproduce)

Rust runs the benchmark, local servers, cross-library validation, and PNG rendering. Thin Python, Go, and TypeScript adapters call their SDKs and check the API output. This is a set of independent benchmarks, not an overall library ranking. Older measurements are labeled; do not compare numbers across different runs.

**How to read outcomes:** The current MTProto and Bot API scorecards use paired trials. A practical tie requires the 95% interval to fall within the 0.9524–1.05× band. A win or loss requires the interval outside that band and an adjusted p-value of at most 0.05. The Rust analyzer uses 10,000 paired bootstrap draws and Holm-adjusted paired sign tests. Inconclusive means the experiment did not resolve the outcome. Failed trials are not retried or treated as fast replies. Older HTML and TL comparisons use the more limited descriptive rule of non-overlapping observed ranges and a median gap above 5%.

[Full win/loss/tie table (CSV)](results/paired-summary.csv) · [Paired statistics and exclusions (JSON)](results/paired-summary.json).

## Fresh MTProto

### Default Rust DH assembly: faster after process startup, not on full launch

The default GoyGram build uses AWS-LC's constant-time paired exponentiation for Telegram's validated DH group on supported Linux x86-64 CPUs. Other CPUs, portable builds and other groups retain the existing Rust path. Each sample starts a new TCP connection, uses a fresh authorization key, and verifies the same encrypted request and response. This uses the normal installed Python SDK, not a standalone Rust prototype. Each cell contains 24 paired trials on client CPU 4 and loopback DC CPU 6 of a Xeon Platinum 8573C. No trial failed.

| Workload, added delay per server reply | Connection through verified reply: GoyGram / Grammers | Process launch through exit: GoyGram / Grammers |
| --- | ---: | ---: |
| First send, 0 ms | **16.85** / 22.08 ms | 123.50 / **26.33** ms |
| Get state, 0 ms | **17.12** / 22.63 ms | 123.23 / **26.94** ms |
| First send, 20 ms | **98.90** / 130.48 ms | 234.42 / **136.55** ms |
| Get state, 20 ms | **98.39** / 123.51 ms | 214.68 / **128.52** ms |

All four protocol wins and four full-process losses passed the paired statistical test. For first send without added delay, the paired protocol speedup was **1.33×** (95% interval 1.27–1.38×). The full-process clock includes CPython and its imports, the local TL read and load where needed, and process teardown. Grammers ships generated TL. This does not measure a live Telegram DC or include downloads.

![First send from a new TCP connection](30-mtproto-assembly-wire.png)

![Full process time including the first verified send](31-mtproto-assembly-launch.png)

The separate diagnostic moves generation of each single-use *server public value* before timing. The client still generates a new secret and the server still computes and confirms the shared key. In that cohort, first send took **12.33 vs 18.05 ms** on the protocol clock and **118.44 vs 22.26 ms** on the full-process clock. This is not the default fixture.

[Raw live trials](results/mtproto-assembly-live.json.gz) · [Raw diagnostic trials](results/mtproto-assembly-diagnostic.json.gz) · [Paired statistics](results/mtproto-assembly-paired.json) · [Reproduce](mtproto/cold/README.md#reproducing-the-assembly-dh-comparison).

### Full cold launch: Grammers is still faster

This earlier installed build preceded the DH assembly change. It removed eager imports of the Bot API HTTP stack and the full application from MTProto-only startup. A Rust fixture verified the same operation for each SDK. The wall clock includes launching each fresh client process, importing its runtime, loading its local schema, exchanging a new key, verifying the reply, and exiting. No download, preloaded key, or warmup. Each cell used 15 matched trials at 0 ms added reply delay on CPU 2 (client) and CPU 5 (fixture).

| Workload | GoyGram development build | Grammers 0.12.0 | Gogram 1.7.71 |
| --- | ---: | ---: | ---: |
| First send, full launch | 144.01 ms | **27.93 ms** | 125.83 ms |
| Get state, full launch | 164.79 ms | **28.96 ms** | 133.38 ms¹ |

¹ Gogram completed 14/15 Get state trials; its median describes successful attempts. All first-send trials passed. The same first-send runs measured 24.21 ms for GoyGram and 23.52 ms for Grammers **from authentication to the verified reply**. This is not a win on either clock. In a separate local diagnostic, the imports used by the MTProto worker alone took 100.78 ms, before any schema was loaded or network operation attempted. A bare CPython process took 15.70 ms. Further improvements to the DH arithmetic do not remove that Python startup cost.

![Full launch through the first verified message](27-mtproto-full-launch.png)

[Raw launch trials](results/mtproto-launch-lazy.json.gz) · [Recorded failures](results/mtproto-launch-lazy-failures.json)


### Protocol timing without startup

Every trial starts a new process and TCP connection, exchanges a fresh authorization key, performs the requested operation, and verifies the reply. No prepared key, cached session, or warmup call. The SDK import, client setup before the timed connection, and local schema load are outside timing. The local schema is prepared beforehand. This timing does not include downloading or generating schema, and the stand does not connect to live Telegram. End-to-end local schema preparation belongs in a separate workflow measurement. The fixture delays each reply, so 20 ms below is **not** an estimate of Telegram network latency.

**55 wins · 0 losses · 0 practical ties · 18 inconclusive · 5 incomplete** across 78 workload–peer pairs for time to verified reply. The table shows selected medians in milliseconds (lower is better); the label in each peer cell is **GoyGram's** outcome against that peer. CPU labels name the worker and fixture cores. The CPU 2/5 run also records local schema setup outside the protocol timer. Compare libraries within the same row, not timings across rows run on different cores.

| Workload | GoyGram development build | Grammers | Gogram 1.7.71 | Telethon / cryptg | Telethon / OpenSSL | Teleproto | GTG |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Ping (0 ms, CPU 6/7) | 24.3 | 24.2 (inconclusive) | — | 86.7 (win) | 85.7 (win) | 180.9 (win) | 502.2 (win) |
| First send (0 ms, CPU 2/5) | 32.6 | 32.4 (inconclusive) | 112.7 (win) | 90.6 (win) | 93.2 (win) | 187.2 (win) | 487.5 (win) |
| First send (20 ms, CPU 2/5) | 126.6 | 147.3 (inconclusive) | 273.7 (win) | 237.6 (incomplete) | 228.0 (win) | 371.7 (win) | 944.5 (win) |
| 1 MiB upload (0 ms, CPU 2/5) | 53.9 | — | 193.7 (incomplete) | 217.0 (win) | 424.9 (win) | 318.8 (win) | 834.5 (win) |
| 1 MiB upload (20 ms, CPU 2/5) | 140.1 | — | 283.7 (incomplete) | 256.6 (win) | 482.6 (win) | 374.7 (win) | 876.8 (win) |

1373 of 1380 public trials completed. Medians describe completed trials only. Missing or incomplete cases are not counted as wins.

![Time to first message from a fresh MTProto connection](12-mtproto-first-send.png)

![Time to confirm every part of a 1 MiB upload on a new session](13-mtproto-file.png)

![Fresh TCP connection, RSA/DH exchange, and verified ping](15-mtproto-cold.png)

![Handshake versus total cold workload time](18-fresh-handshake-and-workload.png)

[Raw public trials](results/mtproto-release.json.gz) · [All scenario medians and handshake breakdowns](results/mtproto-summary.csv) · [Failed trials](results/mtproto-release-failures.json).

## Established MTProto

A separate test sends 100 `updates.getState` RPCs per batch on one freshly authenticated connection, with no priming RPC. All 180 batches passed, with 18,000 verified replies. At 20 ms added delay per reply and concurrency 20, GoyGram reached **912 vs 782 RPC/s** (paired 1.18×) and a median within-batch p95 of **22.58 vs 41.60 ms**. At concurrency 1 with the same delay, throughput was a practical tie. At zero added delay the observed medians favored Grammers at every tested concurrency; none of those throughput comparisons was conclusive after correction. This test does not measure incoming push updates or multiple accounts.

[Chart, all decisions, raw data, and reproduction](mtproto/established/README.md).

## Local schema setup

The installed-build breakdown below predates the lazy-import fix; the [DH assembly rerun](#default-rust-dh-assembly-faster-after-process-startup-not-on-full-launch) above is the latest process-startup comparison.

The MTProto timing above assumes schema inputs are available locally. The measurements here deliberately separate using those inputs at runtime from generating artifacts without a prepared output. Neither timing includes internet downloads. They answer different questions and should not be added together to infer a universal startup time.

### With local inputs: protocol timing and whole process

This installed-runtime run uses an installed package and a local schema where the library needs one. A fresh handshake is still required. The first-send fixture below has no added reply delay. **Auth and RPC** ends at the verified reply. **Process wall time** starts before spawning the worker and ends after exit, so it also includes imports, setup, local schema handling when applicable, and teardown. The difference between the two columns is **not** schema time. The direct local TL figure is reported only where the worker measures it; a dash does not mean zero cost.

| Library | Auth and RPC (ms) | Process wall time (ms) | Local TL load recorded (ms) | Successful trials |
| --- | ---: | ---: | ---: | ---: |
| GoyGram development build | 32.57 | 283.80 | 7.54 | 15/15 |
| GTG | 487.53 | 516.51 | 11.86 | 15/15 |
| Gogram 1.7.71 | 112.75 | 129.03 | — | 15/15 |
| Grammers | 32.43 | 37.00 | — | 15/15 |
| Teleproto | 187.25 | 593.79 | — | 15/15 |
| Telethon / OpenSSL | 93.20 | 509.63 | — | 15/15 |
| Telethon / cryptg | 90.62 | 508.44 | — | 15/15 |

597 of 600 trials completed across the six protocol and delay combinations. Its protocol samples are the CPU 2/5 arm of the paired MTProto comparison. Process wall time and local TL load are separate metrics, not part of the protocol score.

[Runtime samples](results/schema-local-runtime.json.gz) · [Runtime failures](results/schema-local-runtime-failures.json).

### Without prebuilt generated outputs: offline generation

15 executions per tool, starting from local source definitions and installed dependencies. The stand deletes each previously generated output before timing and verifies nonempty generated artifacts. These wall times are **not comparable as a library ranking**: the tools produce different artifacts with different build and validation work.

| Library or generator | Work performed | Median wall time (ms) |
| --- | --- | ---: |
| GTG schema bundle 237 | Packs the runtime TL bundle; checked byte-for-byte | 50.02 |
| Grammers 0.12.0 | Build script emits Rust source | 295.73 |
| Telethon 1.46.0 | Build hook emits TL classes and the RPC-error catalog | 760.01 |
| Teleproto 1.236.0 | Pinned generator emits compact JavaScript schema data and TypeScript declarations | 1,888.39 |
| GoyGram development build | No equivalent code generation stage; parses local TL during client setup | — |
| Gogram | Ships generated Go code; the matching generator was unavailable in the pinned source | — |

[Offline generation samples](results/schema-offline-codegen.json).

### From local definitions through the first verified message

This is an actual combined workflow, **not a sum of medians**. One outer clock covers preparation, the fresh handshake, the first verified send, and process exit. Telethon runs its official generator and imports those exact generated outputs; GoyGram directly parses the local TL sources. No schema is fetched over the internet. Each row completed 10/10 independent runs, with no reply delay and CPU cores 0/1.

| Library | Preparation inside the same outer clock | Setup through process exit (ms) | Auth and send within that run (ms) |
| --- | --- | ---: | ---: |
| GoyGram development build | Reads and parses local layer-237 TL in the process | 317.38 | 24.29 |
| Telethon / cryptg | Generates from local sources, then imports the generated code | 2,212.50 | 94.03 |
| Telethon / OpenSSL | Generates from local sources, then imports the generated code | 2,134.40 | 91.02 |

These are different preparation pipelines, not a ranking of already-installed clients.

[Raw combined source-to-message trials](results/schema-source-to-first-send.json.gz).

#### Separate cohort: build a distributable package from source

Teleproto's source workflow also needs a distribution build to consume the generated schema. That build is genuinely inside the outer clock; the verified send uses the resulting distribution. This is five successful trials per arm, separate from the ten-run Python source cohort.

| Library | Preparation inside the same outer clock | Setup through process exit (ms) | Auth and send within that run (ms) |
| --- | --- | ---: | ---: |
| GoyGram development build | Parses local layer-237 TL in the process | 452.64 | 32.00 |
| Teleproto | Generates from local TL, builds a distribution from those artifacts, and sends with that build | 24,644.17 | 208.36 |

[Raw source-build-to-message trials](results/schema-source-build-to-first-send-node.json.gz).

## Bot API

### Small Bot API calls: seven SDKs on one shared CPU core

The SDK and Rust fixture share pinned CPU core 4 in this separate run. Each case uses one worker, no added delay, 15 fresh processes per SDK, and 60 requests per process. The send case uses ASCII text. Both cases check equivalent responses. Values are the median of per-process requests/s; parentheses show GoyGram's throughput outcome against each SDK. Do not compare these numbers directly with the separate-core confirmation below.

| SDK | getMe requests/s | sendMessage requests/s |
| --- | ---: | ---: |
| GoyGram development build | 2,859 | 2,898 |
| aiogram 3.34.0 | 2,733 (inconclusive) | 1,771 (inconclusive) |
| python-telegram-bot 22.8 | 618 (win) | 519 (win) |
| grammY 1.48.0 | 773 (win) | 759 (win) |
| Telegraf 4.16.3 | 777 (win) | 774 (win) |
| go-telegram/bot 1.31.1 | 15,417 (loss) | 9,329 (loss) |
| tgbot 0.49.0 | 28,843 (inconclusive) | 16,508 (loss) |

**6 wins · 3 losses · 0 practical ties · 3 inconclusive** over 12 peer comparisons in this cohort. This does not rank the SDKs outside these two calls. The large tgbot getMe median gap did not pass the multiple-comparison-adjusted test on the shared core; the separate-core run below independently confirms a loss.

[Shared-core raw trials](results/botapi-small-shared-cpu.json.gz) · [Shared-core paired evidence](results/botapi-small-shared-cpu-paired.json).

### Development build: one-worker getMe

Eighteen fresh SDK processes per row, each issuing 100 requests over loopback with no added delay. The server checks the requests and the adapter verifies the first decoded response. Startup is excluded; the first HTTP call is included. Throughput uses the median of per-process rates. A validated model and a dictionary may represent the same wire data but require different work.

**0 wins · 2 losses · 0 practical ties · 1 inconclusive · 0 incomplete** for default throughput.

| SDK | Requests/s ↑ | First call (ms) ↓ | GoyGram vs SDK (throughput) |
| --- | ---: | ---: | --- |
| GoyGram development build | 2,350 | 2.04 | — |
| aiogram | 2,189 | 4.24 | inconclusive |
| tgbot | 10,688 | 0.59 | loss |
| go-telegram/bot | 8,505 | 0.75 | loss |

First-call latency is descriptive only; it is not the throughput ranking. The default honors proxy and .netrc settings. This end-to-end SDK benchmark does not isolate any single cause of a loss.

![Development build Bot API getMe median throughput](23-botapi-getme-release.png)

[Raw getMe trials](results/botapi-getme-release.json.gz).

### Development build: decode 50 updates per request

Independent cohort: 15 repeated SDK processes, each issuing 40 requests per tested scenario. Only SDKs returning the same fixture values are compared. This measures HTTP requests and decoding of full update responses, not application handlers. Each column shows median requests/s (higher is better), with **GoyGram's** throughput outcome against that SDK in parentheses. This cohort is adjusted separately from the MTProto/getMe scorecards.

| Scenario | GoyGram development build | aiogram | tgbot | Telego |
| --- | ---: | ---: | ---: | ---: |
| 1 worker, 0 ms | 2,428 | 544 (win) | 2,124 (inconclusive) | 2,213 (inconclusive) |
| 8 workers, 0 ms | 2,338 | 526 (win) | 2,263 (inconclusive) | 2,207 (inconclusive) |
| 1 worker, 20 ms | 46 | 43 (inconclusive) | 46 (practical tie) | 46 (practical tie) |
| 8 workers, 20 ms | 343 | 270 (win) | 320 (inconclusive) | 332 (inconclusive) |
| 20 workers, 20 ms | 670 | 341 (win) | 664 (practical tie) | 687 (inconclusive) |

**4 wins · 0 losses · 3 practical ties · 8 inconclusive · 0 incomplete** across 15 workload–peer comparisons. On the one-worker, no-delay row, GoyGram posts the highest median but its throughput lead over tgbot or Telego is inconclusive. On that same row, median within-batch p95 was 0.63 ms: lower than Telego (1.03 ms) and aiogram (2.66 ms), and inconclusive against tgbot (0.55 ms).

![Bot API: equivalent responses containing 50 updates](26-botapi-updates50-development.png)

[Raw 50-update runs](results/botapi-updates50-development.json.gz) · [Paired 50-update evidence](results/botapi-updates50-paired.json).

### Earlier response-batch and concurrency measurements

These are from the earlier GoyGram **0.8.35** run. They show how payload size and concurrency affect multiple SDKs; they do not predict the development build's performance in those workloads.

In the 50-update, one-worker case with no added delay, Rust **tgbot** processed 1,686 responses/s and GoyGram processed 725 responses/s. **tgbot is not the C++ implementation from the older benchmark.** The earlier C++ test also used a different stand. Those numbers are not a reversal for the same pair; C++ is not part of this scoreboard. This fixture measures fetching and decoding updates, not running application handlers.

![Bot API throughput by response batch size](10-botapi-updates.png)

![Peer Bot API throughput relative to GoyGram](11-botapi-heatmap.png)

![Go SDK Bot API throughput on shared methods](16-botapi-go.png)

[Full historical Bot API medians](results/botapi-summary.csv).

## HTML entity parsing

Five implementations parse nine fixtures. The Rust scheduler interleaves the libraries over **15 measured batches per fixture** and compares matching rounds. Only equivalent text, normalized entity types, UTF-16 offsets, lengths, and URL targets enter the timings. Ferogram preserves a literal ampersand escape in two URL targets; those two results are excluded, leaving 43 verified library–fixture results. This measures parsing, not splitting, Telegram network calls, or application handlers.

**Plain text is not markup.** The development build's plain-text shortcut leads both unformatted fixtures. For real markup, the full Rust parser (called through the Python API) has clear gains in the UTF-16 and repeated-report cases versus Ferogram, and in both escaped-URL cases versus equivalent peers. Bold/italic and inline code have close Ferogram medians (1.19 vs 1.20 µs and 1.21 vs 1.28 µs): neither a lead nor a practical tie was established. Ferogram has the lower median for adjacent styles (1.61 vs 1.78 µs), but that comparison did not pass the adjusted loss rule.

Selected medians, in microseconds per call (lower is better):

| Library | Plain ASCII | Plain Unicode | Bold and italic | UTF-16 offsets | Dense status card |
| --- | ---: | ---: | ---: | ---: | ---: |
| GoyGram development build | 0.10 | 0.12 | 1.19 | 1.19 | 2.66 |
| Teleproto 1.236.0 | 0.51 | 0.47 | 4.22 | 4.06 | 9.62 |
| Telethon 1.46.0 | 4.01 | 5.99 | 16.02 | 25.45 | 71.34 |
| mtcute HTML 0.32.8 | 1.35 | 1.23 | 3.96 | 4.05 | 7.92 |
| Ferogram parsers 0.6.8 | 0.40 | 0.41 | 1.20 | 1.42 | — |

**31 supported wins, no supported losses or practical ties, and 3 inconclusive** across 34 matched GoyGram–peer comparisons in these nine fixtures. The separate HTML analysis uses within-round paired bootstrap intervals (10,000 resamples), a 5% practical margin, and Holm-adjusted sign tests. The result is not a general SDK ranking or a cold-start benchmark; worker processes persist between batches.

![Plain-text shortcut, no markup](25-html-plain-text.png)

![Comparable markup entity parsing across libraries](21-html-cross-language.png)

[Raw HTML samples](results/html-comparison.json) · [Paired HTML evidence](results/html-paired-summary.json) · [Non-equivalent outputs](results/html-comparison-mismatches.json).

## TL codec

Python, Rust and TypeScript libraries must produce the same allocated encoded bytes or correctly decode and round-trip the same reply. Serialization inputs are prepared outside the measurement; encoding allocates a fresh result. Native static types and Python objects are not interchangeable in production, even when bytes match.

**GoyGram 0.8.36 snapshot.** 28 verified library–workload pairs across 7 workloads. Selected fixture: `long-message` (median µs/call, lower is better).

| Library | Language | Latency (µs) |
| --- | ---: | ---: |
| Grammers 0.12.0 | Rust | 0.14 |
| GoyGram 0.8.36 | Python/Rust | 1.61 |
| Telethon 1.46.0 | Python | 1.98 |
| Teleproto 1.236.0 | TypeScript | 17.64 |

Across all matched peers and fixtures: **8 wins · 8 losses · 5 ties/inconclusive**.

![TL encoding and decoding by implementation](19-tl-cross-language.png)

[All TL samples](results/tl-comparison.json).

## Cryptography

### AES-IGE

These backend measurements are from the earlier GoyGram 0.8.35 run. The expanded matrix adds direct Go and TypeScript libraries in separate rows and explicitly labels reused key schedules. Pyrogram delegates to its TgCrypto backend and is not an independent AES implementation. Each matrix row must agree on the same ciphertext digest and exact decryption output for the corresponding input. These are not transport timings.

![Original AES-IGE throughput](03-aes-ige-throughput.png)

![Original AES-IGE call latency](04-aes-ige-latency.png)

![Cross-language AES-IGE encryption](20-aes-ige-encrypt-matrix.png)

![Cross-language AES-IGE decryption](22-aes-ige-decrypt-matrix.png)

[Complete IGE backend measurements](results/ige-matrix.json).

### AES-GCM

A Rust scheduler randomizes complete batches; thin language adapters time only the relevant API calls. Expected outputs are prepared by a separate process before the workers start, and each worker checks its final batch output after timing. Every row retains all 16 batches, with no warmup or discarded rounds. Times are medians in microseconds per call (lower is better); parentheses show GoyGram's outcome against that library. Outcomes are descriptive: a win/loss needs non-overlapping observed ranges and a median gap over 5%.

Fresh calls initialize a new cipher for each operation. With reuse, one cipher is initialized before each timed batch and reused only within that batch. Workers persist between batches. Both modes allocate result bytes and include language calling costs; this is not first-call latency, vault disk I/O, or MTProto throughput.

**Fresh context: 2 wins · 2 losses · 8 inconclusive.**

| Payload & operation | GoyGram development build | OpenSSL (Python cryptography) | Go standard library |
| --- | ---: | ---: | ---: |
| 256 B decrypt | 0.55 | 1.10 (win) | 0.68 (inconclusive) |
| 256 B encrypt | 0.58 | 1.12 (win) | 0.82 (inconclusive) |
| 4,096 B decrypt | 1.87 | 1.68 (inconclusive) | 2.15 (inconclusive) |
| 4,096 B encrypt | 1.77 | 1.60 (inconclusive) | 2.14 (inconclusive) |
| 65,536 B decrypt | 30.88 | 11.61 (loss) | 36.86 (inconclusive) |
| 65,536 B encrypt | 30.29 | 12.04 (loss) | 37.30 (inconclusive) |

**Reused context: 2 wins · 4 losses · 6 inconclusive.**

| Payload & operation | GoyGram development build | OpenSSL (Python cryptography) | Go standard library |
| --- | ---: | ---: | ---: |
| 256 B decrypt | 0.35 | 0.51 (win) | 0.19 (loss) |
| 256 B encrypt | 0.36 | 0.54 (win) | 0.27 (inconclusive) |
| 4,096 B decrypt | 1.62 | 1.08 (loss) | 1.89 (inconclusive) |
| 4,096 B encrypt | 1.55 | 1.05 (inconclusive) | 1.67 (inconclusive) |
| 65,536 B decrypt | 31.92 | 9.93 (loss) | 31.97 (inconclusive) |
| 65,536 B encrypt | 30.81 | 9.90 (loss) | 32.48 (inconclusive) |

At 256 B with a reused context, Go decryption is faster; the encryption medians favor Go but do not clear the descriptive rule. OpenSSL is clearly faster at 64 KiB in both context policies; its reused 4 KiB decryption also beats the development build. The other 4 KiB comparisons were inconclusive.

![Cross-language AES-GCM, fresh cipher contexts](14-gcm-cross-language.png)

![Cross-language AES-GCM, reused cipher contexts](24-gcm-reused-context.png)

[All AES-GCM medians](results/gcm-summary.csv) · [Raw verified trials](results/gcm-release.json).

## Cold imports and memory

Earlier release snapshot. Each measured package load runs in its own Python or Node.js process. Interpreter startup is outside the timer; the first package load is in it. Current RSS delta is measured directly through procfs. Rust and Go are statically linked in these tests and do not offer an equivalent runtime package import, so they are not assigned made-up rows.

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

See [the schema benchmark guide](mtproto/cold/SCHEMA.md) for local inputs, exact clock boundaries, and offline rebuild examples.

Run from the repo root on Linux. Pin workers and servers to permitted CPUs on an otherwise quiet host. Local fixtures never connect to Telegram. Install Python 3.13, Node.js, and Go only to run their respective SDK adapters. Install Rust stable for the entire benchmark infrastructure.

1. Install exactly the Python and npm SDKs in [requirements.txt](requirements.txt) and [package-lock.json](mtproto/package-lock.json). Install the release under test in its own virtual environment. Install the optional Python AES-GCM comparator in a separate environment with [its own requirements](native/rust/requirements.txt).
2. Run `benchmarks/mtproto/build.sh /tmp/goy-fixture` to build the Rust DC, prepare a local pinned TL schema, and build the thin GTG Go adapters. The Git checkout and all dependency resolution finish before timing.
3. Build `stand`, `renderer`, `html`, `tl/grammers`, `native/rust`, `mtproto/bot-stand`, and `mtproto/bot-stand/tgbot` with `cargo build --release --locked --manifest-path benchmarks/<crate>/Cargo.toml`. The [Grammers cold adapter](mtproto/cold/grammers/README.md) needs its mock identity patch before building.
4. Build the thin Go adapters in `mtproto/go-botapi` and `mtproto/cold/gogram` and the Go AES-GCM worker in `native/aes_gcm.go`. See [example configs](config/) for eligible methods, pinned library versions, and worker arguments.

```sh
cargo run --release --locked --manifest-path benchmarks/stand/Cargo.toml -- cold /path/to/cold.json benchmarks/results/mtproto-release.json.gz
cargo run --release --locked --manifest-path benchmarks/stand/Cargo.toml -- tl /path/to/tl.json benchmarks/results/tl-comparison.json
cargo run --release --locked --manifest-path benchmarks/stand/Cargo.toml -- imports /path/to/imports.json benchmarks/results/legacy-import.json
cargo run --release --locked --manifest-path benchmarks/stand/Cargo.toml -- ige /path/to/ige.json benchmarks/results/ige-matrix.json
cargo run --release --locked --manifest-path benchmarks/stand/Cargo.toml -- samples /path/to/gcm.json benchmarks/results/gcm-cross-language.json
cargo run --release --locked --manifest-path benchmarks/mtproto/bot-stand/Cargo.toml -- /path/to/botapi.json
cargo run --release --locked --manifest-path benchmarks/renderer/Cargo.toml -- benchmarks/results benchmarks benchmarks/results
```

To rerun the scoped AES-GCM matrix, use the [Rust GCM scheduler and worker instructions](native/gcm-stand/).

Historical single-library and regression diagnostics are not part of the public scoreboard. The [previous published snapshot](https://github.com/GoyGram/GoyGram/tree/v0.8.36/benchmarks) remains unchanged.
