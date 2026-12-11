# Cold MTProto adapters
Pinned clients: Telethon 1.46.0 with cryptg 0.6.1, system OpenSSL or pure Python; Teleproto 1.236.0 with the native Node crypto backend. These modes drive the libraries' own MTProto engines and generated requests. They do not use a stored key or an existing user/bot login. Only the mock server RSA public key is registered, after verifying its fingerprint. Fresh TCP Intermediate and RSA/DH exchange plus a validated encrypted operation are timed. Imports, configuring the mock identity, and teardown are outside timing. No live addresses accepted. Go mock side requires a positive production-width PQ sample, legacy RSA verification for Telethon and modern RSA verification for Teleproto. Use one client process and a genuinely fresh connection per sample.

```
BENCH_CRYPTO=cryptg python telethon_cold.py "$endpoint_json" state 1
node teleproto_cold.cjs "$endpoint_json" state 1
```

Methods: ping, state, send, dialog (state then send), upload (32 KiB part), file (8 × 128 KiB, 2 waves of 4), batch (parallel state and four independent sends). Upload and file use incompressible SHAKE-256 with part index as the single-byte input. `handshake_ns` starts before opening the TCP connection and ends after the auth-key exchange and transport scheduler startup. `ready_ns` starts at that same point and ends after validated operation(s). Both runners return a JSON array of sample records.
