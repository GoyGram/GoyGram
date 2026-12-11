# Established, newly authenticated MTProto transport

This is a separate test from cold startup. No dry runs or priming RPCs are done. Every measured batch begins on a new single transport authenticated by a real loopback MTProto RSA/DH exchange; setup time is stored but excluded from the RPC span. Both clients use unmodified public application-wire behavior in their low-level transports and bare SDK request interfaces, without Telegram account login, invoke-with-layer metadata, configuration discovery, saved auth keys, internet, or a public Telegram DC. GoyGram uses its normal CPython/native transport and Grammers 0.12.0 its normal Rust sender and codec; the benchmark-only Grammers patches add loopback RSA fixture trust and expose the existing internal enqueue method without modifying it. Neither client performs an unrelated init RPC. This tests getState request/response, not server-initiated updates or end-user startup.

The fixture decrypts and validates each request, sends an encrypted response and counts accepted calls. Both SDK adapters parse and check all five fields plus the expected constructor. The harness refuses samples unless both call count and response validations are exact. The 24 byte logical TL result excludes encryption envelope size. Failure sidecar records all failed samples rather than filling gaps or retrying selectively.

Each SDK takes 15 fresh paired batches per profile, run sequentially in alternating order on client CPU3 and fixture CPU7. Concurrency 1, 5, and 20 is a fixed-width request wave; no rolling refill or multiple connections. Each batch has 100 timed requests. The fixture delays each reply by 0 or 20 milliseconds; it is not a measured Internet RTT. The harness includes SDK work and fixture work; the thread-per-request fixture may constrain faster SDKs and the shared virtual host may add noise. Nanoseconds come from Rust Instant or Python perf_counter_ns. Per-request delays start at SDK call entry; Grammers records completion after a sender step dispatches the response. The batch metric includes work to schedule all calls and validate each result. No portability, multi-connection, power, memory, or real-world push update claim is made.

## Captured result

![Median RPC/s for GoyGram and Grammers at three concurrency levels](results/throughput.svg)

All 180 SDK batches completed, validating 18,000 RPC responses with no discarded attempts. At 20 ms fixture response delay and 20 concurrent requests, GoyGram delivered 912 RPC/s versus 782 for Grammers (paired 1.181×, 95% CI 1.159–1.187) and per-batch p95 was 22.58 ms versus 41.60 ms (paired 1.869× latency advantage, 95% CI 1.808–1.944). At concurrency 1 with the same delay, throughput is a supported practical tie. With no added delay the raw medians favor Grammers at all three concurrency levels, but all three throughput comparisons are inconclusive after correction. The full report retains all decisions and probabilities; a practical tie is not an inconclusive result.

- [Paired report](results/paired.md) and [machine-readable statistics](results/paired.json)
- [Compressed raw results](results/raw.json.gz) and [failed attempts](results/failures.json)

## Reproduce

Start in this directory on Linux with a CPython 3.13 virtual environment at `.venv`, install the GoyGram wheel being tested, and stage the local layer-237 TL schema as `schema/builtin_api.tl` and `schema/builtin_mtproto.tl` (see [schema fixture reproduction](../cold/SCHEMA.md)). The recorded GoyGram wheel has package metadata 0.8.36 and is development commit `00770f6`; do not label it the PyPI wheel. Build the sibling Rust fixture and both Rust executables:

```sh
cargo build --locked --release --manifest-path ../cold/dc/Cargo.toml
./grammers/stage-dependencies.sh
cargo build --locked --release --manifest-path grammers/Cargo.toml
cargo build --locked --release --manifest-path run/Cargo.toml
cp config.json local-config.json
# Set client_cpu and fixture_cpu in local-config.json to different allowed CPUs.
./run/target/release/established-stand local-config.json local-raw.json
```

The exact Grammers crates and patches are pinned by crate SHA256 and `grammers/Cargo.lock`. The adapters do not download a schema or start network discovery at run time. Use `stats-config.json` as a template pointing to any new raw JSON and its failure sidecar. To rebuild the committed report/figure from captured data:

```sh
cargo run --locked --release --manifest-path ../../stand/Cargo.toml -- stats stats-config.json results/paired.json
cargo run --locked --release --manifest-path run/Cargo.toml --bin chart -- results/paired.json results/throughput.svg
```

Captured CPU affinities and the clean worker environment are recorded in the raw data/config. The stats parser uses the per-batch result format also used by the Bot API benchmark; the protocol measured here is MTProto.
