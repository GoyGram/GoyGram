import argparse
import hashlib
import json
from pathlib import Path
import platform

p = argparse.ArgumentParser()
p.add_argument("repo", type=Path)
p.add_argument("schema", type=Path)
p.add_argument("--cpu", default="0,1")
p.add_argument("--repeats", type=int, default=7)
p.add_argument("--python", type=Path)
p.add_argument("--output", type=Path, default=Path("config.json"))
args = p.parse_args()
repo, schema = args.repo.resolve(), args.schema.resolve()
home=Path(__file__).resolve().parent
python=(args.python or repo/".venv/bin/python").absolute()
fixture=repo/"benchmarks/mtproto/cold/dc/target/release/goygram-bench-dc"
grammers=home/"target/release/g35-grammers-cold"
sha=lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
identity={
    "goygram": "2.0.0 (official PyPI cp313-abi3 manylinux_2_34 x86_64 wheel)",
    "goygram_release_commit": "428a75d112d6f470948716c215c0d37850e458e9",
    "goygram_wheel_sha256": "6c0ad6b2e9832e1969b73dbe5d542589a4f98b4a1a9235989213d50a768e6051",
    "stand_fixture_source_commit": "e9344f5403e18f5e68cb445f5e89d9f43b1a509e",
    "grammers": "0.12.0 (generated TL; fixture key trust and queue visibility patches)",
    "grammers_lock_sha256": sha(home/"Cargo.lock"),
    "fixture_executable_sha256": sha(fixture),
    "api_tl_sha256": sha(schema/"builtin_api.tl"),
    "mtp_tl_sha256": sha(schema/"builtin_mtproto.tl"),
    "host": platform.platform(),
    "conditions": "same authenticated workload and file-server binary; worker and fixture share affinity; no Telegram or cached auth",
}
overrides={f"fresh-ping/c1/{delay}ms":3 for delay in (0,5,20)}
specs={
    "GoyGram-2.0.0": [python,"-I",home/"goy-worker.py",repo,fixture,schema],
    "Grammers-0.12.0": [grammers,fixture],
}
content={
    "repeats":args.repeats,
    "timeout_seconds":45,
    "output_identity":identity,
    "suites":[{"group":name,"command":list(map(str,command)),"cpu":args.cpu,
               "default_iterations":2,"iterations":overrides}
              for name,command in specs.items()],
}
args.output.write_text(json.dumps(content,indent=2)+"\n")
