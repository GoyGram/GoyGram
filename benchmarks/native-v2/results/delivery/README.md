# GoyGram 2.0.0 native workloads

119 valid batches, 0 failed. Each case requests 7 independent worker processes.

The main clock is set by each worker. The raw record retains the full process wall clock as well. p95 below is across per-batch operation averages, not per-packet latency. A worker-reported packet or frame p95 is explicitly named in the metrics column. Throughput only counts validated application payload bytes and does not include MTProto, RTP or TCP framing. Local fixtures are not measurements of public Telegram latency.

## call-delivery

![Selected call-delivery throughput workloads](call-delivery-throughput.svg)

![Selected call-delivery latency workloads](call-delivery-latency.svg)

| Case | Batches | Batch ms | µs/op | p95 µs/op | Ops/s | MiB/s | Other medians |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| call-group-e2e-opus-251b-delivery | 7/7 | 1.977 | 15.445 | — | 64744.27 | 15.50 | delivery_delta_p95_ns=16725.00; delivery_p50_ns=12068.00; delivery_p95_ns=20972.00; delivery_p99_ns=86440.00; sent_rtp_packets=128.00; undelivered_frames=0.00; verified_frames=128.00 |
| call-group-e2e-opus-51b-delivery | 7/7 | 1.711 | 13.370 | — | 74796.11 | 3.64 | delivery_delta_p95_ns=4618.00; delivery_p50_ns=11908.00; delivery_p95_ns=17506.00; delivery_p99_ns=34863.00; sent_rtp_packets=128.00; undelivered_frames=0.00; verified_frames=128.00 |
| call-group-srtp-h264-32005b-delivery | 7/7 | 18.277 | 142.787 | — | 7003.44 | 213.76 | delivery_delta_p95_ns=86120.00; delivery_p50_ns=124267.00; delivery_p95_ns=231359.00; delivery_p99_ns=333452.00; sent_rtp_packets=3584.00; undelivered_frames=0.00; verified_frames=128.00 |
| call-group-srtp-h264-4205b-delivery | 7/7 | 3.810 | 29.765 | — | 33596.94 | 134.73 | delivery_delta_p95_ns=37256.00; delivery_p50_ns=25799.00; delivery_p95_ns=50926.00; delivery_p99_ns=105759.00; sent_rtp_packets=512.00; undelivered_frames=0.00; verified_frames=128.00 |
| call-group-srtp-opus-251b-delivery | 7/7 | 1.768 | 13.814 | — | 72390.25 | 17.33 | delivery_delta_p95_ns=20511.00; delivery_p50_ns=11106.00; delivery_p95_ns=21482.00; delivery_p99_ns=53641.00; sent_rtp_packets=128.00; undelivered_frames=0.00; verified_frames=128.00 |
| call-group-srtp-opus-51b-delivery | 7/7 | 1.729 | 13.506 | — | 74043.87 | 3.60 | delivery_delta_p95_ns=24537.00; delivery_p50_ns=10976.00; delivery_p95_ns=18928.00; delivery_p99_ns=58258.00; sent_rtp_packets=128.00; undelivered_frames=0.00; verified_frames=128.00 |
| call-group-srtp-vp8-3601b-delivery | 7/7 | 3.275 | 25.582 | — | 39089.89 | 134.24 | delivery_delta_p95_ns=37586.00; delivery_p50_ns=21773.00; delivery_p95_ns=52068.00; delivery_p99_ns=88553.00; sent_rtp_packets=512.00; undelivered_frames=0.00; verified_frames=128.00 |
| call-group-srtp-vp9-3601b-delivery | 7/7 | 3.080 | 24.061 | — | 41560.33 | 142.73 | delivery_delta_p95_ns=20791.00; delivery_p50_ns=21582.00; delivery_p95_ns=33962.00; delivery_p99_ns=78408.00; sent_rtp_packets=512.00; undelivered_frames=0.00; verified_frames=128.00 |
| call-p2p-duplex-h264-delivery | 7/7 | 24.976 | 195.127 | — | 5124.87 | 176.97 | delivery_delta_p95_ns=114723.00; delivery_p50_ns=162375.00; delivery_p95_ns=282485.00; delivery_p99_ns=340813.00; sent_rtp_packets=4096.00; undelivered_frames=0.00; verified_frames=256.00 |
| call-p2p-duplex-mixed-delivery | 7/7 | 8.000 | 62.501 | — | 15999.85 | 67.99 | delivery_delta_p95_ns=79470.00; delivery_p50_ns=44216.00; delivery_p95_ns=110637.00; delivery_p99_ns=179891.00; sent_rtp_packets=640.00; undelivered_frames=0.00; verified_frames=256.00 |
| call-p2p-duplex-opus-delivery | 7/7 | 5.343 | 41.739 | — | 23958.46 | 6.90 | delivery_delta_p95_ns=47532.00; delivery_p50_ns=27983.00; delivery_p95_ns=57647.00; delivery_p99_ns=118208.00; sent_rtp_packets=256.00; undelivered_frames=0.00; verified_frames=256.00 |
| call-p2p-h264-32005b-delivery | 7/7 | 18.502 | 144.549 | — | 6918.09 | 211.16 | delivery_delta_p95_ns=105308.00; delivery_p50_ns=125789.00; delivery_p95_ns=217247.00; delivery_p99_ns=309436.00; sent_rtp_packets=3584.00; undelivered_frames=0.00; verified_frames=128.00 |
| call-p2p-h264-4205b-delivery | 7/7 | 4.554 | 35.580 | — | 28105.42 | 112.71 | delivery_delta_p95_ns=29173.00; delivery_p50_ns=29184.00; delivery_p95_ns=47912.00; delivery_p99_ns=149936.00; sent_rtp_packets=512.00; undelivered_frames=0.00; verified_frames=128.00 |
| call-p2p-opus-251b-delivery | 7/7 | 2.626 | 20.514 | — | 48746.36 | 11.67 | delivery_delta_p95_ns=23566.00; delivery_p50_ns=14282.00; delivery_p95_ns=28333.00; delivery_p99_ns=80771.00; sent_rtp_packets=128.00; undelivered_frames=0.00; verified_frames=128.00 |
| call-p2p-opus-51b-delivery | 7/7 | 2.454 | 19.170 | — | 52165.33 | 2.54 | delivery_delta_p95_ns=24928.00; delivery_p50_ns=14161.00; delivery_p95_ns=29564.00; delivery_p99_ns=93311.00; sent_rtp_packets=128.00; undelivered_frames=0.00; verified_frames=128.00 |
| call-p2p-vp8-3601b-delivery | 7/7 | 4.250 | 33.206 | — | 30114.71 | 103.42 | delivery_delta_p95_ns=59499.00; delivery_p50_ns=25128.00; delivery_p95_ns=64107.00; delivery_p99_ns=174823.00; sent_rtp_packets=512.00; undelivered_frames=0.00; verified_frames=128.00 |
| call-p2p-vp9-3601b-delivery | 7/7 | 4.423 | 34.553 | — | 28941.37 | 99.39 | delivery_delta_p95_ns=70476.00; delivery_p50_ns=25578.00; delivery_p95_ns=67321.00; delivery_p99_ns=173031.00; sent_rtp_packets=512.00; undelivered_frames=0.00; verified_frames=128.00 |

[Raw samples](raw.json.gz) · [Failures](failures.json) · [Build and environment](provenance.json).
