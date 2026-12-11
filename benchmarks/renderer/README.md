# Rust PNG renderer

Use the checked raw results directly; no benchmark is timed during rendering. The program emits grayscale PNGs and rebuilt summary CSVs. Titles and subtitles use fixed pixel bands with a tested gap; no image depends on chart height for its header spacing.

Requires Rust stable and DejaVu Sans regular/bold fonts. If they are not in the default Linux DejaVu directory, set `BENCH_FONT_DIR` to a directory containing `DejaVuSans.ttf` and `DejaVuSans-Bold.ttf`.

```sh
cargo run --release --locked --manifest-path render/Cargo.toml -- results . results
```

For isolated verification, pass a different PNG directory and omit the final argument (CSV goes under that output directory's `results/`). Existing obsolete charts will not be deleted by this command.

If present, `tl-comparison.json` and `html-comparison.json` produce summary CSVs and the cross-language charts 19 and 21. Each row needs `case`, `library`, `language` and `median_ns`. The optional `ige-matrix.json` produces separate full encryption and decryption backend charts (20 and 22); their inputs must agree on the ciphertext checksum.

If present, `gcm-rust.json` can contain multiple native implementation IDs (including `rust_aes_gcm` and `rust_ring`); `gcm-py.json` accepts the same schema, e.g. `python_cryptography`.
