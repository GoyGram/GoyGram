import json
import os
import time

from cryptography import __version__
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.backends.openssl.backend import backend
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY = bytes(32)
EXPECTED = bytes.fromhex("cea7403d4d606b6e074ec5d3baf39d18d0d1c8a799996bf0265b98b5d48ab919")


def count(name, default):
    value = int(os.getenv(name, default))
    if value < 1:
        raise ValueError(f"{name} must be positive")
    return value


def main():
    cipher = AESGCM(KEY)
    zero = bytes(12)
    known = cipher.encrypt(zero, bytes(16), b"")
    assert known == EXPECTED and cipher.decrypt(zero, known, b"") == bytes(16)
    try:
        cipher.decrypt(zero, known[:-1] + bytes([known[-1] ^ 1]), b"")
    except InvalidTag:
        pass
    else:
        raise RuntimeError("accepted corrupt AES-GCM tag")
    results = []
    samples = count("BENCH_SAMPLES", 5)
    for size in map(int, os.getenv("BENCH_BYTES", "256,4096,65536").split(",")):
        if size < 1:
            raise ValueError("BENCH_BYTES sizes must be positive")
        plain = b"\x42" * size
        decrypt_nonce = (1).to_bytes(12, "big")
        sealed = cipher.encrypt(decrypt_nonce, plain, b"")
        assert cipher.decrypt(decrypt_nonce, sealed, b"") == plain
        iterations = count("BENCH_ITERS", max(32, 1_048_576 // size))
        for mode in ("fresh", "reused"):
            fresh = mode == "fresh"
            for operation in ("encrypt", "decrypt"):
                encrypt = operation == "encrypt"
                sequence = 2

                def run(n):
                    nonlocal sequence
                    for _ in range(n):
                        current = AESGCM(KEY) if fresh else cipher
                        if encrypt:
                            nonce = sequence.to_bytes(12, "big")
                            sequence += 1
                            current.encrypt(nonce, plain, b"")
                        else:
                            current.decrypt(decrypt_nonce, sealed, b"")

                run(min(iterations, 100))
                rates = []
                for _ in range(samples):
                    start = time.perf_counter_ns()
                    run(iterations)
                    rates.append((time.perf_counter_ns() - start) / iterations)
                results.append(dict(implementation="python_cryptography", mode=mode, operation=operation,
                                    bytes=size, iterations=iterations, ns_per_op=rates))
    print(json.dumps({"results": results, "versions": {"python_cryptography": __version__,
          "openssl": backend.openssl_version_text()}}, separators=(",", ":")))


if __name__ == "__main__":
    main()
