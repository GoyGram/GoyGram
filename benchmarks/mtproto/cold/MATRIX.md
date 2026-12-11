# Reproduce the full fresh-session matrix

Run from the repository root after building the fixture and installing the pinned npm and Python dependencies from the main benchmark guide. Use absolute paths for the virtual environment and fixture directory. Each adapter process handles exactly one fresh connection.

```bash
D="$PWD/benchmarks/mtproto/cold"
P=/tmp/goy35-bench/bin/python
FIX=/tmp/goy-fixture
G="$D/grammers/target/release/g35-grammers-cold"
(
    cd "$D/grammers"
    sh stage-fixture-dependency.sh
    python3 generate-fixture-payload.py
    cargo build --locked --release
)

every=ping,state,send,upload,batch,dialog,file
"$P" "$D/matrix.py" --server "$FIX/cold" --schema "$FIX" --python "$P" \
    --adapter 'Telethon / cryptg' "$every" "[\"env\",\"BENCH_CRYPTO=cryptg\",\"$P\",\"$D/telethon_cold.py\",\"{endpoint}\",\"{profile}\",\"1\"]" \
    --adapter 'Telethon / OpenSSL' "$every" "[\"env\",\"BENCH_CRYPTO=libssl\",\"$P\",\"$D/telethon_cold.py\",\"{endpoint}\",\"{profile}\",\"1\"]" \
    --adapter Teleproto "$every" "[\"node\",\"$D/teleproto_cold.cjs\",\"{endpoint}\",\"{profile}\",\"1\"]" \
    --adapter Grammers ping,state,send,upload,dialog "[\"$G\",\"{endpoint}\",\"{profile}\"]" \
    --delays 0 20 80 --repeats 3 --client-cpu 0 --server-cpu 1 --output /tmp/fresh-mtproto.json.gz
```

The published trials use logical CPUs 0/1 for the first five profiles and 5/8 for `dialog` and `file`. Compare implementations *within* a workload. Grammers does not enter the concurrent batch or file profiles because its fixture-compatible public sender serializes raw calls. Do not substitute serial calls for a concurrent workload. Shape and timing assertions require the right reply, expected request count, and a genuinely generated key. Prepared local declarations are not a prepared session. This is transport-level client behavior, not a benchmark of login, client initialization, a Telegram account, or Telegram production servers.
