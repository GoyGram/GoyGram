#!/bin/sh
set -eu
cd "$(dirname "$0")"
stage=$(mktemp -d "$PWD/.stage.XXXXXX")
trap 'rm -rf "$stage"' EXIT
stage_crate() {
    name=$1
    checksum=$2
    patch=$3
    cached=${CARGO_HOME:-$HOME/.cargo}/registry/cache
    for crate in "$cached"/*/"$name-0.12.0.crate"; do
        if [ -f "$crate" ]; then cp "$crate" "$stage/$name.crate"; break; fi
    done
    if [ ! -f "$stage/$name.crate" ]; then
        curl -fsSL "https://static.crates.io/crates/$name/$name-0.12.0.crate" -o "$stage/$name.crate"
    fi
    printf '%s  %s\n' "$checksum" "$stage/$name.crate" | sha256sum --check
    mkdir "$stage/$name"
    tar -xzf "$stage/$name.crate" --strip-components=1 -C "$stage/$name"
    (cd "$stage/$name"; patch -p1 < "$OLDPWD/$patch")
    mkdir -p vendor
    if [ -e "vendor/$name" ]; then
        printf '%s\n' "vendor/$name already exists; remove it explicitly before restaging" >&2
        exit 1
    fi
    mv "$stage/$name" "vendor/$name"
}
stage_crate grammers-mtproto fc95dd02ac37101d8121e5098706a9c9b342e855ca7d7b8b5daa91ec7b119649 fixture-trust.patch
stage_crate grammers-mtsender 9a6339a64b7b70ae4447ae4ae7b1b5a1e2e15649882bf26550df356e7a8bb1a4 benchmark-visibility.patch
