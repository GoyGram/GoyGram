# Rust MTProto benchmark fixture

This test-only data center binds to an ephemeral port on IPv4 loopback. The server starts with a newly generated 2048-bit RSA key, emits its public key and address as JSON, and negotiates an independent authorization key with each client. It accepts both request constructors and both authenticated RSA envelopes exercised by the SDK adapters. The public DH group matches the one in [Telegram's example](https://core.telegram.org/mtproto/samples-auth_key); only the public group is fixed. No saved authorization key or account is used.

```sh
cargo build --locked --release
cargo test --locked --release
target/release/goygram-bench-dc server 20
```

The final parameter controls the fixed delay added once per server response, including each handshake response. It models neither a live Telegram data center nor Internet jitter. The server accepts `stats` and `stop` over stdin. `stats` reports validated non-ping workload requests. MTProto Intermediate is the only transport. Authorization keys are retained briefly only when a client negotiates on one socket and immediately opens a new socket to use that same newly negotiated key. A lookup consumes the key; there is no prepared key or cross-trial cache.

The fixture verifies identical content for state, message and 32 KiB upload, and validates the length, SHA-256 and uniqueness of all eight 128 KiB chunks in a 1 MiB transfer. It handles standard per-connection service messages and RPC containers, whose member responses use the member's request ID. It is deliberately not a production DC or an Internet-compatible Telegram service.

For the standalone diagnostic command `goygram-bench-dc server DELAY_MS SERVER_DH_POOL_SIZE`, the server prepares a finite pool of single-use DH public values before reporting ready. A trial fails if it exhausts that pool. This mode changes the timing, not the client's key, the protocol exchange, or the fixture response validation. The default without a pool remains live DH.
