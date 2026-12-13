# Encrypted MTProto: GoyGram 2.0.0 vs Grammers 0.12.0

Unadjusted descriptive medians; not statistical wins or real Telegram latency. Paired speedup above 1 favors GoyGram.

| Case | Complete pairs | GoyGram ms/op | Grammers ms/op | Paired speedup | GoyGram faster | GoyGram / Grammers RPC p95 (ms) |
|---|---:|---:|---:|---:|---:|---:|
| fresh-ping/c1/0ms | 7/7 | 16.413 | 24.098 | 1.480× | 7/7 | — |
| fresh-ping/c1/5ms | 7/7 | 37.767 | 51.376 | 1.340× | 7/7 | — |
| fresh-ping/c1/20ms | 7/7 | 100.937 | 129.020 | 1.259× | 7/7 | — |
| state-burst/c1/0ms | 7/7 | 0.167 | 0.160 | 0.936× | 3/7 | 0.227 / 0.267 |
| state-burst/c1/5ms | 7/7 | 5.393 | 5.393 | 0.996× | 3/7 | 5.577 / 5.893 |
| state-burst/c1/20ms | 7/7 | 20.865 | 20.633 | 0.990× | 1/7 | 21.195 / 21.313 |
| state-burst/c8/0ms | 7/7 | 0.100 | 0.054 | 0.669× | 1/7 | 0.826 / 0.640 |
| state-burst/c8/5ms | 7/7 | 0.719 | 0.719 | 1.004× | 4/7 | 5.741 / 5.697 |
| state-burst/c8/20ms | 7/7 | 2.601 | 2.702 | 1.039× | 7/7 | 20.858 / 21.124 |
| state-burst/c20/0ms | 7/7 | 0.066 | 0.049 | 0.844× | 2/7 | 1.518 / 1.312 |
| state-burst/c20/5ms | 7/7 | 0.326 | 0.347 | 1.065× | 7/7 | 6.416 / 11.271 |
| state-burst/c20/20ms | 7/7 | 1.107 | 1.225 | 1.113× | 7/7 | 21.511 / 41.425 |
| state-burst/c48/0ms | 7/7 | 0.069 | 0.052 | 0.713× | 1/7 | 3.377 / 2.672 |
| state-burst/c48/5ms | 7/7 | 0.171 | 0.185 | 1.070× | 5/7 | 7.840 / 12.489 |
| state-burst/c48/20ms | 7/7 | 0.495 | 0.579 | 1.190× | 7/7 | 23.410 / 42.603 |

0 failed worker samples. Incomplete pairs are not ranked.
