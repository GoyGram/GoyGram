# No-warmup AES-GCM matrix

The Rust scheduler shuffles complete batches under the standard benchmark stand. A separate OpenSSL reference process prepares keys, inputs, and expected digests before any measured worker starts. Python and Go wrappers time only the library API and check the final output of each batch. Six backend–context pairs are measured (GoyGram, OpenSSL via Python cryptography, and Go, each with fresh and reused contexts), with no warmup or omitted batch. This public driver never measures an older GoyGram build as a peer.

From the repository root, use Rust stable and Go. Install cryptography 51.0.1 in a Python environment and build the GoyGram native extension under test, including its AesGcmContext API. Use paths to those existing tools rather than fetching dependencies inside the benchmark.

    cargo build --release --locked --manifest-path benchmarks/native/gcm-stand/Cargo.toml
    go build -o /tmp/goy-bench-gcm-go benchmarks/native/gcm-stand/go.go

Save this as a stand samples config, substituting absolute paths and a permitted Linux CPU:

    {
      "cpu": "3",
      "workers": [
        ["/path/to/goygram-bench-gcm",
         "/path/to/repo/benchmarks/native/gcm-stand",
         "/tmp/goy-bench-gcm-go",
         "/path/to/venv/bin/python",
         "/path/to/goygram/ext.abi3.so"]
      ]
    }

    cargo run --release --locked --manifest-path benchmarks/stand/Cargo.toml -- samples /path/to/config.json benchmarks/results/gcm-release.json

A fresh cipher is constructed for every measured API call. In reused mode a new owner is created for each batch before its timer. All modes allocate results; no filesystem or network operations are inside the timer.

Python dependency: cryptography==51.0.1.
