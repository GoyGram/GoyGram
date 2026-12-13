# Additional TCP Intermediate transport implementations

On the 18 established plain-TCP data workloads in `../network/`, this worker runs the
same loopback fixture, checks both complete payloads and serial order, and applies the
same payload sizes, connection count, operation count, and maximum in-flight window.
The release sources are pinned in `Cargo.lock`:

- **Telegram mtproto-core + Tokio:** the official
  [mtproto-engine source](https://github.com/TelegramMessenger/mtproto-engine/tree/f2807beb89bc0d33dd4613a1d6297fa1096f7362)
  provides the public Intermediate `encode_frame` and `FrameDecoder`. The benchmark
  drives those functions over Tokio TCP, not the private official connection engine.
  That engine's public `TransportStream` adds obfuscation even without a proxy
  secret, which is a different wire workload and is not timed here.
- **Grammers 0.12.0 transport + Tokio:** Grammers provides the published
  [Intermediate `Transport`](https://docs.rs/grammers-mtproto/0.12.0/grammers_mtproto/transport/struct.Intermediate.html)
  implementation, including the preamble, pack and unpack. This is not the SDK's
  higher-level sender: the benchmark drives the codec over the same Tokio socket
  driver as the Telegram codec. The wrapper checks the complete frame boundary
  before asking Grammers to unpack an incoming frame.

These transport-only measurements include the respective codec and the thin
socket driver, not Python, crypto, authentication, Telegram API calls or the
competitors' higher-level queue and route implementations. Client setup and the
transport preamble are outside timing, with no warm-up requests. Timing starts
after all clients have connected and stops when all verified replies have arrived.
Absolute p50/p95/p99 are nearest-rank samples, from constructing the individual
request to validating its response. Report rank only on the matched cases.

**N/A for both competitors:** GoyGram's three specifically named direct-reader
cases and four lifecycle cases. Neither API has the identical receiver handoff,
queue limits, reconnect or route race; those mechanics must not be manufactured
by the benchmark driver or inferred from these results.

```sh
CARGO_NET_GIT_FETCH_WITH_CLI=true cargo build --locked --release \
  --manifest-path benchmarks/native-v2/network-peers/Cargo.toml
target=benchmarks/native-v2/network-peers/target/release/goy-bench-network-peers
"$target" telegram-core LIST
"$target" telegram-core tcp-echo-256b-c32 128
"$target" grammers tcp-echo-256b-c32 128
```

Build both GoyGram's native benchmark and the Rust stand before running paired
samples from the repository root. Adjust the CPU mask in the sample config to
match the measurement host. The wrapper limits the unchanged GoyGram binary's
inventory to the intersection with the peer cases, without changing its timed
path.

```sh
cargo build --locked --release --manifest-path benchmarks/native-v2/network/Cargo.toml
cargo build --locked --release --manifest-path benchmarks/native-v2/stand/Cargo.toml
benchmarks/native-v2/stand/target/release/goygram-native-bench \
  benchmarks/native-v2/network-peers/matched.example.json /tmp/tcp-comparison
```

## Same workload with GoyGram's Linux direct receiver

A separate run aligns the three direct-Rx cases with the exact same sizes,
windows, connection counts, and reply delays in the two peers' **normal Tokio
read** path. This is an observable-workload comparison of different receive
strategies, not a comparison of equivalent direct-read APIs or full SDKs.
All three clocks exclude TCP setup and the client preamble; GoyGram excludes
its initial DirectRx handoff as well. The batch clock spans worker release to
the last verified reply. GoyGram records packet latency as completed validation
batches are delivered to the consumer; the two reference workers record it on
each completed frame. Keep that batching distinction in mind for p95.

| GoyGram DirectRx | Peer normal-read workload | Payload request → reply | Max in flight |
| --- | --- | --- | ---: |
| `tcp-direct-rx-256b-c1` | `tcp-echo-256b-c1` | 256 B → 256 B | 1 |
| `tcp-direct-rx-256b-c32` | `tcp-echo-256b-c32` | 256 B → 256 B | 32 |
| `tcp-direct-rx-download-256k-c8` | `tcp-download-256k-c8` | 32 B → 256 KiB | 8 |

```sh
benchmarks/native-v2/stand/target/release/goygram-native-bench \
  benchmarks/native-v2/network-peers/direct-rx.example.json /tmp/tcp-direct-rx-comparison
```
