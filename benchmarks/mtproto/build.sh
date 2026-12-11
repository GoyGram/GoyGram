#!/usr/bin/env bash
set -euo pipefail
suite=$(cd "$(dirname "$0")" && pwd)
out=$(realpath -m "${1:?usage: build.sh OUTPUT_DIRECTORY}")
mkdir -p "$out"
build=$(mktemp -d)
trap 'rm -rf "$build"' EXIT
git clone --quiet https://github.com/i-execute/GTG "$build/gtg"
git -C "$build/gtg" checkout --quiet a425eaf57f7c84fc58261dc1b41d87fe6b5bc6f9
git -C "$build/gtg" apply "$suite/cold/fixture-container.patch"
cp "$build/gtg/schema/builtin_api.tl" "$build/gtg/schema/builtin_mtproto.tl" "$out/"
cp "$suite/cold/"{main.go,fixture_overlay.py} "$build/"
python3 "$build/fixture_overlay.py" "$build/gtg"
cd "$build/gtg"
go build -trimpath -overlay "$build/overlay.json" -o "$out/cold" ./cmd/g35cold
