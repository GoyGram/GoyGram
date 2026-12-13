# Paired benchmark results

| Dataset | Scenario | External SDK | Metric | Pairs | Median speedup (95% CI) | Holm p | Decision |
| --- | --- | --- | --- | ---: | ---: | ---: | --- |
| Established encrypted MTProto 2.0.0 | get-state/c1/0ms | Grammers 0.12.0 | throughput | 12/12 | 0.474× (0.383–0.647) | 0.1396 | inconclusive |
| Established encrypted MTProto 2.0.0 | get-state/c1/0ms | Grammers 0.12.0 | within_batch_p95 | 12/12 | 0.514× (0.377–0.892) | 1.0000 | inconclusive |
| Established encrypted MTProto 2.0.0 | get-state/c1/20ms | Grammers 0.12.0 | throughput | 12/12 | 0.989× (0.964–1.011) | 0.8101 | inconclusive |
| Established encrypted MTProto 2.0.0 | get-state/c1/20ms | Grammers 0.12.0 | within_batch_p95 | 12/12 | 0.973× (0.928–1.046) | — | inconclusive |
| Established encrypted MTProto 2.0.0 | get-state/c20/0ms | Grammers 0.12.0 | throughput | 12/12 | 0.957× (0.895–1.297) | — | inconclusive |
| Established encrypted MTProto 2.0.0 | get-state/c20/0ms | Grammers 0.12.0 | within_batch_p95 | 12/12 | 1.403× (0.972–1.775) | — | inconclusive |
| Established encrypted MTProto 2.0.0 | get-state/c20/20ms | Grammers 0.12.0 | throughput | 12/12 | 1.200× (1.186–1.210) | 0.0117 | win |
| Established encrypted MTProto 2.0.0 | get-state/c20/20ms | Grammers 0.12.0 | within_batch_p95 | 12/12 | 1.940× (1.919–1.986) | 0.0117 | win |
| Established encrypted MTProto 2.0.0 | get-state/c48/0ms | Grammers 0.12.0 | throughput | 12/12 | 0.908× (0.873–1.119) | — | inconclusive |
| Established encrypted MTProto 2.0.0 | get-state/c48/0ms | Grammers 0.12.0 | within_batch_p95 | 12/12 | 1.360× (1.203–1.583) | 0.1396 | inconclusive |
| Established encrypted MTProto 2.0.0 | get-state/c48/20ms | Grammers 0.12.0 | throughput | 12/12 | 1.427× (1.400–1.445) | 0.0117 | win |
| Established encrypted MTProto 2.0.0 | get-state/c48/20ms | Grammers 0.12.0 | within_batch_p95 | 12/12 | 1.891× (1.839–1.926) | 0.0117 | win |
| Established encrypted MTProto 2.0.0 | get-state/c5/0ms | Grammers 0.12.0 | throughput | 12/12 | 0.809× (0.538–1.329) | — | inconclusive |
| Established encrypted MTProto 2.0.0 | get-state/c5/0ms | Grammers 0.12.0 | within_batch_p95 | 12/12 | 1.030× (0.642–2.021) | — | inconclusive |
| Established encrypted MTProto 2.0.0 | get-state/c5/20ms | Grammers 0.12.0 | throughput | 12/12 | 1.041× (1.020–1.050) | 1.0000 | inconclusive |
| Established encrypted MTProto 2.0.0 | get-state/c5/20ms | Grammers 0.12.0 | within_batch_p95 | 12/12 | 1.885× (1.538–1.954) | 0.8101 | inconclusive |

## Method

- Practical band: 0.9524–1.0500×. Minimum 10 pairs. The Holm family includes 48 tests across complete comparisons.
- Pairs share a scenario and repeat. Unequal request counts, response sizes or recorded CPU placement are not pooled; GoyGram variants are not external comparators.
- Speedup is the exponentiated median paired log ratio. Values above 1 favor the candidate. Bootstrap resamples repeats, not individual calls within the same batch.
- A win, loss or practical tie requires a 95% percentile interval beyond its stated margin and an exact paired sign test surviving familywise Holm adjustment. A tie is not the same as inconclusive.
- Failed or missing pairs prevent categorical claims. Remaining timings in incomplete rows are descriptive only: no outliers deleted, and no failures substituted.
- Pairing and monotonic elapsed timers do not eliminate host scheduling, CPU frequency and steal-time variation. Intervals describe these repeats, not other devices or networks.
