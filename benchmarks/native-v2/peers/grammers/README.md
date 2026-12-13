# Grammers peer for the GoyGram 2.0.0 native-v2 MTProto suite

Compares the installed GoyGram 2.0.0 wheel and pinned Grammers 0.12.0. The Python adapter calls public benchmark worker code at GoyGram repository revision e9344f5403e18f5e68cb445f5e89d9f43b1a509e; the same built Rust file-server fixture serves both workers. The Grammers implementation uses its actual TCP Intermediate sender and generated TL results. The only upstream patches supply the synthetic loopback fixture's RSA public key and let the adapter enqueue requests through the published sender's existing native queue. No cryptographic validation is disabled. Neither implementation accesses Telegram or reuses a saved authorization key. The SDK's generated layer 233 and the GoyGram fixture's offline layer 236 declare both updates.getState and updates.state identically, including their constructor IDs and result fields.

Fresh ping includes a new TCP connection, DH, and a decoded encrypted pong for every iteration. The process, fixture startup and local TL load are outside this operation clock. Established state bursts create one freshly authenticated connection per worker outside their timing, then verify 96 encrypted updates.getState replies per iteration in barriered windows of 1, 8, 20, or 48. Delay is the requested per-reply delay, not internet RTT. Both workers independently check the fixture's exact wire-operation count. The Rust stand uses the same iteration counts (3 fresh pings or 2×96 state RPCs) and affinity for both implementations. Each paired round launches fresh workers and shuffles case and implementation order. Worker p95 is calculated from RPCs within that worker; report medians across repetitions are not a cross-run p95. Full worker wall time is retained in raw data but does not determine the protocol comparison.

No upload/download rows are included. Grammers 0.12.0's built-in upload stream uses fixed 512 KiB chunks and runs the 1 MiB small-file path serially; the fixture requires eight 128 KiB parts and widths 1/4/8. download_media takes its concurrent path only above 10 MiB. Its configurable sequential download iterator was not exercised; this is not a claim that it cannot download. Reporting custom adapter chunk scheduling, storage writes, or a differently negotiated transfer as a matching built-in SDK file API would be misleading.

## Reproduce

Use the GoyGram 2.0.0 PyPI wheel and build the Rust stand and the file-server fixture from GoyGram's e9344f5 tree, as in its native-v2 README. Supply the published offline TL fixture directory. In this directory:

    sh stage-dependencies.sh
    cargo build --release --locked
    python3 configure.py /path/to/GoyGram /path/to/schema --cpu 0,1
    /path/to/GoyGram/benchmarks/native-v2/stand/target/release/goygram-native-bench config.json results

The runner writes raw.json, failures.json, and provenance.json without discarding attempts. The published paired medians are retained with the raw records in the peer report. Use a fresh results directory when rerunning. The official SDK environment defaults to the repository's .venv; give configure.py --python if needed. Resolve dependencies before timing. If CPUs 0 and 1 are unavailable, select the same available CPU mask for both SDKs; absolute results are host-dependent.
