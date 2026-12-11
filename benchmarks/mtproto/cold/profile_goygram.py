import asyncio
from functools import wraps
import json
from pathlib import Path
import sys
import time

import bench
from goygram.transports import _mtproto_auth, mtproto


def main(endpoint, schema):
    metrics = {}
    def timed(target, name):
        @wraps(target)
        def call(*args, **kwargs):
            start = time.perf_counter_ns()
            try:
                return target(*args, **kwargs)
            finally:
                metrics[name] = metrics.get(name, 0) + time.perf_counter_ns() - start
        return call

    for target, labels in (
        (_mtproto_auth, ("_check_dh_prime", "rsa_pad_encrypt")),
        (mtproto.rx, ("mtproto_factor_pq", "mtproto_dh_exchange")),
    ):
        for name in labels:
            original = getattr(target, name, None)
            if original is not None:
                setattr(target, name, timed(original, name))

    asyncio.run(bench.bench(json.loads(endpoint), "ping", Path(schema)))
    print(json.dumps({"diagnostic_only": True, "stages_ns": metrics}))


if __name__ == "__main__":
    main(*sys.argv[1:])
