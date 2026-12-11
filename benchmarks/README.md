# GoyGram v0.8.37 benchmarks

[Fresh MTProto](#fresh-mtproto) · [Established MTProto](#established-mtproto) · [Bot API](#bot-api) · [HTML](#html) · [TL and cryptography](#tl-cryptography-and-imports) · [Reproduce](#reproduce)

The current results use the installed v0.8.37 Linux x86-64 wheel with default settings. Rust runs the loopback fixtures and coordinates real SDK workers. Clients verify the replies. These are local measurements, not estimates of production Telegram latency. A result applies to its own workload and hardware. [Paired statistics methodology](stand/STATS.md).

## Fresh MTProto

Every trial starts a new process and TCP connection, negotiates a new authorization key, and verifies the first reply. The primary fixture computes both server DH values during timing. The protocol clock starts before opening the connection; the full process clock includes runtime startup, local schema setup where needed, and exit. There are no saved keys, warmup requests, or downloads. Each row contains 24 pairs and no failures, on client CPU 4 and fixture CPU 6 of a Xeon Platinum 8573C. Delay is added to each fixture reply.

| Workload | Protocol: GoyGram / Grammers | Full process: GoyGram / Grammers |
| --- | ---: | ---: |
| First send, 0 ms | **20.93** / 27.86 ms | 136.28 / **31.66** ms |
| Get state, 0 ms | 28.95 / 33.27 ms (inconclusive) | 165.77 / **37.82** ms |
| First send, 20 ms | **103.46** / 130.22 ms | 218.97 / **135.39** ms |
| Get state, 20 ms | **104.31** / 124.21 ms | 223.26 / **128.73** ms |

With no added delay, the paired first-send advantage was **1.30×** on the protocol clock; Grammers won on the full process clock. A separate diagnostic precomputed single-use server public values before the client clock. First send took 17.39 vs 23.87 ms in that diagnostic; the shared key was still computed and validated on every attempt.

![First send from a new TCP connection](30-mtproto-assembly-wire.png)

![Full process time through the first verified send](31-mtproto-assembly-launch.png)

[Live samples](results/mtproto-assembly-live.json.gz) · [Diagnostic samples](results/mtproto-assembly-diagnostic.json.gz) · [Paired results](results/mtproto-assembly-paired.json) · [Fixture and reproduction](mtproto/cold/README.md).

The wider seven-SDK matrix completed **1,376 of 1,380 attempts** across seven workflows and two delay settings. Its protocol-clock comparisons recorded 59 wins, 0 losses, 0 practical ties, 15 inconclusive comparisons and 4 incomplete comparisons for GoyGram. Failed peers remain in the records.

[Seven-SDK raw trials](results/mtproto-v0.8.37-matrix.json.gz) · [Failures](results/mtproto-v0.8.37-matrix-failures.json) · [Paired results](results/mtproto-v0.8.37-matrix-paired.json.gz).

A separate [installed manylinux wheel check](results/mtproto-assembly-manylinux.json.gz) repeated the first send in 12 pairs: 24.88 vs 31.94 ms on the protocol clock, and 149.79 vs 36.91 ms for the whole process. The distribution did not use custom CPU flags.

## Established MTProto

All 180 encrypted batches completed, with 18,000 verified RPC replies on newly authenticated single connections. No priming RPC. With 20 simultaneous requests and 20 ms added per reply, GoyGram reached **911 vs 780 RPC/s** (paired 1.16×) and median within-batch p95 was **21.91 vs 41.86 ms**. Concurrency 1 at the same delay was a practical throughput tie. With no added delay, Grammers won at concurrency 1 and 5; concurrency 20 was inconclusive. This test does not measure push updates or multiple accounts.

![Throughput on one authenticated MTProto connection](mtproto/established/results/throughput.svg)

[Full results and reproduction](mtproto/established/README.md).

## Bot API

Each SDK completed 15 batches per call, 60 requests per batch, one worker, and no priming. All 12,600 responses passed validation. The fixture is plain HTTP on loopback, without added delay or public Bot API limits.

| Library | getMe (RPC/s) | sendMessage, ASCII (RPC/s) |
| --- | ---: | ---: |
| GoyGram v0.8.37 | 4,029 | 4,052 |
| aiogram | 3,245 | 2,084 |
| python-telegram-bot | 679 | 592 |
| grammY | 841 | 868 |
| Telegraf | 851 | 862 |
| go-telegram/bot | 19,296 | 12,459 |
| tgbot | 23,229 | 19,247 |

GoyGram beat python-telegram-bot, grammY, and Telegraf in both calls. It beat aiogram for ASCII sendMessage; getMe was inconclusive. The Go and Rust SDKs were faster in both. SDKs can return the same values in different Python, Rust or Go data structures.

![Bot API getMe throughput](32-botapi-getme.png)

![Bot API sendMessage throughput](33-botapi-send.png)

[Raw trials](results/botapi-v0.8.37.json.gz) · [Paired results](results/botapi-v0.8.37-paired.json).

## HTML

GoyGram recorded 30 supported wins and four inconclusive results across 34 equivalent comparisons. Two comparisons with different outputs were excluded. Plain text is measured separately from marked-up text.

![HTML parsing with verified output](21-html-cross-language.png)

![Plain-text parsing without markup](25-html-plain-text.png)

[HTML samples](results/html-comparison.json) · [Paired results](results/html-paired-summary.json) · [Excluded outputs](results/html-comparison-mismatches.json) · [Reproduce](html/README.md).

## TL, cryptography and imports

- **TL:** Grammers had the lowest median in all seven cases. GoyGram had lower medians than Telethon throughout, and lower medians than Teleproto in five encoding cases. Teleproto had lower medians in both decoding cases.
- **AES-GCM:** with a reused key and 64 KiB, GoyGram encrypts in 9.34 µs and decrypts in 7.42 µs. Python's OpenSSL-backed API took 11.25 and 8.41 µs. At 256 B reused encryption, GoyGram and Go recorded nearly identical medians.
- **AES-IGE:** GoyGram and GTG were close on 64 KiB encryption. GoyGram had a lower decryption median at 64 KiB; GTG had lower medians in both directions at 4 KiB. Their key-context lifetimes differ.
- **Imports:** a bare import goygram took 1.15 ms inside the started interpreter and added 0.17 MiB of RSS. This is not time to a running client.

![TL codec comparison](19-tl-cross-language.png)

![AES-GCM with a reused key](24-gcm-reused-context.png)

[Tables, caveats and build provenance](results/crypto-tl-import-summary.md) · [TL samples](results/tl-comparison.json) · [GCM samples](results/gcm-release.json) · [IGE samples](results/ige-matrix.json) · [Import samples](results/legacy-import.json).

The [schema guide](mtproto/cold/SCHEMA.md) preserves earlier offline generator and local schema measurements. The [previous report](https://github.com/GoyGram/GoyGram/blob/e751faae0b43cc98123be1eaf373fee3c1e6697a/benchmarks/README.md) retains earlier cohorts with their original versions.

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
