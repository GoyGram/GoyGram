from time import perf_counter_ns

from bench_common import args, emit, row, throughput


def main():
    options = args(timing=True)
    import goygram.ext as rx
    import tgcrypto
    from pyrogram.crypto import aes as pyro_aes
    from telethon.crypto import aes as tele_aes

    key = bytes(range(32))
    iv = bytes(range(32, 64))
    tele_backend = "cryptg" if tele_aes.cryptg else "OpenSSL/ctypes" if tele_aes.libssl.encrypt_ige else "pyaes"
    implementations = {
        "goygram": ("native Rust (default runtime dispatch)", lambda data: rx.aes_ige_enc(data, key, iv)),
        "telethon": (tele_backend, lambda data: tele_aes.AES.encrypt_ige(data, key, iv)),
        "tgcrypto": ("tgcrypto", lambda data: tgcrypto.ige256_encrypt(data, key, iv)),
        "pyrogram": ("tgcrypto (API wrapper)", lambda data: pyro_aes.ige256_encrypt(data, key, iv)),
    }
    rows = []
    for size in (256, 4096, 65536):
        data = bytes(range(256)) * (size // 256)
        outputs = {name: bytes(fn(data)) for name, (_, fn) in implementations.items()}
        if len(set(outputs.values())) != 1 or rx.aes_ige_dec(outputs["goygram"], key, iv) != data:
            raise RuntimeError(f"AES-IGE correctness check failed for {size} B")
        names = list(implementations)
        samples = {name: [] for name in names}
        latency = {name: [] for name in names}
        for repeat in range(options.runs):
            offset = repeat % len(names)
            for name in names[offset:] + names[:offset]:
                fn = implementations[name][1]
                samples[name].append(throughput(lambda: fn(data), options.seconds) * size / 1e6)
                if size == 256:
                    start = perf_counter_ns()
                    for _ in range(200):
                        fn(data)
                    latency[name].append((perf_counter_ns() - start) / 200 / 1000)
        for name, (backend, _) in implementations.items():
            rows.append(row("ige_encrypt", name, "throughput", "MB/s", samples[name], backend=backend, size_bytes=size))
            if size == 256:
                rows.append(row("ige_encrypt", name, "batch_mean_latency", "us", latency[name], backend=backend, size_bytes=size))
    emit("crypto", options, ("goygram", "tgcrypto", "pyrogram", "telethon", "cryptg", "pyaes"), rows)


if __name__ == "__main__":
    main()
