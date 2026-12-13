#!/bin/sh
set -eu
mode=$1
program=$2
shift 2

if [ "$#" = 1 ] && [ "$1" = LIST ]; then
  printf '%s\n' '["tcp-direct-rx-256b-c1","tcp-direct-rx-256b-c32","tcp-direct-rx-download-256k-c8"]'
  exit
fi

[ "$#" = 2 ]
case "$1" in
  tcp-direct-rx-256b-c1) normal=tcp-echo-256b-c1 ;;
  tcp-direct-rx-256b-c32) normal=tcp-echo-256b-c32 ;;
  tcp-direct-rx-download-256k-c8) normal=tcp-download-256k-c8 ;;
  *) exit 64 ;;
esac

case "$mode" in
  goygram-direct) exec "$program" "$@" ;;
  telegram-core|grammers) exec "$program" "$mode" "$normal" "$2" ;;
  *) exit 64 ;;
esac
