import argparse
import json
import math
import os
import platform
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from statistics import median
from time import perf_counter_ns


def args(*, timing=False, latency=False, schema=False):
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--runs", type=int, default=5)
    if timing:
        parser.add_argument("--seconds", type=float, default=0.3)
    if latency:
        parser.add_argument("--latency-samples", type=int, default=8000)
    if schema:
        parser.add_argument("--schema", type=Path, help="offline directory with builtin_api.tl and builtin_mtproto.tl")
    options = parser.parse_args()
    if options.runs < 1:
        parser.error("--runs must be positive")
    if timing and (not math.isfinite(options.seconds) or options.seconds <= 0):
        parser.error("--seconds must be finite and positive")
    if latency and options.latency_samples < 1:
        parser.error("--latency-samples must be positive")
    return options


def package_versions(names):
    out = {}
    for name in names:
        try:
            out[name] = version(name)
        except PackageNotFoundError:
            out[name] = None
    return out


def environment(packages):
    cpu_model = platform.processor() or platform.machine()
    if platform.system() == "Linux":
        with open("/proc/cpuinfo") as cpuinfo:
            for entry in cpuinfo:
                label, _, value = entry.partition(":")
                if label.strip() in ("model name", "Hardware"):
                    cpu_model = value.strip()
                    break
    return {
        "python": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "cpu_model": cpu_model,
        "cpu_affinity": sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None,
        "packages": package_versions(packages),
    }


def throughput(fn, seconds):
    fn()
    budget = seconds * 1_000_000_000
    start = perf_counter_ns()
    elapsed = count = 0
    while elapsed < budget:
        for _ in range(16):
            fn()
        count += 16
        elapsed = perf_counter_ns() - start
    return count * 1_000_000_000 / elapsed


def percentile(samples, quantile):
    ordered = sorted(samples)
    return ordered[math.ceil(len(ordered) * quantile) - 1]


def row(case, implementation, metric, unit, samples, *, backend=None, size_bytes=None, value=None):
    return {
        "case": case,
        "implementation": implementation,
        "backend": backend,
        "size_bytes": size_bytes,
        "metric": metric,
        "unit": unit,
        "value": median(samples) if value is None else value,
        "samples": samples,
    }


def emit(name, options, packages, rows, **extra):
    report = {
        "schema_version": 1,
        "benchmark": name,
        "environment": environment(packages),
        "parameters": {key: str(value) if isinstance(value, Path) else value
                       for key, value in vars(options).items() if key != "json"},
        "rows": rows,
        **extra,
    }
    if options.json:
        print(json.dumps(report, allow_nan=False))
        return
    print(f"{name}: {report['environment']}")
    for item in rows:
        backend = f" [{item['backend']}]" if item["backend"] else ""
        size = f" ({item['size_bytes']} B)" if item["size_bytes"] is not None else ""
        print(f"{item['implementation']}{backend} | {item['case']}{size} | {item['metric']}: "
              f"{item['value']:,.3f} {item['unit']}")
