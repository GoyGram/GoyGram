#!/usr/bin/env bash
set -euo pipefail
suite=$(cd "$(dirname "$0")" && pwd)
out=$(realpath -m "${1:?usage: build.sh OUTPUT_DIRECTORY}")
mkdir -p "$out"
build=$(mktemp -d)
trap 'rm -rf "$build"' EXIT
git clone --quiet https://github.com/i-execute/GTG "$build/gtg"
git -C "$build/gtg" checkout --quiet a425eaf57f7c84fc58261dc1b41d87fe6b5bc6f9
cp "$build/gtg/schema/builtin_api.tl" "$build/gtg/schema/builtin_mtproto.tl" "$out/"
mkdir -p "$build/gtg/cmd/g35client" "$build/gtg/cmd/g35ige"
cp "$suite/cold/gtg/main.go" "$build/gtg/cmd/g35client/"
cp "$suite/../native/ige-gtg/main.go" "$build/gtg/cmd/g35ige/"
(
  cd "$build/gtg"
  go build -trimpath -o "$out/gtg-client" ./cmd/g35client
  go build -trimpath -o "$out/gtg-ige" ./cmd/g35ige
)
cargo build --manifest-path "$suite/cold/dc/Cargo.toml" --target-dir "$build/target" --release --locked
cp "$build/target/release/goygram-bench-dc" "$out/cold"
