# Rust Bot API SDK adapter

Build the pinned tgbot v0.49.0 adapter with `cargo build --locked --release`. The executable is `target/release/rustbot-benchmark`. It uses the SDK's public typed API and standard HTTP transport; the synthetic token and base URL are restricted to a numeric loopback endpoint.

The worker accepts JSON lines containing `method`, `params`, `requests`, and `concurrency`. No authentication or warmup calls are sent. SDK construction and decoding the harness command are outside the timer; normal request clone, SDK wire serialization, HTTP connection/operation, and typed SDK reply decode are inside timing. The first response alone is serialized back after timing and is verified by the orchestrator. Run one fresh process per sample for a cold connection pool. A multi-request workload can establish and reuse connections within that one measured sample.

A `GetBot` result uses SDK type `Bot` and exposes no `is_bot` field, so the adapter normalizes that property to true based on the returned type, outside timing. Other reported fields are from the actual deserialized SDK results.
