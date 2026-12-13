import importlib.util
import json
import logging
from pathlib import Path
import sys

repo, fixture, schema, action, *rest = sys.argv[1:]
script = Path(repo) / "benchmarks/native-v2/mtproto.py"
spec = importlib.util.spec_from_file_location("native_v2_mtproto", script)
assert spec is not None and spec.loader is not None
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)

scenarios = [key for key in worker.cases() if key.startswith(("fresh-ping/", "state-burst/"))]
if action == "LIST":
    print(json.dumps(scenarios))
elif action in scenarios:
    logging.basicConfig(level=logging.CRITICAL)
    worker.main(fixture, schema, action, *rest)
else:
    raise ValueError(f"unmatched scenario: {action}")
