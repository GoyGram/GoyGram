#!/usr/bin/env bash
set -euo pipefail
mode=$1
source_dir=$(realpath -- "$2")
shift 2
cd "$source_dir"
export npm_config_offline=true GOPROXY=off GOSUMDB=off PYTHONNOUSERSITE=1
case "$mode" in
    telethon)
        python=$1
        shift
        "$python" -B gentl.py >&2
        test -s "$source_dir/telethon/tl/alltlobjects.py"
        export PYTHONPATH="$source_dir"
        exec "$python" -B "$@"
        ;;
    teleproto)
        stage_modules=$1
        shift
        npm run generate:tl >&2
        npm run build >&2
        npm run publish:dist-manifest >&2
        test -s "$source_dir/dist/tl/generated/schema.js"
        export NODE_PATH="$stage_modules:$source_dir/node_modules"
        exec node "$@"
        ;;
    gtg)
        packer=$1
        go=$2
        binary=$3
        shift 3
        (cd schema; "$packer" >&2)
        test -s schema/builtin_bundle.dat
        "$go" build -a -buildvcs=false -o "$binary" ./cmd/bench-local
        exec "$binary" "$@"
        ;;
    grammers)
        cargo=$1
        binary=$2
        shift 2
        "$cargo" clean --release -p grammers-tl-types >&2
        "$cargo" build --release --offline --locked >&2
        exec "$binary" "$@"
        ;;
    *)
        printf 'Unsupported offline preparation: %s\n' "$mode" >&2
        exit 2
        ;;
esac
