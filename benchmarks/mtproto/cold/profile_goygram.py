import asyncio
from functools import wraps
import json
from pathlib import Path
import sys
import time

import bench
from goygram.transports import mtproto


def main(endpoint, schema):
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
    asyncio.run(bench.bench(json.loads(endpoint), "ping", Path(schema)))
    print(json.dumps({"diagnostic_only": True, "stages_ns": metrics}))


if __name__ == "__main__":
    main(*sys.argv[1:])
