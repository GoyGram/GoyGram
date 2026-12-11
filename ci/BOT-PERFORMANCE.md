# Bot API regression gate

The CI workflow compares installed HEAD and base wheels on the same Linux vCPU with the Rust loopback fixture. It uses 15 alternating paired repetitions, each a fresh SDK worker with 100 measured calls, for `getMe` and a short `sendMessage`. Setup and IPC are not measured. Workload execution and returned payload are verified; the installed versions are recorded. Both wheels run outside their source trees with a clean, identical environment and pinned runtime dependencies. For branch pushes the baseline is the old head; for manual runs select a commit or tag, or use the first parent.

The benchmark tracks throughput and batch p95. Only a statistically supported throughput regression trips the speed gate: candidate elapsed time must be more than 5% longer than baseline for equal request counts, with the paired 95% bootstrap interval beyond that margin and Holm-adjusted sign-test evidence at 0.05. Inconclusive timing is not failure or equivalence. Noise can still affect a shared VM despite pinning; diagnostics are available as paired estimates and raw samples. Invalid, incomplete or incorrect workload attempts are a separate error and can never pass the gate.

Run locally with Linux, Rust, and Python 3.13 installed:

```sh
ci/run-bot-performance.sh HEAD^ /tmp/goy-bot-perf
```

The private CI A/B is not included in the public benchmark leaderboard.
