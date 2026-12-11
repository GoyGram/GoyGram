import argparse
import gzip
import json
import os
import random
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROFILES = {"ping": 1, "state": 1, "send": 1, "upload": 1, "batch": 5, "file": 8, "dialog": 2}


def one(execution, env):
    result = subprocess.run(execution, timeout=40, env=env, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(f"{execution[0]}: {result.stderr}\n{result.stdout}")
    return json.loads(result.stdout.splitlines()[-1])


def run(a):
    env = dict(os.environ, GOMAXPROCS="1", GTG_SCHEMA_REFRESH_DISABLE="1")
    rng = random.Random(835)
    rows = []
    selected = [(delay, profile) for delay in a.delays for profile in a.profiles]
    comparisons = {}
    for declaration in a.adapter:
        name, operations, cmd = declaration
        comparisons[name] = (set(operations.split(",")), json.loads(cmd))
    for delay, profile in selected:
        clients = {
            "GoyGram 0.8.35": [a.python, str(HERE / "bench.py"), "{endpoint}", "{profile}", str(a.schema.resolve())],
            "GTG": [str(a.server.resolve()), "{endpoint}", "{profile}"],
        }
        clients.update({name: cmd for name, (modes, cmd) in comparisons.items() if profile in modes})
        with subprocess.Popen(
            ["taskset", "-c", a.server_cpu, str(a.server.resolve()), "server", str(delay)],
            stdout=subprocess.PIPE, stdin=subprocess.PIPE, text=True, env=env,
        ) as server:
            assert server.stdout and server.stdin
            try:
                endpoint = server.stdout.readline().strip()
                identity = json.loads(endpoint)
                if not identity["address"].startswith("127.0.0.1:"):
                    raise ValueError("benchmark fixture must listen on loopback only")
                def accepted():
                    server.stdin.write("stats\n")
                    server.stdin.flush()
                    return int(server.stdout.readline())

                for repeat in range(a.repeats):
                    order = list(clients)
                    rng.shuffle(order)
                    for name in order:
                        cmd = [arg.replace("{endpoint}", endpoint).replace("{profile}", profile) for arg in clients[name]]
                        before = accepted()
                        raw = one(["taskset", "-c", a.client_cpu, *cmd], env)
                        if isinstance(raw, list):
                            raw, = raw
                        assert 0 < raw["handshake_ns"] < raw["ready_ns"]
                        assert raw["calls"] == PROFILES[profile], (name, raw, profile)
                        assert accepted() - before == (0 if profile == "ping" else PROFILES[profile]), (name, profile)
                        rows.append(dict(client=name, profile=profile, delay_ms=delay, repeat=repeat,
                                         client_cpu=a.client_cpu, server_cpu=a.server_cpu, **raw))
                print(f"{profile}: {delay} ms, {len(clients)} clients", flush=True)
            finally:
                server.stdin.close()
                if server.wait(timeout=10) != 0:
                    raise RuntimeError("fixture failed")
        temp = a.output.with_suffix(".tmp")
        with gzip.open(temp, "wt") as stream:
            json.dump(rows, stream, separators=(",", ":"))
        temp.replace(a.output)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--server", type=Path, required=True)
    p.add_argument("--schema", type=Path, required=True)
    p.add_argument("--python", required=True)
    p.add_argument("--adapter", nargs=3, action="append", default=[], metavar=("NAME", "PROFILES", "JSON_COMMAND"))
    p.add_argument("--profiles", nargs="+", default=list(PROFILES), choices=PROFILES)
    p.add_argument("--delays", nargs="+", type=int, default=[0, 20, 80])
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--client-cpu", required=True)
    p.add_argument("--server-cpu", required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    if a.repeats < 1 or min(a.delays) < 0 or a.client_cpu == a.server_cpu:
        p.error("select positive repeat count, delays >=0, and two separate CPUs")
    run(a)
