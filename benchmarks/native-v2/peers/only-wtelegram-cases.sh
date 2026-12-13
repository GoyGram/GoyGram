set -eu
if [ "$1" = LIST ]; then
  printf '%s\n' '["secret-file-memory-65549b","secret-ttl-read-delete"]'
  exit 0
fi
exec .venv/bin/python -I benchmarks/native-v2/secret_chat.py "$@"
