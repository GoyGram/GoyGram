import json
import platform
import subprocess
import sys

from bench_common import args, emit, row

PACKAGES = {
    "goygram": "goygram",
    "telethon": "telethon",
    "pyrogram": "pyrogram",
    "aiogram": "aiogram",
    "telegram": "python-telegram-bot",
}
PROBE = """
import importlib
import json
import os
import sys
import time

def rss():
    with open("/proc/self/statm") as statm:
        return int(statm.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")

before = rss()
start = time.perf_counter_ns()
importlib.import_module(sys.argv[1])
duration = time.perf_counter_ns() - start
after = rss()
print(json.dumps((duration, before, after)))
"""


def main():
    options = args()
    if platform.system() != "Linux":
        raise SystemExit("bench_import.py requires Linux for current RSS via /proc/self/statm")
    measured = {module: [] for module in PACKAGES}
    modules = list(PACKAGES)
    for repeat in range(options.runs):
        offset = repeat % len(modules)
        for module in modules[offset:] + modules[:offset]:
            result = subprocess.run([sys.executable, "-P", "-c", PROBE, module], check=True, stdout=subprocess.PIPE, text=True)
            measured[module].append(json.loads(result.stdout.splitlines()[-1]))
    rows = []
    for module, package in PACKAGES.items():
        samples = measured[module]
        rows.append(row("cold_import", package, "latency", "ms", [ns / 1e6 for ns, _, _ in samples]))
        rows.append(row("post_import_rss", package, "rss_delta", "MiB", [(after - before) / 2**20 for _, before, after in samples]))
        rows.append(row("post_import_rss", package, "rss_total", "MiB", [after / 2**20 for _, _, after in samples]))
    emit("import", options, PACKAGES.values(), rows)


if __name__ == "__main__":
    main()
