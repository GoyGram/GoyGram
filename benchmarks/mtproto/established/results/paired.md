# Paired benchmark results

| Dataset | Scenario | External SDK | Metric | Pairs | Median speedup (95% CI) | Holm p | Decision |
| --- | --- | --- | --- | ---: | ---: | ---: | --- |
| Established encrypted MTProto: updates.getState | get-state/c1/0ms | Grammers | throughput | 15/15 | 0.601× (0.444–0.737) | 0.5449 | inconclusive |
| Established encrypted MTProto: updates.getState | get-state/c1/0ms | Grammers | within_batch_p95 | 15/15 | 0.602× (0.475–0.861) | 0.5449 | inconclusive |
| Established encrypted MTProto: updates.getState | get-state/c1/20ms | Grammers | throughput | 15/15 | 1.000× (0.994–1.006) | 0.0166 | practical tie |
| Established encrypted MTProto: updates.getState | get-state/c1/20ms | Grammers | within_batch_p95 | 15/15 | 0.993× (0.979–1.011) | 0.5449 | inconclusive |
| Established encrypted MTProto: updates.getState | get-state/c20/0ms | Grammers | throughput | 15/15 | 0.812× (0.683–1.057) | — | inconclusive |
| Established encrypted MTProto: updates.getState | get-state/c20/0ms | Grammers | within_batch_p95 | 15/15 | 0.833× (0.808–1.347) | — | inconclusive |
| Established encrypted MTProto: updates.getState | get-state/c20/20ms | Grammers | throughput | 15/15 | 1.181× (1.159–1.187) | 0.0011 | win |
| Established encrypted MTProto: updates.getState | get-state/c20/20ms | Grammers | within_batch_p95 | 15/15 | 1.869× (1.808–1.944) | 0.0011 | win |
| Established encrypted MTProto: updates.getState | get-state/c5/0ms | Grammers | throughput | 15/15 | 0.707× (0.563–0.885) | 0.1219 | inconclusive |
| Established encrypted MTProto: updates.getState | get-state/c5/0ms | Grammers | within_batch_p95 | 15/15 | 0.764× (0.606–1.260) | — | inconclusive |
| Established encrypted MTProto: updates.getState | get-state/c5/20ms | Grammers | throughput | 15/15 | 1.041× (1.022–1.045) | 0.1219 | inconclusive |
| Established encrypted MTProto: updates.getState | get-state/c5/20ms | Grammers | within_batch_p95 | 15/15 | 1.012× (0.948–1.083) | — | inconclusive |

## Method

- Practical band: 0.9524–1.0500×. Minimum 10 pairs. The Holm family includes 36 tests across complete comparisons.
- Pairs share a scenario and repeat. Unequal request counts, response sizes or recorded CPU placement are not pooled; GoyGram variants are not external comparators.
- Speedup is the exponentiated median paired log ratio. Values above 1 favor the candidate. Bootstrap resamples repeats, not individual calls within the same batch.
- A win, loss or practical tie requires a 95% percentile interval beyond its stated margin and an exact paired sign test surviving familywise Holm adjustment. A tie is not the same as inconclusive.
- Failed or missing pairs prevent categorical claims. Remaining timings in incomplete rows are descriptive only: no outliers deleted, and no failures substituted.
- Pairing and monotonic elapsed timers do not eliminate host scheduling, CPU frequency and steal-time variation. Intervals describe these repeats, not other devices or networks.
