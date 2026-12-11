# Automatic AES-GCM assembly

Ordinary builds for GNU Linux x86-64 include AWS-LC. On CPUs with VAES, VPCLMULQDQ, and AVX-512 F/DQ/BW/VL, new AES-GCM contexts select AWS-LC automatically, including contexts used by session storage. One-shot functions select it for plaintext of at least 64 KiB (not counting the 16-byte tag). The size cutoff avoids changing the hot path for small one-shot requests. AWS-LC retains its own runtime dispatch.

Other targets and CPUs use RustCrypto automatically, including its hardware paths where supported. Do not force CPU-specific compiler flags for distributable wheels. For debugging, use `AesGcmContext(key, bulk=False)` to force RustCrypto for that context or build with `--no-default-features` to omit AWS-LC altogether. The private `goygram.ext._aes_gcm_asm_status()` diagnostic returns `(compiled, available_cpu)`; it does not benchmark the machine.

The optional underlying dependency is pinned aws-lc-sys 0.47.0. AWS-LC's public `openssl/aead.h` permits concurrent AES-256-GCM seal/open on the same immutable context. Rust owns the context allocation. It calls EVP cleanup and then explicitly zeroes the entire allocation before freeing it, including after failed initialization. This does not guarantee erasure of caller-owned bytes or transient state outside that allocation.

Nonce and tag sizes, AAD, the ciphertext format, and authentication errors are unchanged. Never reuse a nonce with the same key.
