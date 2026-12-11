from importlib import import_module
from json import dumps
from pathlib import Path
from sys import argv
from time import perf_counter_ns


def resident():
    return int(Path("/proc/self/statm").read_text().split()[1])


before = resident()
start = perf_counter_ns()
import_module(argv[1])
elapsed = perf_counter_ns() - start
print(dumps([elapsed, before, resident()]))
