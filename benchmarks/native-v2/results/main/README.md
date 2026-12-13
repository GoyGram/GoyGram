# GoyGram 2.0.0 native workloads

784 valid batches, 0 failed. Each case requests 7 independent worker processes.

The main clock is set by each worker. The raw record retains the full process wall clock as well. p95 below is across per-batch operation averages, not per-packet latency. A worker-reported packet or frame p95 is explicitly named in the metrics column. Throughput only counts validated application payload bytes and does not include MTProto, RTP or TCP framing. Local fixtures are not measurements of public Telegram latency.

## calls

![Selected calls throughput workloads](calls-throughput.svg)

![Selected calls latency workloads](calls-latency.svg)

| Case | Batches | Batch ms | µs/op | p95 µs/op | Ops/s | MiB/s | Other medians |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| call-conference-key-rotation | 7/7 | 0.014 | 2.290 | — | 436681.22 | — | validated_peer_epochs=12.00; verified_post_rotation_frames=1.00 |
| call-group-e2e-opus-251b | 7/7 | 0.538 | 16.807 | — | 59500.46 | 14.24 | frames=32.00; sent_rtp_packets=32.00 |
| call-group-e2e-opus-51b | 7/7 | 0.501 | 15.670 | — | 63816.72 | 3.10 | frames=32.00; sent_rtp_packets=32.00 |
| call-group-e2e-setup | 7/7 | 1.956 | 651.886 | — | 1534.01 | — | connected_sessions=3.00 |
| call-group-srtp-h264-32005b | 7/7 | 5.093 | 159.148 | — | 6283.47 | 191.79 | frames=32.00; sent_rtp_packets=896.00 |
| call-group-srtp-h264-4205b | 7/7 | 1.191 | 37.218 | — | 26868.74 | 107.75 | frames=32.00; sent_rtp_packets=128.00 |
| call-group-srtp-opus-251b | 7/7 | 0.505 | 15.770 | — | 63411.54 | 15.18 | frames=32.00; sent_rtp_packets=32.00 |
| call-group-srtp-opus-51b | 7/7 | 0.489 | 15.279 | — | 65450.78 | 3.18 | frames=32.00; sent_rtp_packets=32.00 |
| call-group-srtp-setup | 7/7 | 1.804 | 601.280 | — | 1663.12 | — | connected_sessions=3.00 |
| call-group-srtp-vp8-3601b | 7/7 | 1.005 | 31.410 | — | 31837.47 | 109.34 | frames=32.00; sent_rtp_packets=128.00 |
| call-group-srtp-vp9-3601b | 7/7 | 0.927 | 28.975 | — | 34512.25 | 118.52 | frames=32.00; sent_rtp_packets=128.00 |
| call-ivf-vp8-container | 7/7 | 0.061 | 1.905 | — | 524917.16 | 1802.66 | frames=32.00 |
| call-ivf-vp9-container | 7/7 | 0.062 | 1.924 | — | 519623.92 | 1784.48 | frames=32.00 |
| call-ogg-opus-container | 7/7 | 0.070 | 2.178 | — | 459209.30 | 22.33 | frames=32.00 |
| call-p2p-encrypted-signaling | 7/7 | 0.879 | 27.465 | — | 36410.22 | 3.93 | validated_messages=32.00 |
| call-p2p-h264-32005b | 7/7 | 5.010 | 156.551 | — | 6387.71 | 194.97 | frames=32.00; sent_rtp_packets=896.00 |
| call-p2p-h264-4205b | 7/7 | 1.314 | 41.050 | — | 24360.74 | 97.69 | frames=32.00; sent_rtp_packets=128.00 |
| call-p2p-opus-251b | 7/7 | 0.600 | 18.742 | — | 53355.21 | 12.77 | frames=32.00; sent_rtp_packets=32.00 |
| call-p2p-opus-51b | 7/7 | 0.605 | 18.903 | — | 52901.13 | 2.57 | frames=32.00; sent_rtp_packets=32.00 |
| call-p2p-video-setup | 7/7 | 66.292 | 22097.304 | — | 45.25 | — | connected_sessions=3.00 |
| call-p2p-voice-setup | 7/7 | 68.081 | 22693.791 | — | 44.06 | — | connected_sessions=3.00 |
| call-p2p-vp8-3601b | 7/7 | 1.096 | 34.240 | — | 29205.85 | 100.30 | frames=32.00; sent_rtp_packets=128.00 |
| call-p2p-vp9-3601b | 7/7 | 1.075 | 33.604 | — | 29758.31 | 102.20 | frames=32.00; sent_rtp_packets=128.00 |
| call-presentation-rpc | 7/7 | 0.778 | 24.314 | — | 41127.78 | — | verified_rpcs=64.00 |
| call-rtmp-live-read-signaling | 7/7 | 0.096 | 2.999 | — | 333458.38 | 1302.57 | segments=32.00 |
| call-rtmp-publish | 7/7 | 1.835 | 229.358 | — | 4360.00 | 1.23 | verified_frames=16.00 |

## encrypted-mtproto

![Selected encrypted-mtproto throughput workloads](encrypted-mtproto-throughput.svg)

![Selected encrypted-mtproto latency workloads](encrypted-mtproto-latency.svg)

| Case | Batches | Batch ms | µs/op | p95 µs/op | Ops/s | MiB/s | Other medians |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| charged-download-disk/c1/0ms | 7/7 | 23.548 | 11774.138 | — | 84.93 | 84.93 | client_peak_rss_kib=41316.00; verified_rpcs=16.00 |
| charged-download-disk/c1/20ms | 7/7 | 351.057 | 175528.353 | — | 5.70 | 5.70 | client_peak_rss_kib=41344.00; verified_rpcs=16.00 |
| charged-download-disk/c1/5ms | 7/7 | 105.326 | 52663.067 | — | 18.99 | 18.99 | client_peak_rss_kib=41380.00; verified_rpcs=16.00 |
| charged-download-disk/c4/0ms | 7/7 | 28.715 | 14357.436 | — | 69.65 | 69.65 | client_peak_rss_kib=42080.00; verified_rpcs=16.00 |
| charged-download-disk/c4/20ms | 7/7 | 150.970 | 75484.845 | — | 13.25 | 13.25 | client_peak_rss_kib=42132.00; verified_rpcs=16.00 |
| charged-download-disk/c4/5ms | 7/7 | 56.561 | 28280.607 | — | 35.36 | 35.36 | client_peak_rss_kib=41916.00; verified_rpcs=16.00 |
| charged-download-disk/c8/0ms | 7/7 | 28.533 | 14266.690 | — | 70.09 | 70.09 | client_peak_rss_kib=42820.00; verified_rpcs=16.00 |
| charged-download-disk/c8/20ms | 7/7 | 105.773 | 52886.730 | — | 18.91 | 18.91 | client_peak_rss_kib=42948.00; verified_rpcs=16.00 |
| charged-download-disk/c8/5ms | 7/7 | 52.437 | 26218.481 | — | 38.14 | 38.14 | client_peak_rss_kib=42960.00; verified_rpcs=16.00 |
| download-disk/c1/0ms | 7/7 | 29.498 | 14748.972 | — | 67.80 | 67.80 | client_peak_rss_kib=41220.00; verified_rpcs=18.00 |
| download-disk/c1/20ms | 7/7 | 399.120 | 199559.763 | — | 5.01 | 5.01 | client_peak_rss_kib=41164.00; verified_rpcs=18.00 |
| download-disk/c1/5ms | 7/7 | 125.209 | 62604.662 | — | 15.97 | 15.97 | client_peak_rss_kib=41228.00; verified_rpcs=18.00 |
| download-memory/c1/0ms | 7/7 | 19.199 | 9599.593 | — | 104.17 | 104.17 | client_peak_rss_kib=41032.00; verified_rpcs=18.00 |
| download-memory/c1/20ms | 7/7 | 386.771 | 193385.505 | — | 5.17 | 5.17 | client_peak_rss_kib=40964.00; verified_rpcs=18.00 |
| download-memory/c1/5ms | 7/7 | 114.310 | 57155.249 | — | 17.50 | 17.50 | client_peak_rss_kib=40968.00; verified_rpcs=18.00 |
| fresh-ping/c1/0ms | 7/7 | 51.450 | 17149.971 | — | 58.31 | — | client_peak_rss_kib=38904.00; verified_rpcs=3.00 |
| fresh-ping/c1/20ms | 7/7 | 298.774 | 99591.303 | — | 10.04 | — | client_peak_rss_kib=38852.00; verified_rpcs=3.00 |
| fresh-ping/c1/5ms | 7/7 | 113.534 | 37844.634 | — | 26.42 | — | client_peak_rss_kib=38848.00; verified_rpcs=3.00 |
| state-burst/c1/0ms | 7/7 | 31.714 | 165.175 | — | 6054.18 | — | client_peak_rss_kib=38776.00; rpc_p50_ns=125900.00; rpc_p95_ns=233121.00; verified_rpcs=192.00 |
| state-burst/c1/20ms | 7/7 | 4007.790 | 20873.906 | — | 47.91 | — | client_peak_rss_kib=38768.00; rpc_p50_ns=20503296.00; rpc_p95_ns=21205187.00; verified_rpcs=192.00 |
| state-burst/c1/5ms | 7/7 | 1065.158 | 5547.696 | — | 180.26 | — | client_peak_rss_kib=38788.00; rpc_p50_ns=5359296.00; rpc_p95_ns=5702028.00; verified_rpcs=192.00 |
| state-burst/c20/0ms | 7/7 | 19.021 | 99.065 | — | 10094.35 | — | client_peak_rss_kib=38780.00; rpc_p50_ns=1259628.00; rpc_p95_ns=1975968.00; verified_rpcs=192.00 |
| state-burst/c20/20ms | 7/7 | 217.503 | 1132.827 | — | 882.75 | — | client_peak_rss_kib=38792.00; rpc_p50_ns=21074215.00; rpc_p95_ns=22282802.00; verified_rpcs=192.00 |
| state-burst/c20/5ms | 7/7 | 63.454 | 330.492 | — | 3025.79 | — | client_peak_rss_kib=38852.00; rpc_p50_ns=5769304.00; rpc_p95_ns=6400085.00; verified_rpcs=192.00 |
| state-burst/c48/0ms | 7/7 | 13.810 | 71.929 | — | 13902.68 | — | client_peak_rss_kib=38924.00; rpc_p50_ns=1611188.00; rpc_p95_ns=2993811.00; verified_rpcs=192.00 |
| state-burst/c48/20ms | 7/7 | 96.881 | 504.591 | — | 1981.80 | — | client_peak_rss_kib=38912.00; rpc_p50_ns=22397089.00; rpc_p95_ns=23332049.00; verified_rpcs=192.00 |
| state-burst/c48/5ms | 7/7 | 34.723 | 180.849 | — | 5529.48 | — | client_peak_rss_kib=38840.00; rpc_p50_ns=7213270.00; rpc_p95_ns=8021558.00; verified_rpcs=192.00 |
| state-burst/c8/0ms | 7/7 | 14.527 | 75.661 | — | 13216.83 | — | client_peak_rss_kib=38844.00; rpc_p50_ns=347103.00; rpc_p95_ns=695748.00; verified_rpcs=192.00 |
| state-burst/c8/20ms | 7/7 | 505.061 | 2630.524 | — | 380.15 | — | client_peak_rss_kib=38844.00; rpc_p50_ns=20682848.00; rpc_p95_ns=21127426.00; verified_rpcs=192.00 |
| state-burst/c8/5ms | 7/7 | 140.883 | 733.764 | — | 1362.84 | — | client_peak_rss_kib=38712.00; rpc_p50_ns=5527042.00; rpc_p95_ns=6014684.00; verified_rpcs=192.00 |
| upload-disk/c1/0ms | 7/7 | 24.767 | 12383.601 | — | 80.75 | 80.75 | client_peak_rss_kib=39300.00; verified_rpcs=16.00 |
| upload-disk/c1/20ms | 7/7 | 350.964 | 175481.901 | — | 5.70 | 5.70 | client_peak_rss_kib=39428.00; verified_rpcs=16.00 |
| upload-disk/c1/5ms | 7/7 | 108.750 | 54374.786 | — | 18.39 | 18.39 | client_peak_rss_kib=39364.00; verified_rpcs=16.00 |
| upload-disk/c4/0ms | 7/7 | 23.004 | 11501.939 | — | 86.94 | 86.94 | client_peak_rss_kib=39868.00; verified_rpcs=16.00 |
| upload-disk/c4/20ms | 7/7 | 99.055 | 49527.497 | — | 20.19 | 20.19 | client_peak_rss_kib=39916.00; verified_rpcs=16.00 |
| upload-disk/c4/5ms | 7/7 | 39.707 | 19853.383 | — | 50.37 | 50.37 | client_peak_rss_kib=39876.00; verified_rpcs=16.00 |
| upload-disk/c8/0ms | 7/7 | 24.852 | 12426.073 | — | 80.48 | 80.48 | client_peak_rss_kib=39808.00; verified_rpcs=16.00 |
| upload-disk/c8/20ms | 7/7 | 64.930 | 32465.047 | — | 30.80 | 30.80 | client_peak_rss_kib=40256.00; verified_rpcs=16.00 |
| upload-disk/c8/5ms | 7/7 | 35.180 | 17589.960 | — | 56.85 | 56.85 | client_peak_rss_kib=40184.00; verified_rpcs=16.00 |
| upload-memory/c1/0ms | 7/7 | 26.762 | 13380.822 | — | 74.73 | 74.73 | client_peak_rss_kib=39428.00; verified_rpcs=16.00 |
| upload-memory/c1/20ms | 7/7 | 360.170 | 180085.203 | — | 5.55 | 5.55 | client_peak_rss_kib=39404.00; verified_rpcs=16.00 |
| upload-memory/c1/5ms | 7/7 | 109.517 | 54758.704 | — | 18.26 | 18.26 | client_peak_rss_kib=39532.00; verified_rpcs=16.00 |
| upload-memory/c4/0ms | 7/7 | 22.353 | 11176.478 | — | 89.47 | 89.47 | client_peak_rss_kib=39956.00; verified_rpcs=16.00 |
| upload-memory/c4/20ms | 7/7 | 99.612 | 49805.811 | — | 20.08 | 20.08 | client_peak_rss_kib=39792.00; verified_rpcs=16.00 |
| upload-memory/c4/5ms | 7/7 | 37.739 | 18869.700 | — | 53.00 | 53.00 | client_peak_rss_kib=39944.00; verified_rpcs=16.00 |
| upload-memory/c8/0ms | 7/7 | 28.229 | 14114.431 | — | 70.85 | 70.85 | client_peak_rss_kib=40248.00; verified_rpcs=16.00 |
| upload-memory/c8/20ms | 7/7 | 63.771 | 31885.375 | — | 31.36 | 31.36 | client_peak_rss_kib=40452.00; verified_rpcs=16.00 |
| upload-memory/c8/5ms | 7/7 | 33.246 | 16622.950 | — | 60.16 | 60.16 | client_peak_rss_kib=40696.00; verified_rpcs=16.00 |

## native-network

![Selected native-network throughput workloads](native-network-throughput.svg)

![Selected native-network latency workloads](native-network-latency.svg)

| Case | Batches | Batch ms | µs/op | p95 µs/op | Ops/s | MiB/s | Other medians |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| tcp-direct-rx-256b-c1 | 7/7 | 1.090 | 8.512 | — | 117480.56 | 57.36 | configured_window_per_link=1.00; connection_count=1.00; fixture_reply_delay_ms=0.00; max_in_flight_per_link=1.00; p50_ns=6710.00; p95_ns=9614.00; p99_ns=45719.00; process_peak_rss_kib=2812.00; request_bytes=256.00; response_bytes=256.00; submit_rejections=0.00; workload_process_cpu_us=1728.00 |
| tcp-direct-rx-256b-c32 | 7/7 | 0.552 | 4.316 | — | 231698.11 | 113.13 | configured_window_per_link=32.00; connection_count=1.00; fixture_reply_delay_ms=0.00; max_in_flight_per_link=32.00; p50_ns=62334.00; p95_ns=144788.00; p99_ns=163637.00; process_peak_rss_kib=2740.00; request_bytes=256.00; response_bytes=256.00; submit_rejections=0.00; workload_process_cpu_us=1513.00 |
| tcp-direct-rx-download-256k-c8 | 7/7 | 15.446 | 120.670 | — | 8287.06 | 2072.02 | configured_window_per_link=8.00; connection_count=1.00; fixture_reply_delay_ms=0.00; max_in_flight_per_link=8.00; p50_ns=868328.00; p95_ns=2441564.00; p99_ns=2746829.00; process_peak_rss_kib=3948.00; request_bytes=32.00; response_bytes=262144.00; submit_rejections=0.00; workload_process_cpu_us=17297.00 |
| tcp-download-256k-c8 | 7/7 | 12.876 | 100.590 | — | 9941.35 | 2485.64 | configured_window_per_link=8.00; connection_count=1.00; fixture_reply_delay_ms=0.00; max_in_flight_per_link=8.00; p50_ns=624451.00; p95_ns=1519550.00; p99_ns=1701895.00; process_peak_rss_kib=5940.00; request_bytes=32.00; response_bytes=262144.00; submit_rejections=0.00; workload_process_cpu_us=21145.00 |
| tcp-echo-1m-c1 | 7/7 | 20.774 | 649.175 | — | 1540.42 | 3080.83 | configured_window_per_link=1.00; connection_count=1.00; fixture_reply_delay_ms=0.00; max_in_flight_per_link=1.00; p50_ns=599904.00; p95_ns=1104044.00; p99_ns=2558926.00; process_peak_rss_kib=12160.00; request_bytes=1048576.00; response_bytes=1048576.00; submit_rejections=0.00; workload_process_cpu_us=25634.00 |
| tcp-echo-256b-20ms-c1 | 7/7 | 510.272 | 21261.338 | — | 47.03 | 0.02 | configured_window_per_link=1.00; connection_count=1.00; fixture_reply_delay_ms=20.00; max_in_flight_per_link=1.00; p50_ns=21273949.00; p95_ns=21403775.00; p99_ns=21488741.00; process_peak_rss_kib=2800.00; request_bytes=256.00; response_bytes=256.00; submit_rejections=0.00; workload_process_cpu_us=5568.00 |
| tcp-echo-256b-20ms-c32 | 7/7 | 86.026 | 672.082 | — | 1487.91 | 0.73 | configured_window_per_link=32.00; connection_count=1.00; fixture_reply_delay_ms=20.00; max_in_flight_per_link=32.00; p50_ns=21355653.00; p95_ns=21460870.00; p99_ns=21519934.00; process_peak_rss_kib=2780.00; request_bytes=256.00; response_bytes=256.00; submit_rejections=0.00; workload_process_cpu_us=2405.00 |
| tcp-echo-256b-20ms-c8 | 7/7 | 343.099 | 2680.463 | — | 373.07 | 0.18 | configured_window_per_link=8.00; connection_count=1.00; fixture_reply_delay_ms=20.00; max_in_flight_per_link=8.00; p50_ns=21293546.00; p95_ns=22601911.00; p99_ns=22611005.00; process_peak_rss_kib=2744.00; request_bytes=256.00; response_bytes=256.00; submit_rejections=0.00; workload_process_cpu_us=5840.00 |
| tcp-echo-256b-20ms-four-links-c8 | 7/7 | 86.343 | 674.558 | — | 1482.45 | 0.72 | configured_window_per_link=8.00; connection_count=4.00; fixture_reply_delay_ms=20.00; max_in_flight_per_link=8.00; p50_ns=21469139.00; p95_ns=21752763.00; p99_ns=21760775.00; process_peak_rss_kib=3144.00; request_bytes=256.00; response_bytes=256.00; submit_rejections=0.00; workload_process_cpu_us=4573.00 |
| tcp-echo-256b-5ms-c1 | 7/7 | 199.405 | 6231.404 | — | 160.48 | 0.08 | configured_window_per_link=1.00; connection_count=1.00; fixture_reply_delay_ms=5.00; max_in_flight_per_link=1.00; p50_ns=6205011.00; p95_ns=6330375.00; p99_ns=6397356.00; process_peak_rss_kib=2752.00; request_bytes=256.00; response_bytes=256.00; submit_rejections=0.00; workload_process_cpu_us=4864.00 |
| tcp-echo-256b-c1 | 7/7 | 3.803 | 29.709 | — | 33659.30 | 16.44 | configured_window_per_link=1.00; connection_count=1.00; fixture_reply_delay_ms=0.00; max_in_flight_per_link=1.00; p50_ns=20701.00; p95_ns=58999.00; p99_ns=110917.00; process_peak_rss_kib=2780.00; request_bytes=256.00; response_bytes=256.00; submit_rejections=0.00; workload_process_cpu_us=4299.00 |
| tcp-echo-256b-c32 | 7/7 | 1.023 | 7.992 | — | 125129.41 | 61.10 | configured_window_per_link=32.00; connection_count=1.00; fixture_reply_delay_ms=0.00; max_in_flight_per_link=32.00; p50_ns=161844.00; p95_ns=245850.00; p99_ns=252981.00; process_peak_rss_kib=2808.00; request_bytes=256.00; response_bytes=256.00; submit_rejections=0.00; workload_process_cpu_us=1902.00 |
| tcp-echo-256b-c8 | 7/7 | 1.097 | 8.567 | — | 116720.91 | 56.99 | configured_window_per_link=8.00; connection_count=1.00; fixture_reply_delay_ms=0.00; max_in_flight_per_link=8.00; p50_ns=40451.00; p95_ns=103116.00; p99_ns=124497.00; process_peak_rss_kib=2788.00; request_bytes=256.00; response_bytes=256.00; submit_rejections=0.00; workload_process_cpu_us=2150.00 |
| tcp-echo-256b-four-links-c8 | 7/7 | 0.817 | 6.381 | — | 156724.27 | 76.53 | configured_window_per_link=8.00; connection_count=4.00; fixture_reply_delay_ms=0.00; max_in_flight_per_link=8.00; p50_ns=133351.00; p95_ns=318840.00; p99_ns=326822.00; process_peak_rss_kib=3132.00; request_bytes=256.00; response_bytes=256.00; submit_rejections=0.00; workload_process_cpu_us=2495.00 |
| tcp-echo-32b-c1 | 7/7 | 3.106 | 24.269 | — | 41205.24 | 2.51 | configured_window_per_link=1.00; connection_count=1.00; fixture_reply_delay_ms=0.00; max_in_flight_per_link=1.00; p50_ns=20190.00; p95_ns=38779.00; p99_ns=65399.00; process_peak_rss_kib=2784.00; request_bytes=32.00; response_bytes=32.00; submit_rejections=0.00; workload_process_cpu_us=3936.00 |
| tcp-echo-4k-c1 | 7/7 | 5.078 | 39.674 | — | 25205.27 | 196.92 | configured_window_per_link=1.00; connection_count=1.00; fixture_reply_delay_ms=0.00; max_in_flight_per_link=1.00; p50_ns=29915.00; p95_ns=76255.00; p99_ns=145138.00; process_peak_rss_kib=2744.00; request_bytes=4096.00; response_bytes=4096.00; submit_rejections=0.00; workload_process_cpu_us=5841.00 |
| tcp-echo-64k-c1 | 7/7 | 9.526 | 74.424 | — | 13436.61 | 1679.58 | configured_window_per_link=1.00; connection_count=1.00; fixture_reply_delay_ms=0.00; max_in_flight_per_link=1.00; p50_ns=69685.00; p95_ns=121934.00; p99_ns=205930.00; process_peak_rss_kib=3484.00; request_bytes=65536.00; response_bytes=65536.00; submit_rejections=0.00; workload_process_cpu_us=11147.00 |
| tcp-echo-64k-c32 | 7/7 | 9.022 | 70.484 | — | 14187.62 | 1773.45 | configured_window_per_link=32.00; connection_count=1.00; fixture_reply_delay_ms=0.00; max_in_flight_per_link=32.00; p50_ns=1746772.00; p95_ns=3973938.00; p99_ns=4071826.00; process_peak_rss_kib=6776.00; request_bytes=65536.00; response_bytes=65536.00; submit_rejections=1.00; workload_process_cpu_us=14828.00 |
| tcp-echo-64k-c8 | 7/7 | 7.772 | 60.715 | — | 16470.37 | 2058.80 | configured_window_per_link=8.00; connection_count=1.00; fixture_reply_delay_ms=0.00; max_in_flight_per_link=8.00; p50_ns=443198.00; p95_ns=763991.00; p99_ns=879064.00; process_peak_rss_kib=4488.00; request_bytes=65536.00; response_bytes=65536.00; submit_rejections=0.00; workload_process_cpu_us=12805.00 |
| tcp-echo-64k-four-links-c8 | 7/7 | 7.164 | 55.971 | — | 17866.53 | 2233.32 | configured_window_per_link=8.00; connection_count=4.00; fixture_reply_delay_ms=0.00; max_in_flight_per_link=8.00; p50_ns=1118826.00; p95_ns=3156556.00; p99_ns=3262627.00; process_peak_rss_kib=8140.00; request_bytes=65536.00; response_bytes=65536.00; submit_rejections=0.00; workload_process_cpu_us=12950.00 |
| tcp-failover-stalled-connect | 7/7 | 606.785 | 151696.237 | — | 6.59 | 0.00 | max_in_flight_per_link=0.00; p50_ns=151768471.00; p95_ns=152176516.00; p99_ns=152176516.00; process_peak_rss_kib=3068.00; route_ready_p95_ns=152062284.00; submit_rejections=0.00; workload_process_cpu_us=3907.00 |
| tcp-recover-after-peer-close | 7/7 | 406.718 | 101679.499 | — | 9.83 | 0.00 | max_in_flight_per_link=0.00; p50_ns=101544884.00; p95_ns=102145496.00; p99_ns=102145496.00; process_peak_rss_kib=2772.00; submit_rejections=0.00; workload_process_cpu_us=5170.00 |
| tcp-send-queue-byte-backpressure | 7/7 | 5.753 | 1438.227 | — | 695.30 | 1564.59 | max_in_flight_per_link=8.00; p50_ns=934258.00; p95_ns=2977927.00; p99_ns=2977927.00; process_peak_rss_kib=7464.00; submit_rejections=4.00; workload_process_cpu_us=10602.00 |
| tcp-send-queue-count-backpressure | 7/7 | 2.734 | 683.403 | — | 1463.27 | 22.95 | max_in_flight_per_link=256.00; p50_ns=657621.00; p95_ns=920046.00; p99_ns=920046.00; process_peak_rss_kib=2960.00; submit_rejections=4.00; workload_process_cpu_us=4662.00 |
| tcp-upload-256k-c8 | 7/7 | 16.342 | 127.668 | — | 7832.82 | 1958.44 | configured_window_per_link=8.00; connection_count=1.00; fixture_reply_delay_ms=0.00; max_in_flight_per_link=8.00; p50_ns=692232.00; p95_ns=3325442.00; p99_ns=3484951.00; process_peak_rss_kib=5904.00; request_bytes=262144.00; response_bytes=32.00; submit_rejections=2.00; workload_process_cpu_us=22278.00 |

## secret-chats

![Selected secret-chats throughput workloads](secret-chats-throughput.svg)

![Selected secret-chats latency workloads](secret-chats-latency.svg)

| Case | Batches | Batch ms | µs/op | p95 µs/op | Ops/s | MiB/s | Other medians |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| secret-accept-first-text | 7/7 | 31.859 | 7964.830 | — | 125.55 | — |  |
| secret-default-rekey | 7/7 | 31.034 | 15516.999 | — | 64.45 | — | messages_until_rekey=196.00 |
| secret-establish | 7/7 | 31.789 | 10596.328 | — | 94.37 | — |  |
| secret-file-disk-11534349b | 7/7 | 147.459 | 73729.709 | — | 13.56 | 149.19 |  |
| secret-file-disk-716813b | 7/7 | 13.326 | 4442.154 | — | 225.12 | 153.89 |  |
| secret-file-memory-65549b | 7/7 | 2.641 | 880.323 | — | 1135.95 | 71.01 |  |
| secret-order-gap-recovery | 7/7 | 0.262 | 65.501 | — | 15266.88 | — |  |
| secret-persisted-reopen | 7/7 | 11.092 | 2773.023 | — | 360.62 | — |  |
| secret-text-1024b | 7/7 | 0.254 | 21.149 | — | 47284.49 | 46.18 |  |
| secret-text-4096b | 7/7 | 0.437 | 36.377 | — | 27490.28 | 107.38 |  |
| secret-text-64b | 7/7 | 0.187 | 15.602 | — | 64095.03 | 3.91 |  |
| secret-text-batch-32 | 7/7 | 43.748 | 113.928 | — | 8777.51 | 0.93 |  |
| secret-ttl-read-delete | 7/7 | 0.729 | 60.775 | — | 16454.18 | — |  |

[Raw samples](raw.json.gz) · [Failures](failures.json) · [Build and environment](provenance.json).
