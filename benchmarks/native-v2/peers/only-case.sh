set -eu
expected=$1
shift
requested=
for requested do
  :
done
if [ "$requested" = LIST ]; then
  printf '["%s"]\n' "$expected"
  exit 0
fi
exec "$@"
