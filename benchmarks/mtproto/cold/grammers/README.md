# Grammers cold loopback adapter

Each sample opens a new TCP Intermediate socket and performs a full fresh RSA/DH key exchange, including normal client validation. No stored or preloaded authorization key is used. The only input is the fixture public identity: address, modulus, exponent, fingerprint. The benchmark-only dependency patch supplies that explicit synthetic trust anchor, since published Grammers 0.12.0 does not expose a configurable trust anchor. It changes key selection for this process only; it does not disable DH, RSA, nonce, or message validation. The driver refuses endpoints outside 127.0.0.1.

The binary uses generated TL types and does not download a schema. Dependency preparation and compilation are outside timed runs. No package or production library is modified or published. The adapter uses stock Sender on one connection through the handshake and first encrypted request. It omits concurrent batch: stock Sender serializes invocations and the pool performs extra initialization.

    sh stage-fixture-dependency.sh
    python3 generate-fixture-payload.py
    cargo build --release --locked
    target/release/g35-grammers-cold "$ENDPOINT_JSON" ping

Other cold-v2 profiles: state, send, upload (32 KiB of SHAKE-256 on byte 0), dialog (state then send sequentially). The fixture must supply an eight-byte PQ as required by stock Grammers. A numeric final argument runs the legacy ping profile that many times and returns a JSON array. Named profiles return one JSON result with handshake_ns, ready_ns, calls. Invocation once per process is recommended.
