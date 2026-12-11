# Local TL schema startup and source generation

The archived timings below precede v0.8.37. The [current benchmark report](../../README.md) contains the release measurements.

## First process from installed artifacts

Two clocks are measured on the same fresh child process, with no preload call or saved auth key. `ready_ns` starts before authentication and ends at the verified workload. `process_wall_ns` begins before launching the timed child and ends at process exit, after the same verified workload. It includes runtime startup, imports, all normal local schema preparation, adapter setup and teardown. It does **not** include downloads, server fixture startup, or a compiler run. The two clocks' gap is not a schema-only measurement. Each configured fixed reply delay is independent of this distinction.

GoyGram additionally records `local_schema_ns` from before reading its two pinned cached TL inputs through installing the schema in its Rust codec. The API input's declared layer is verified and used rather than overwritten. The layer-237 API TL SHA-256 is `8d4e3e6ff6ab3c1ff76673d61b8c8d7070d99b62400c0d72a3954a742cdcdf63`; the matching input bundle's MTProto TL SHA-256 is `40c10255afb6cfcbcfc190a457a53b66ec9e410f6418cd97cc4c276709a739a9`. These bytes came from GTG's shipped layer-237 bundle, verified by byte-for-byte regeneration. Earlier measurements using the previous adapter loaded layer-236 declarations and were not presented as the corrected layer-237 run.

GTG unpacks and indexes its embedded TL on first use. Gogram's Go package initializes its compiled-in serializers. Grammers has compiled-in generated Rust TL. Telethon imports generated Python classes and its constructor map. Teleproto loads the generated compact descriptor and constructs runtime serializers as needed. No package was forced to rerun an offline generator at a normal deployed startup. Native module initialization and the different runtimes' imports are real work, not the same operation as TL parsing.

## Separate source-preparation step: no downloads in timing

15 randomized fresh invocations per available generator, with outputs verified, on CPU 2. Dependencies and tools were built or fetched before timing. The timed wall interval consists of invoking the existing generator and writing its output; SDK compilation, package installation, and tests are outside. It is not an SDK performance leaderboard: these tools generate different outputs.

| SDK | Offline action | Median wall (ms) |
|---|---|---:|
| GTG `a425eaf` | Run the prebuilt upstream `schema/pack_gen.go` on embedded layer-237 inputs. Reproduces the runtime bundle byte for byte. | 50.02 |
| Grammers 0.12.0 | Run the compiled `grammers-tl-types` Cargo build script with the same features as the cold adapter; output has all four Rust files. | 295.73 |
| Telethon 1.46.0 | Run the tagged upstream `python -B gentl.py`; writes generated TL classes and RPC errors. Selected generated files match the wheel byte for byte. | 760.01 |
| Teleproto 1.236.0 | Run the tagged upstream generator with Node and pinned `ts-node`/`typescript`; writes compact JavaScript schema and TypeScript declarations. Generated definitions and strings match the npm package. | 1,888.39 |
| GoyGram (archive) | N/A for deployed runtime TL; its local parse/install is timed in the first-process run. Optional editor stub output is not the serializer. | N/A |
| Gogram 1.7.71 | Generated Go ships in the module. The same-version nested upstream tool was missing from the Go package and its standalone source could not be retrieved. | N/A |

All SDKs still participate on the first-process side where their adapters expose the matching operation. No missing source-preparation result was treated as zero or estimated from another version.

## Combined offline source preparation and first verified send

This is a separate scenario with a **single outer wall timer**, not the sum of a codegen median and a runtime median. The server is already listening; package/tool/source downloads are finished. At 0 ms fixed fixture reply delay, each process performs its own local preparation, freshly authenticates, sends the same message, verifies the returned ID, and exits. Each sample starts without an auth key. The driver verifies the server saw exactly one message.

| SDK and local preparation | Verified trials | Auth through verified send, median (ms) | Local preparation through process exit, median (ms) |
|---|---:|---:|---:|
| GoyGram (archive), read and install cached raw TL in Rust; no separate generation | 10/10 | 24.29 | 317.38 |
| Telethon 1.46.0 with cryptg, generate TL classes and RPC errors, then import the resulting source | 10/10 | 94.03 | 2,212.50 |
| Telethon 1.46.0 with OpenSSL, same generation and import | 10/10 | 91.02 | 2,134.40 |

The combined fixture uses CPU 0 for its client and CPU 1 for its server. These are real offline source-preparation paths, not a deployed client speed ranking: the installed Telethon wheel already ships generated artifacts and does not run that generation before sending. The same applies to the compiled/packaged SDKs in the installed-process comparison.

A separate, matched 5-trial cohort was run for Teleproto 1.236.0: official TL generation, full distribution build from that output, and then the same first verified send. The worker is run from an isolated directory and loads the freshly built package, not the installed npm release. Median whole-process latency was 24,644.17 ms (20,724.46–37,819.32 ms range), of which the independently timed auth-through-send span had a 208.36 ms median. Its GoyGram reference in **that cohort** was 452.64 ms whole-process and 32.00 ms auth-through-send. All 10 trials passed. Build tools were TypeScript 5.9.3, ts-node 9.1.1 and tsdown 0.23.10, with dependency downloads completed before timing and npm offline throughout. The size of this gap is mostly a build-pipeline cost, not Telegram client runtime speed.

The GTG source path also passed a **single clean-build pilot**: regenerate the exact layer-237 bundle, force a complete Go rebuild with `go build -a`, then freshly authenticate and verify the same send. Its outer clock was 87,272.30 ms and its auth-through-send clock was 754.99 ms. This is one build feasibility datapoint, not a median and not a normal deployed startup cost.

A single-job Grammers 0.12.0 pilot succeeded after the original concurrent source build was killed by the host during Rust compilation. Cargo cleaned the generated TL crate, regenerated the Rust source, rebuilt the linked adapter and verified the same first send: 111,845.10 ms outer wall, 25.40 ms auth-through-send. The failed smoke is documented; the successful pilot is one observation, not a median. The separate codegen-only run succeeded in all 15 trials.

[GTG build pilot](../../results/schema-source-build-gtg-pilot.json.gz) · [Grammers build pilot](../../results/schema-source-build-grammers-pilot.json.gz).

## Follow-up: lazy imports in the Python startup path

Separate same-host 0 ms cohort, using the later native-schema candidate with lazy package imports. Each cell runs a new process; 15 trials per SDK/workload. Keep this cohort separate from the earlier whole matrix.

| Workload | SDK | Verified trials | Auth through verified result, median (ms) | Launch through exit, median (ms) |
|---|---|---:|---:|---:|
| State | Grammers 0.12.0 | 15/15 | 24.59 | 28.96 |
| State | Gogram 1.7.71 | 14/15 | 114.73 | 133.38 |
| State | GoyGram (archive) | 15/15 | 27.74 | 164.79 |
| Send | Grammers 0.12.0 | 15/15 | 23.52 | 27.93 |
| Send | Gogram 1.7.71 | 15/15 | 110.12 | 125.83 |
| Send | GoyGram (archive) | 15/15 | 24.21 | 144.01 |

The one Gogram state process timed out before a verified request. GoyGram remains slower than Grammers on the complete process clock. As an independent startup diagnostic, 30 isolated empty Python launches had a 15.70 ms median and 30 launches doing only the MT worker's imports had a 100.78 ms median. These are not part of the SDK comparison or values to add to a separately measured protocol median.

## Reproduction

Build `benchmarks/stand/Cargo.toml` with `cargo build --release --locked`. Use the standard `cold` command for paired installed launch and auth/RPC spans; point the GoyGram worker at pinned local `builtin_api.tl` and `builtin_mtproto.tl`. The worker reads the declared API layer and reports it. Prepare pinned generator tools and replace the paths in `benchmarks/config/schema-codegen.json`, then run `goy-bench schema benchmarks/config/schema-codegen.json schema-codegen.json` (inputs and generated artifacts must be in isolated directories).
