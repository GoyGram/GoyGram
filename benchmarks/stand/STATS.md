# Paired benchmark reports

Run `goy-bench stats CONFIG.json OUTPUT.json` after finishing the raw runs. The inputs may be JSON or gzipped JSON. Supply a failure sidecar when the runner produced one. Paths are relative to the working directory.

```json
{
  "min_pairs": 10,
  "tolerance": 0.05,
  "bootstrap_draws": 10000,
  "markdown_output": "benchmarks/paired-results.md",
  "datasets": [
    {
      "name":"Fresh MTProto",
      "kind":"cold",
      "input":"benchmarks/results/fresh.json.gz",
      "failures":"benchmarks/results/fresh.json.failures.json",
      "candidate":"GoyGram candidate",
      "expected_repeats":15
    },
    {
      "name":"Bot API",
      "kind":"bot",
      "input":"benchmarks/results/bot.json",
      "candidate":"GoyGram candidate default",
      "expected_repeats":18
    }
  ]
}
```

Each input is one cohort with the same fixture, scheduling policy and workloads. The stand matches the candidate and each external competitor on scenario and repeat index, rejects duplicates and reports missing attempts. GoyGram version or mode comparisons are intentionally excluded from this external report. `self_clients` may also name internal comparison labels. Explicit `exclude` entries must contain a scenario key, a competitor and a nonempty reason describing incomparable semantics; e.g. `{"case":"state / 20 ms","competitor":"Example","reason":"This client completes a separate authenticated state lookup."}` A failed attempt is not a semantic exclusion.

Cold metrics are time to the completed workload and the measured handshake component. Bot metrics are requests per second per batch and p95 request latency **within** each batch, using nearest rank. The report uses one paired ratio per batch/repeat so 100 calls in one process do not count as 100 independent repetitions. The 10,000 deterministic bootstrap draws resample those paired ratios and report percentile 95% intervals. Both a practical interval and exact paired sign-test evidence are required: the stand Holm-adjusts the win, loss and equivalence hypotheses across all complete metric rows in the generated report. Its reciprocal 5% band is 0.9524–1.0500×. Incomplete rows can show descriptive timings, but they are never declared wins, losses or practical ties.

Keep the raw inputs with the report. Record clock type, platform/runtime and CPU placement; use the same pinned client CPU, randomized execution order within repeats and the same fixture for all SDKs where possible. The report can detect different recorded affinities, not unreported interference. These intervals do not generalize beyond the measured host and conditions.
