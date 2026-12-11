import argparse
import hashlib
import importlib.metadata
import json
from pathlib import Path
import statistics
import time

KEY, IV = bytes(range(32)), bytes(range(32, 64))


def backends(kurigram):
    if kurigram:
        from pyrogram.crypto import aes

        package = "kurigram"
        slot = getattr(aes, "_crypto_backend")
        return {f"Kurigram / {slot.__name__ if slot else 'pyaes'}": (package, aes.ige256_encrypt, aes.ige256_decrypt)}
    import cryptg
    import tgcrypto
    from goygram import ext
    from pyrogram.crypto import aes as pyro
    from telethon.crypto import aes as tele

    funcs = {
        "GoyGram / built-in": ("goygram", ext.aes_ige_enc, ext.aes_ige_dec),
        "Telethon / cryptg": ("telethon", tele.AES.encrypt_ige, tele.AES.decrypt_ige),
        "cryptg / direct": ("cryptg", cryptg.encrypt_ige, cryptg.decrypt_ige),
        "Pyrogram / TgCrypto": ("pyrogram", pyro.ige256_encrypt, pyro.ige256_decrypt),
        "TgCrypto / direct": ("tgcrypto", tgcrypto.ige256_encrypt, tgcrypto.ige256_decrypt),
    }
    if tele.libssl.encrypt_ige and tele.libssl.decrypt_ige:
        def without_cryptg(fn):
            def fallback(data, key, iv):
                active = tele.cryptg
                tele.cryptg = None
                try:
                    return fn(data, key, iv)
                finally:
                    tele.cryptg = active
            return fallback

        funcs["Telethon / OpenSSL"] = ("telethon", without_cryptg(tele.AES.encrypt_ige), without_cryptg(tele.AES.decrypt_ige))
    return funcs


def run(args):
    rows = []
    implementations = list(backends(args.kurigram).items())
    for size in (256, 4096, 65536):
        plain = bytes(range(256)) * (size // 256)
        samples = {}
        outputs = set()
        for name, (_, enc, dec) in implementations:
            cipher = bytes(enc(plain, KEY, IV))
            assert bytes(dec(cipher, KEY, IV)) == plain
            outputs.add(cipher)
            for operation, fn, data in (("encrypt", enc, plain), ("decrypt", dec, cipher)):
                ns = []
                before = time.perf_counter_ns()
                fn(data, KEY, IV)
                count = max(1, min(50000, int(args.budget * 1e9 / max(1, time.perf_counter_ns() - before))))
                samples[name, operation] = (fn, data, ns, count)
        assert len(outputs) == 1
        output_sha = hashlib.sha256(next(iter(outputs))).hexdigest()
        keys = list(samples)
        for repeat in range(args.repeats):
            offset = repeat % len(keys)
            for name, operation in keys[offset:] + keys[:offset]:
                fn, data, ns, count = samples[name, operation]
                start = time.perf_counter_ns()
                for _ in range(count):
                    fn(data, KEY, IV)
                ns.append((time.perf_counter_ns() - start) / count)
        for name, (package, _, _) in implementations:
            for operation in ("encrypt", "decrypt"):
                _, _, ns, count = samples[name, operation]
                rows.append(dict(implementation=name, version=importlib.metadata.version(package), operation=operation,
                                 bytes=size, ciphertext_sha256=output_sha, iterations=count, ns_per_op=ns, median_ns=statistics.median(ns)))
    args.output.write_text(json.dumps(rows, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--kurigram", action="store_true")
    p.add_argument("--repeats", type=int, default=7)
    p.add_argument("--budget", type=float, default=.035)
    p.add_argument("--output", type=Path, required=True)
    o = p.parse_args()
    if o.repeats < 1 or o.budget <= 0:
        p.error("repeats and budget must be positive")
    run(o)
