# Direct receive vs normal read: same TCP workload, different implementations

Seven repeats per workload and implementation on the same fixture. The two codec references use normal Tokio socket reads. They do not implement or measure the GoyGram DirectRx handoff. This is a workload comparison, not an API-, SDK-, or receive-mechanism equivalence claim. Numbers are descriptive medians. Batch timings exclude connect/preamble and DirectRx handoff for GoyGram. For p95, GoyGram observes completed validation batches, while references observe each frame; use matched aggregate payload throughput as the primary comparison.

| Workload | MiB/s GoyGram DirectRx | Telegram codec normal read | Grammers codec normal read | p95 µs GoyGram DirectRx | Telegram codec normal read | Grammers codec normal read |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| tcp-direct-rx-256b-c1 | 51.402 | 20.899 | 18.369 | 11.898 | 38.788 | 38.197 |
| tcp-direct-rx-download-256k-c8 | 2326.655 | 2263.044 | 2640.046 | 1739.692 | 1353.690 | 1247.195 |
| tcp-direct-rx-256b-c32 | 117.350 | 91.971 | 107.339 | 143.056 | 214.393 | 146.621 |
