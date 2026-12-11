# Cross-language Telegram HTML parsing

The Rust driver constructs two plain-text and seven actual markup cases, including a mixed emoji status card. It computes independent expected Unicode text, normalized entity types, UTF-16 boundaries, and URLs. Ferogram uses its published Rust parser API; Python and Node adapters call the SDK parsers directly. Only matching output is compared. Any semantic mismatch keeps the expected and observed outputs and mismatch count in a separate report; it is not assigned a speed rank.

Each implementation performs 15 batches per case. The driver rotates cases and rotates/reverses implementation order, so no library always runs first. Worker startup is excluded; no parse is called before timing. The last result of every batch is retained and validated after the timer stops, and normalizers run outside the timer. The JSON contains the 15 raw nanoseconds-per-call samples, their median, case group, and package provenance. GoyGram is labeled using the installed distribution version. The raw provenance includes the parser source and extension hashes and optionally the build reference and wheel SHA-256.

Install the exact GoyGram wheel under test and Telethon 1.46.0 in the Python environment. Install Teleproto and mtcute HTML from the benchmark's Node lock. From the benchmark directory:

```sh
GOYGRAM_BUILD_REF=source-commit NODE_PATH="$PWD/mtproto/node_modules" \
  cargo run --release --locked --manifest-path html/Cargo.toml -- \
  /path/to/venv/bin/python "$(command -v node)" "$PWD/html" "$PWD/results/html-comparison.json"
```

When comparing performance, bind to one otherwise idle CPU. This is an isolated HTML microbenchmark, not an MTProto network or message handling benchmark.
