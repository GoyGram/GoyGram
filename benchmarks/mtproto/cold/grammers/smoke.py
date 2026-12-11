import json
import subprocess
import sys
from pathlib import Path

binary = Path(__file__).parent / "target" / "release" / "g35-grammers-cold"
for delay in (0, 20):
    with subprocess.Popen([sys.argv[1], "server", str(delay)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as server:
        try:
            addr = server.stdout.readline().strip()
            assert json.loads(addr)["address"].startswith("127.0.0.1:")
            for mode in ("ping", "state", "send", "upload", "dialog"):
                value = json.loads(subprocess.check_output([binary, addr, mode], text=True, timeout=22))
                assert 0 < value["handshake_ns"] < value["ready_ns"] and value["calls"] == (2 if mode == "dialog" else 1)
                print(delay, mode, value, flush=True)
        finally:
            server.stdin.close()
            server.wait(timeout=5)
