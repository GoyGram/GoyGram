# Cross-language Telegram HTML parsing

The Rust driver constructs eight cases and independently computes the expected Unicode text, normalized entity types, UTF-16 offsets and lengths, and link URLs. The Python and Node adapters use the public SDK parsers. Ferogram parsers 0.6.8 is linked directly through its published Rust parser API. Any semantically mismatched row goes into a separate mismatch report and is excluded from the cross-library comparison; this report is not a speed or correctness ranking for unsupported syntax.

Each implementation performs seven timed batches; setup, process startup and output normalization are outside the timer. The Rust driver calculates the median nanoseconds per call. All cases use equal inputs and independent fresh parser outputs. This is a synthetic local microbenchmark, not an MTProto network or message handling benchmark.

Install GoyGram 0.8.36 and Telethon 1.46.0 in a Python environment, and use the benchmark's versioned Node package lock for Teleproto and mtcute HTML. For reproducible local invocation with the correct Node resolution, from the benchmark directory run:

```sh
NODE_PATH="$PWD/mtproto/node_modules" cargo run --release --locked --manifest-path html/Cargo.toml -- \
  /path/to/venv/bin/python "$(command -v node)" "$PWD/html" "$PWD/results/html-comparison.json"
```

Pin the build to one otherwise idle CPU if comparing performance. Do not treat close or noisy medians as practical advantages.
