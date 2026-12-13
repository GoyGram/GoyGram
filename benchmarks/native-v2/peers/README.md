# Head-to-head coverage of the 129 native workloads

[Comparison table for all cases](COMPARISON.md) · [Original workload definitions](../README.md)

The original solo runs are not used in the head-to-head ratios. Each numerical comparison comes from rerunning GoyGram 2.0.0 with its peer on the same fixture, with the same input and number of verified operations. The table shows seven or other explicitly recorded fresh-process repeat pairs. Ranking claims should not be inferred from small differences on a shared host.

- **SDK** compares independent SDK code on the matching operation. These rows still have a precise scope: for example, an established MTProto transfer over a fixture does not benchmark the Telegram CDN or model an entire application.
- **Reference** is an independent implementation of a lower layer or a file format. It is included only when the reference and GoyGram clocks do the same work at that layer, and isn't called a complete Telegram client.
- **Not compared** means no defensible measurement for that row with the tested peers and available fixture. It does not mean an operation is impossible in every other client. There is no invented zero, timeout-as-latency, or number from a different workload.
- Clocks exclude interpreter startup unless the workload explicitly asks for a full process. Fresh transport workloads include key exchange and first validated reply; established ones start after setup. For numerical rows with bytes, the table uses identical verified byte counts, not encrypted size or kernel reads.

## Encrypted MTProto

[Telethon 1.46.0](https://pypi.org/project/Telethon/1.46.0/) and [cryptg 0.6.1](https://pypi.org/project/cryptg/0.6.1/) use Telethon's real TCP Intermediate sender, authorization and TL classes. There is no preloaded key in fresh runs. The same test-only RSA identity is registered for the local server. Telethon's adapter composes the file-part RPCs with fixed windows, so the parallel rows do not claim that Telethon's convenience upload method exposes that window. The delayed parallel download starts its first part on the home session and opens additional local links using the key just negotiated by that worker, as in the GoyGram fixture. Both sides check each wire RPC, acknowledged parts and the file SHA-256. File hashes on download are checked outside the timed interval in both workers.

Install the exact packages in the directory used for the stand and build the fixture using the [native reproduction steps](../README.md). From the repository root:

```sh
.venv/bin/python -m pip install 'Telethon==1.46.0' 'cryptg==0.6.1'
cargo build --release --locked --manifest-path benchmarks/native-v2/stand/Cargo.toml
stand=benchmarks/native-v2/stand/target/release/goygram-native-bench
"$stand" benchmarks/native-v2/peers/mtproto-paired.json /tmp/mtproto-paired
gzip -n /tmp/mtproto-paired/raw.json
```

The other peer and reference configurations sit next to their retained raw data. The report generator validates pairing by repeat, operation count and byte count against the original scenario inventory.

```sh
cargo run --release --locked --manifest-path benchmarks/native-v2/stand/Cargo.toml \
  --bin compare -- benchmarks/native-v2/peers/manifest.json /tmp/native-comparison.md
```

## Plain TCP framing

The two [reproducible TCP references](../network-peers/README.md) use the [official Telegram MTProto core](https://github.com/TelegramMessenger/mtproto-engine) and [Grammers' Intermediate transport codec](https://codeberg.org/Lonami/grammers). Both are driven by a benchmark-owned Tokio socket loop. The standalone codecs do not stand in for either product's encrypted Telegram client. The fixture, verified content, request/response sizes, windows, delay and reply counts match the GoyGram TCP operation. Queue rejection thresholds, reconnect and route-selection rows stay unscored because the public codecs do not expose equivalent behavior in this fixture. A separate [DirectRx companion run](results/direct-rx/comparison.md) matches only the observable TCP workload and differs in receive strategy: GoyGram uses DirectRx, the reference clients normal Tokio reads. The primary timed batch clock matches, but the per-packet p95 observations differ and should not be ranked against each other.

[Matched TCP sample archive](results/network/raw.json.gz) · [Throughput and per-request p95](results/network/paired-matched.md)

## Call media and containers

[Call peer methods, coverage, pinned builds, matched raw samples and RTMP through-close appendix](../call-peers/README.md). Pion is an established SRTP/RTP transport reference, and PyAV/FFmpeg is a container reference; neither is counted as a Telegram call SDK. The separate RTMP through-close run uses the same byte results but a different end-of-clock than the original case. Its timing does not replace the original row.

[Grammers 0.12.0's encrypted sender](grammers/README.md) is a second SDK for all 15 matching ping and state workloads. The same fixture verifies fresh key exchange and each response; only the synthetic RSA trust entry and visibility of the sender queue are patched for testing. Its built-in small-file upload uses fixed 512 KiB chunks and a different concurrency policy, not the 128 KiB/window workload tested here. [Raw pairs](results/grammers/raw.json.gz) · [Request p95 and paired medians](results/grammers/paired.md)

[Telethon/GoyGram primary samples](results/mtproto/raw.json.gz) · [Retained setup failure](results/mtproto/failures.json). Telethon had one authorization failure before an established 5 ms sequential-download trial. The first run remains in the report at 6/7 paired batches with no ratio. A [separate confirmation](results/mtproto-confirm/raw.json.gz) reruns both implementations for all seven trials of that case with identical settings; nothing is substituted into the first cohort. Reproduce the confirmation with [this config](mtproto-confirm.json).

## Secret chats

[Peer adapters, exact scope and caveats](../SECRET-PEERS.md).

- The seven matched application workflows include acceptance plus first delivery, gap recovery, small batches, three exact text sizes and the in-memory file round trip.
- Five workflows report descriptive times but no ranking factor: establishment (DH checks differ), default rekey (traffic before trigger differs), encrypted-store reopen (startup work differs), and both disk files (extra at-rest protection in the Node peer).
- The TTL/read/delete result is a diagnostic: both sides validate the same service actions and update a recipient TTL, but WTelegram uses an application callback and a small state map, rather than GoyGram's native state-management implementation.

[Paired tg-secret and tg-secret-core samples](results/secret/raw.json.gz) · [Initial larger-batch failures](results/secret-initial/failures.json). The primary secret text-batch comparison uses two batches of 32 messages per run, below either default rekey threshold. The separate initial trial used 12 batches and most peer runs failed under the rekeying fixture; its results are retained but are not scored.

Install the exact secret peers in separate dependency environments and run the paired config using the Rust stand:

```sh
python3.13 -m venv .bench-tgsecret
.bench-tgsecret/bin/python -m pip install 'tg-secret==0.1.3' 'kurigram==2.2.28' 'cryptg==0.6.1'
npm ci --prefix benchmarks/native-v2/secret-node --ignore-scripts
stand=benchmarks/native-v2/stand/target/release/goygram-native-bench
"$stand" benchmarks/native-v2/peers/secret-paired.json /tmp/secret-paired
gzip -n /tmp/secret-paired/raw.json
```

For the WTelegram in-memory file and controls pairs, use the same Rust stand with the [WTelegram configuration](wtelegram-paired.json). [Raw verified pairs](results/wtelegram/raw.json.gz).

```sh
dotnet build -c Release benchmarks/native-v2/secret-wtelegram/SecretWTelegram.csproj
benchmarks/native-v2/stand/target/release/goygram-native-bench \
  benchmarks/native-v2/peers/wtelegram-paired.json /tmp/wtelegram-paired
gzip -n /tmp/wtelegram-paired/raw.json
```
