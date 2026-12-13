# GoyGram 2.0.0: network, calls and secret chats

129 loopback scenarios across four parts of the 2.0.0 release. For head-to-head results and coverage of all 129 rows, use the [peer comparison](peers/COMPARISON.md). The original solo runs below are retained for diagnosis, not used as a comparison cohort.

| Area | Scenarios | What runs inside the clock |
| --- | ---: | --- |
| [Rust TCP transport](results/main/README.md#native-network) | 25 | Verified packets from 32 B to 1 MiB, small acknowledgments and asymmetric 256 KiB payloads, window sizes 1/8/32, one and four links, the event queue and Linux direct receive, peer-close recovery, item/byte queue limits, and failover from a stalled HTTP CONNECT route. |
| [Encrypted MTProto](results/main/README.md#encrypted-mtproto) | 48 | Fresh DH and first pong; validated state RPC bursts; 1 MiB uploads from memory or through the native disk path; sequential and parallel downloads to memory or disk. Run at 0, 5 and 20 ms of added per-response delay. |
| [Calls and media](results/main/README.md#calls) | 26 | P2P voice and video setup; group DTLS-SRTP setup; Opus, H.264, VP8 and VP9 over local UDP; conference audio encryption and epoch rotation; presentation join/leave; encrypted signaling; TCP RTMP publishing; a mocked live segment reader; Ogg/IVF container round trips. |
| [Call frame timing](results/delivery/README.md#call-delivery) | 17 | P50/P95/P99 of validated frame delivery, adjacent delay variation, total RTP packets and payload bytes. Includes two-way Opus, H.264 and mixed audio/video. |
| [Secret chats](results/main/README.md#secret-chats) | 13 | Explicit acceptance and first delivery, fresh key exchange, default rekey, persisted state reopen, read/delete/TTL actions, a recovered delivery gap, UTF-8 messages and batches, and encrypted file round trips through memory and disk. |

## How to read the numbers

- **Two deliberately separate network clocks.** The Rust TCP suite calls the 2.0.0 network crate directly and uses no MTProto crypto. The encrypted suite drives an installed 2.0.0 wheel through a real local TCP connection, validates encrypted replies and verifies upload parts and the downloaded SHA-256. It is not a mock of the GoyGram socket stack. Neither numbers from one suite nor added delays represent the public Telegram network.
- **Fresh means fresh.** Each fresh-ping operation negotiates its own key, without a saved session, and times connection through verified pong. A sustained RPC or file sample gets a new connection per worker and authenticates before its own clock. Local schema loading, fixture startup and downloads are outside the workload clock; process wall time remains in the raw data. An auxiliary file lane can reuse that worker's freshly negotiated key. It is not reused across samples.
- **File scope.** The encrypted suite validates eight 128 KiB parts per MiB; the sequential download also verifies the end-of-file response. The steady application payload is reported in MiB/s, without headers. Upload uses real Rust/Python I/O and network code; disk cases use temporary files on this host and do not claim cold-storage or drive throughput. For MTProto download, destination verification happens immediately after the timed operation. In secret chats, destination writes and the recipient verification hash are in the timed path; parts and signaling stay in-process in that fixture.
- **Media scope.** Frame cases use synthetic encoded payloads, not microphone/camera capture, encoding, decoding or rendering. P2P and SFU media use real local UDP; simulated Telegram control messages are separate. Group extra end-to-end encryption is exercised for Opus only; group video is SRTP. Presentation cases verify the join/leave API, not actual screen capture. Local RTMP publishing uses TCP and checks output; the live-read case does not connect to Telegram. No TURN relay, uncontrolled loss/jitter, or official-client media interoperability is tested; loopback success is not a claim about them.
- **Latency scope.** Frame timing is from application send through receiver verification on one local clock. The two-way case uses the slower of the two deliveries for each exchange. Adjacent variation is the p95 of the absolute change from one observed delivery duration to the next, not RFC 3550 network jitter. An undelivered or invalid frame fails the sample instead of silently vanishing from the percentile calculation.
- **Secret-chat scope.** Signal/receipt/TTL/delete flows check state and payloads, not wall-clock message expiry. Reopen closes and opens persisted stores in the same process, checks the existing chat/key and delivers another message. Rekey includes traffic that triggers the library's default rotation threshold and delivery under the new key. The local peers are genuine library managers; the broker simulates Telegram relay and file parts.
- **Fair comparisons.** No GoyGram-vs-GoyGram leaderboard and no extra runtime flags. Comparisons across payload sizes/windows in the original runs are local capacity diagnostics, not SDK comparisons. Use the paired report for those. There is no controlled matching TDLib/WTelegram peer or public-network account in these runs, so they have no synthetic timing rows. Their earlier supported measurements stay in the [2.0.0 release report](../README.md).

[112-case report](results/main/README.md) · [17-case frame report](results/delivery/README.md) · [Rust Link details](network/README.md)

## Reproduce

From the repository root on Linux, with CPython 3.13 and Rust stable. Set the CPU affinity in each config to cores available on your machine. The published run used seven independent worker processes per case, and the Rust runner shuffles case order per round with a recorded seed. Downloads and builds finish before the measurement.

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install goygram==2.0.0
cargo build --release --locked --manifest-path benchmarks/native-v2/stand/Cargo.toml
cargo build --release --locked --manifest-path benchmarks/native-v2/network/Cargo.toml
cargo build --release --locked --manifest-path benchmarks/mtproto/cold/dc/Cargo.toml

mkdir -p /tmp/goygram-bench/schema
for part in api mtproto; do
  curl -fsSLo "/tmp/goygram-bench/schema/builtin_$part.tl" \
    "https://raw.githubusercontent.com/i-execute/GTG/a425eaf57f7c84fc58261dc1b41d87fe6b5bc6f9/schema/builtin_$part.tl"
done
(cd /tmp/goygram-bench && sha256sum -c <<'HASHES'
8a1c4c46f42ec4dc4ce837284494a98b019ae6e8cbcfcf710a39fccdb21dcf41  schema/builtin_api.tl
40c10255afb6cfcbcfc190a457a53b66ec9e410f6418cd97cc4c276709a739a9  schema/builtin_mtproto.tl
HASHES
)

stand=benchmarks/native-v2/stand/target/release/goygram-native-bench
"$stand" benchmarks/native-v2/2.0.0.json /tmp/local-native-main
"$stand" benchmarks/native-v2/2.0.0-call-delivery.json /tmp/local-native-delivery
gzip -n /tmp/local-native-main/raw.json /tmp/local-native-delivery/raw.json
```

The raw JSON stores one record per fresh worker, including workload and full-process clocks. The Markdown tables use across-batch medians. Seven batches are not used to estimate a cross-batch p95 or a statistical win. Where a worker records per-frame or per-RPC latency, the reported percentiles are within that worker, summarized across repetitions in the metrics column. The hardware and wheel hash are recorded in each result's provenance.
