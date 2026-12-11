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

## Reproducing the assembly DH comparison

Build the Rust runner, fixture, and pinned Grammers adapter as above. Install a default GoyGram wheel from the source under test in `.venv`; run on a supported x86-64 Linux GNU target with AVX-512 IFMA and VL for the accelerated path. Store the pinned local inputs from [schema reproduction](SCHEMA.md#reproduction) as `benchmarks/local-tl/builtin_api.tl` and `benchmarks/local-tl/builtin_mtproto.tl`. Check their hashes against the table there before running.

From the repository root, run the stand's `cold` command with `benchmarks/config/cold-assembly.json`. Select permitted dedicated client and fixture CPUs and keep them the same across participants. The default run performs both the server public-value and shared-secret computations inside timing. For the separate diagnostic, copy the config, set `delays_ms` to `[0]`, and set `server_dh_pool` to `48` so every sample consumes a distinct server DH pair generated before timing. The client never reuses a key or DH exponent. This only removes one server computation; the fixture still performs RSA validation, derives the per-client shared secret and verifies the encrypted RPC. Keep the diagnostic raw output and report separate from the live fixture.
