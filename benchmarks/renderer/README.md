# Rust PNG renderer

Use the checked raw results directly; no benchmark is timed during rendering. The program emits grayscale PNGs and rebuilt summary CSVs. Titles and subtitles use fixed pixel bands with a tested gap; no image depends on chart height for its header spacing.

Requires Rust stable and DejaVu Sans regular/bold fonts. If they are not in the default Linux DejaVu directory, set `BENCH_FONT_DIR` to a directory containing `DejaVuSans.ttf` and `DejaVuSans-Bold.ttf`.

```sh
cargo run --release --locked --manifest-path renderer/Cargo.toml -- results . results
```

For isolated verification, pass a different PNG directory and omit the final argument (CSV goes under that output directory's `results/`). Existing obsolete charts will not be deleted by this command. Use an empty output directory to identify current public figures. Only cross-library charts are emitted. The MTProto release cohort is read from mtproto-release.json.gz when present, otherwise the archived MTProto matrix is used.

If present, `tl-comparison.json` and `html-comparison.json` produce summary CSVs and the cross-language charts 19 and 21. Each row needs `case`, `library`, `language` and `median_ns`. The optional `ige-matrix.json` produces separate full encryption and decryption backend charts (20 and 22); their inputs must agree on the ciphertext checksum.

The verified `gcm-release.json` cohort renders fresh and reused cipher contexts separately (14 and 24). The verified `botapi-getme-release.json.gz` cohort adds current getMe throughput (23).

If present, `mtproto-assembly-live.json.gz` renders separate first-send charts for the protocol clock and full process wall clock (30 and 31).
