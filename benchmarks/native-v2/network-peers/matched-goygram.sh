#!/bin/sh
set -eu
program=$1
listing=$2
shift 2
if [ "$#" = 1 ] && [ "$1" = LIST ]; then
  exec "$listing" telegram-core LIST
fi
exec "$program" "$@"
