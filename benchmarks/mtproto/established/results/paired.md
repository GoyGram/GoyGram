# Paired benchmark results

| Dataset | Scenario | External SDK | Metric | Pairs | Median speedup (95% CI) | Holm p | Decision |
| --- | --- | --- | --- | ---: | ---: | ---: | --- |
| Established encrypted MTProto: updates.getState | get-state/c1/0ms | Grammers | throughput | 15/15 | 0.535× (0.442–0.713) | 0.0161 | loss |
| Established encrypted MTProto: updates.getState | get-state/c1/0ms | Grammers | within_batch_p95 | 15/15 | 0.167× (0.124–0.250) | 0.0161 | loss |
| Established encrypted MTProto: updates.getState | get-state/c1/20ms | Grammers | throughput | 15/15 | 0.997× (0.974–1.013) | 0.0161 | practical tie |
| Established encrypted MTProto: updates.getState | get-state/c1/20ms | Grammers | within_batch_p95 | 15/15 | 1.045× (0.915–1.060) | — | inconclusive |
| Established encrypted MTProto: updates.getState | get-state/c20/0ms | Grammers | throughput | 15/15 | 1.018× (0.666–1.620) | — | inconclusive |
| Established encrypted MTProto: updates.getState | get-state/c20/0ms | Grammers | within_batch_p95 | 15/15 | 1.566× (1.153–2.412) | 1.0000 | inconclusive |
| Established encrypted MTProto: updates.getState | get-state/c20/20ms | Grammers | throughput | 15/15 | 1.164× (1.155–1.195) | 0.0011 | win |
| Established encrypted MTProto: updates.getState | get-state/c20/20ms | Grammers | within_batch_p95 | 15/15 | 1.905× (1.814–1.959) | 0.0011 | win |
| Established encrypted MTProto: updates.getState | get-state/c5/0ms | Grammers | throughput | 15/15 | 0.475× (0.370–0.571) | 0.0011 | loss |
| Established encrypted MTProto: updates.getState | get-state/c5/0ms | Grammers | within_batch_p95 | 15/15 | 0.192× (0.109–0.604) | 0.1108 | inconclusive |
| Established encrypted MTProto: updates.getState | get-state/c5/20ms | Grammers | throughput | 15/15 | 1.041× (1.005–1.044) | 0.1108 | inconclusive |
| Established encrypted MTProto: updates.getState | get-state/c5/20ms | Grammers | within_batch_p95 | 15/15 | 1.020× (0.986–1.070) | — | inconclusive |

## Method

- Practical band: 0.9524–1.0500×. Minimum 10 pairs. The Holm family includes 36 tests across complete comparisons.
- Pairs share a scenario and repeat. Unequal request counts, response sizes or recorded CPU placement are not pooled; GoyGram variants are not external comparators.
- Speedup is the exponentiated median paired log ratio. Values above 1 favor the candidate. Bootstrap resamples repeats, not individual calls within the same batch.
- A win, loss or practical tie requires a 95% percentile interval beyond its stated margin and an exact paired sign test surviving familywise Holm adjustment. A tie is not the same as inconclusive.
- Failed or missing pairs prevent categorical claims. Remaining timings in incomplete rows are descriptive only: no outliers deleted, and no failures substituted.
- Pairing and monotonic elapsed timers do not eliminate host scheduling, CPU frequency and steal-time variation. Intervals describe these repeats, not other devices or networks.
