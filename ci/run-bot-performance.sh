#!/usr/bin/env bash
set -euo pipefail
trap 'echo "::error title=Bot API benchmark setup invalid::Could not prepare both wheel environments"; exit 2' ERR
ROOT=$(git rev-parse --show-toplevel)
BASE=$(git rev-parse --verify --end-of-options "${1:?baseline commit required}^{commit}")
HEAD_SHA=$(git rev-parse --verify HEAD^{commit})
OUT=$(realpath -m "${2:?output directory required}")
[[ "$BASE" != "$HEAD_SHA" ]] || { echo 'invalid comparison: baseline equals HEAD' >&2; exit 2; }
mkdir -p "$OUT"
scratch=$(mktemp -d)
trap 'git -C "$ROOT" worktree remove --force "$scratch/base" >/dev/null 2>&1 || true; rm -rf "$scratch"' EXIT
git -C "$ROOT" worktree add --detach "$scratch/base" "$BASE"
PYTHON=$(command -v python3.13)
"$PYTHON" -m venv "$scratch/build"
"$scratch/build/bin/python" -m pip install maturin==1.16.0
cargo build --manifest-path "$ROOT/benchmarks/stand/Cargo.toml" --release --locked --target-dir "$scratch/stat-build" --bins
cargo build --manifest-path "$ROOT/benchmarks/mtproto/bot-stand/Cargo.toml" --release --locked --target-dir "$scratch/fixture-build"
"$scratch/build/bin/python" -m pip download --only-binary=:all: -r "$ROOT/ci/bot-perf-requirements.txt" -d "$scratch/dependencies"
for stage in baseline head; do
    if [[ "$stage" = baseline ]]; then source="$scratch/base"; else source="$ROOT"; fi
    "$PYTHON" -m venv "$scratch/$stage"
    (
        cd "$source"
        CARGO_TARGET_DIR="$scratch/$stage-build" "$scratch/build/bin/maturin" build --release --locked \
            --compatibility linux --interpreter "$scratch/$stage/bin/python" --out "$scratch/$stage-wheel"
    )
    (
        cd "$scratch"
        "$scratch/$stage/bin/python" -m pip install --no-index --find-links "$scratch/dependencies" \
            -r "$ROOT/ci/bot-perf-requirements.txt"
        "$scratch/$stage/bin/python" -m pip install --no-index --no-deps "$scratch/$stage-wheel/"*.whl
        "$scratch/$stage/bin/python" -m pip check
        "$scratch/$stage/bin/python" -I -c 'import pathlib, sys, goygram; assert pathlib.Path(goygram.__file__).is_relative_to(sys.prefix)'
    )
done
{
    printf 'HEAD=%s\nBASE=%s\n' "$HEAD_SHA" "$BASE"
    uname -a
    rustc --version
    "$PYTHON" --version
    grep -m1 '^model name' /proc/cpuinfo || true
    for stage in baseline head; do
        checksum=$(sha256sum "$scratch/$stage-wheel/"*.whl)
        printf '%s wheel SHA-256 %s\n' "$stage" "${checksum%% *}"
    done
} > "$OUT/environment.txt"
trap - ERR
"$scratch/stat-build/release/bot-regression" \
    "$scratch/fixture-build/release/goygram-bench-bot-api" \
    "$scratch/stat-build/release/goy-bench" \
    "$scratch/head/bin/python" "$scratch/baseline/bin/python" \
    "$ROOT/benchmarks/mtproto/bot-stand/worker.py" "$OUT"
