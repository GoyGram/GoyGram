# Full cold matrix

Build the [Rust fixture](dc/README.md), compile the peer SDK workers, and copy [the example config](../../config/cold.json) to a working path. Set the absolute paths and choose allowed CPUs. Run the Rust orchestrator:

```sh
cargo run --release --locked --manifest-path benchmarks/stand/Cargo.toml -- cold cold.json /tmp/fresh-mtproto.json.gz
```

Each adapter receives only a local fixture address and generated public trust anchor, then negotiates its own session. For the same profile all participating libraries see the same payloads and delay. Connection topology can differ by SDK: for example, one library can reopen TCP after negotiation. The Rust fixture accepts that second socket only for the same freshly negotiated key and only once. Authentication failures are in the neighboring `*.failures.json`; they are not replaced by retries. Verify response counts before interpreting timing differences.
