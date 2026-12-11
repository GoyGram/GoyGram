#!/bin/sh
set -eu
cd "$(dirname "$0")"
mkdir -p vendor/grammers-mtproto
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
curl -fsSL -o "$tmp" https://static.crates.io/crates/grammers-mtproto/grammers-mtproto-0.12.0.crate
echo "fc95dd02ac37101d8121e5098706a9c9b342e855ca7d7b8b5daa91ec7b119649  $tmp" | sha256sum --check
tar xzf "$tmp" --strip-components=1 -C vendor/grammers-mtproto
(cd vendor/grammers-mtproto; patch -p1 < ../../fixture-trust.patch)
