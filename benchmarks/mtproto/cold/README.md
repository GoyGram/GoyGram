# Fresh MTProto tests

The [Rust DC](dc/README.md) and Rust coordinator use a new TCP socket and real encrypted MTProto for every sample. The timed scope includes fresh RSA/Diffie–Hellman and the verified workload. No prepared auth key, unmeasured work requests, production Telegram or online schema load. Processes and synthetic fixture identities are prepared before timing. The initial RTT estimate is not measured: a configured delay is a fixed pause on each server reply.

- `ping`: one encrypted ping, verify the matching pong.
- `state`: one `updates.getState` and decoded state fields.
- `send`: one message with a returned matching message ID.
- `upload`: one separately verified 32 KiB file part.
- `batch`: one state request and four independent sends.
- `dialog`: wait for state, then send on the same connection.
- `file`: verify eight incompressible 128 KiB parts, in two waves of four.

The Rust fixture accepts old API constructor aliases only for equivalent request fields. Legacy client behavior is not equivalent to stronger security validation; compare throughput and latency as measurements, not security rankings. When an SDK rejects a legitimate fresh-key trial, report the failure and count; don't silently retry or disable the validation. Some SDKs have no suitable public method with matching semantics, so their cells stay empty.

Build and run from the [main instructions](../../README.md#reproduce) and [full matrix config](../../config/cold.json). The [thin adapters](ADAPTERS.md) do not host a fixture.
