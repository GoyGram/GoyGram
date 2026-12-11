## Changes since 0.8.35

- New MTProto sessions recognize Telegram's exact, verified DH prime instead of testing it for primality on every connection. Unknown primes, generators, and public keys still go through the normal checks.
- Added `bot_trust_env=False` for direct Bot API requests. The default still honors environment proxies and `.netrc` credentials.
- Reduced HTML formatting overhead for Unicode links and single formatted spans, without changing the resulting text, links, or UTF-16 offsets.
- AES-GCM now writes into the final Python bytes buffer. Existing vaults and ciphertext remain compatible.
- Moved the benchmark runner, local fixtures, and chart renderer to Rust. The updated report keeps all results, including failed cold-session attempts, next to the corresponding charts.
