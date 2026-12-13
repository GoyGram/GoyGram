# GoyGram 2.0.0 native TCP transport

These cases call GoyGram's public Rust `goygram-net::Link` API at the published 2.0.0 source revision. The crate is built with the release profile and the network dependency versions from the 2.0.0 wheel's Cargo lock. The same process hosts a separate loopback fixture; no external address, Telegram account, real credential, Python interpreter, RPC, TLS or cryptography is involved. The HTTP CONNECT case uses a synthetic loopback endpoint and does not act as a reusable proxy.

```sh
cargo build --locked --release --manifest-path benchmarks/native-v2/network/Cargo.toml
target=benchmarks/native-v2/network/target/release/goy-bench-network
"$target" LIST
"$target" tcp-echo-256b-20ms-c32 256
"$target" tcp-send-queue-byte-backpressure 25
```

Each operation sends a serial and checks the complete request payload at the fixture and the complete independent response payload and serial at the client. A mismatch, unexpected event or timeout exits nonzero. One operation is one verified request/response on data cases, or one validated lifecycle trial in the four lifecycle cases. `verified_bytes` counts bytes verified at both endpoints, including serials and excluding TCP/Intermediate headers; dividing by elapsed time yields **aggregate bidirectional payload throughput**, not upload or download capacity. No warmup requests are performed.

- `tcp-echo-*`: equal request and response payloads, 32 B through 1 MiB. Running one or four connections with bounded per-link windows exposes single-flight latency and pipelined throughput separately. The timer starts after link readiness and worker creation, and ends after all workers report completion. The packet latency clock starts before frame construction and ends when the reply is checked.
- `tcp-*-256k-*`: asymmetric 256 KiB data and 32 B request/ack. This is in-memory payload transport, not Telegram file transfer.
- `*-5ms-*` and `*-20ms-*`: deterministic per-response delay imposed at the destination. Independent replies become eligible based on each request's arrival; no artificial sleep serialized per request. This is not measured internet RTT.
- `tcp-direct-rx-*`: Linux-only readiness poll plus the actual `DirectRx::read_frames` callback. Other profiles read via the public event queue and `receive_batch`.
- `tcp-recover-after-peer-close`: establish and check the link, then send an orderly synthetic disconnect command; time until the next connection completes a verified echo. Includes the engine's reconnect backoff. The baseline echo is excluded.
- `tcp-send-queue-*-backpressure`: hold CONNECT completion, fill the outbound queue to the known item or byte ceiling, require the next submission to be rejected, then time releasing the gate and checking all sends including the retried packet. The intentionally prefilled queue is a diagnostic; its fill time is outside the interval. It is not ranked against normal throughput.
- `tcp-failover-stalled-connect`: stall the preferred route at CONNECT, verify the direct fallback is selected, and check the first request/response. Also reports the route-ready percentile before that echo. The fixed candidate launch schedule is included.

For lifecycle cases, `elapsed_ns` is the sum of individually timed trials, excluding setup between trials. For sustained workloads, it is the wall clock of the whole batch. Latency metrics are nearest-rank percentiles of **absolute** duration samples, pooled across connections within one run. In Linux the peak RSS covers the worker's life; CPU time covers the workload including setup. Both include fixture and client threads, not standalone engine resource cost.
