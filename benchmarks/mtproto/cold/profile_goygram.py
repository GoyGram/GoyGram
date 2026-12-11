import asyncio
from functools import wraps
import json
from pathlib import Path
import subprocess
import sys
import time

import bench
from goygram.transports import mtproto


def main(binary, schema):
    metrics = {}
    for name in ("factorize", "_check_dh_prime", "_check_dh_g_a", "rsa_pad_encrypt"):
        def wrapper(target, label):
            @wraps(target)
            def call(*args, **kwargs):
                start = time.perf_counter_ns()
                try:
                    return target(*args, **kwargs)
                finally:
                    metrics[label] = metrics.get(label, 0) + time.perf_counter_ns() - start
            return call
        setattr(mtproto, name, wrapper(getattr(mtproto, name), name))
    with subprocess.Popen([binary, "server", "0"], stdout=subprocess.PIPE, stdin=subprocess.PIPE, text=True) as fixture:
        assert fixture.stdout and fixture.stdin
        try:
            endpoint = json.loads(fixture.stdout.readline())
            asyncio.run(bench.bench(endpoint, "ping", Path(schema)))
        finally:
            fixture.stdin.close()
        if fixture.wait(timeout=10):
            raise RuntimeError("fixture failed")
    print(json.dumps({"diagnostic_only": True, "stages_ns": metrics}))


if __name__ == "__main__":
    main(*sys.argv[1:])
