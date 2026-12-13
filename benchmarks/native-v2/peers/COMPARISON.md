# GoyGram 2.0.0: peer comparison for all 129 cases

**55** SDK matches, **5** broader workflow comparisons, **51** independent references, **1** diagnostics only, and **17** without a numerical peer. Original solo measurements are not reused as a candidate in a paired comparison.

Rows use newly executed samples. Times are median microseconds per verified operation; throughput is median MiB/s when both workloads verify equal byte counts. For equivalent complete pairs the factor is median peer time divided by candidate time; above 1 favors GoyGram in this workload. Incomplete pairs display matching-repeat medians, but no factor. Broader workflows and diagnostics show their observations without claiming equal work. These are descriptive results, not a significance claim.

![Selected paired workload ratios](comparison.svg)

## call-delivery

| Case | Peer / scope | Pairs | GoyGram µs/op | Peer µs/op | Paired factor | GoyGram MiB/s | Peer MiB/s |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| call-group-e2e-opus-251b-delivery | Not compared: No peer validates the same extra conference audio E2E layer. | — | — | — | — | — | — |
| call-group-e2e-opus-51b-delivery | Not compared: No peer validates the same extra conference audio E2E layer. | — | — | — | — | — | — |
| call-group-srtp-h264-32005b-delivery | Pion RTP + SRTP over UDP (Reference) | 7/7 | 135.71 | 311.57 | 1.875× | 224.91 | 97.96 |
| call-group-srtp-h264-4205b-delivery | Pion RTP + SRTP over UDP (Reference) | 7/7 | 36.28 | 41.95 | 1.091× | 110.53 | 95.60 |
| call-group-srtp-opus-251b-delivery | Pion RTP + SRTP over UDP (Reference) | 7/7 | 13.66 | 5.49 | 0.381× | 17.53 | 43.61 |
| call-group-srtp-opus-51b-delivery | Pion RTP + SRTP over UDP (Reference) | 7/7 | 12.93 | 5.03 | 0.401× | 3.76 | 9.68 |
| call-group-srtp-vp8-3601b-delivery | Pion RTP + SRTP over UDP (Reference) | 7/7 | 24.99 | 26.47 | 1.073× | 137.40 | 129.73 |
| call-group-srtp-vp9-3601b-delivery | Pion RTP + SRTP over UDP (Reference) | 7/7 | 24.26 | 29.23 | 1.111× | 141.56 | 117.47 |
| call-p2p-duplex-h264-delivery | Pion RTP + SRTP over UDP (Reference) | 7/7 | 187.60 | 282.68 | 1.473× | 184.07 | 122.16 |
| call-p2p-duplex-mixed-delivery | Pion RTP + SRTP over UDP (Reference) | 7/7 | 56.62 | 50.00 | 0.757× | 75.05 | 84.99 |
| call-p2p-duplex-opus-delivery | Pion RTP + SRTP over UDP (Reference) | 7/7 | 41.59 | 11.89 | 0.235× | 6.93 | 24.22 |
| call-p2p-h264-32005b-delivery | Pion RTP + SRTP over UDP (Reference) | 7/7 | 145.05 | 252.38 | 1.829× | 210.42 | 120.94 |
| call-p2p-h264-4205b-delivery | Pion RTP + SRTP over UDP (Reference) | 7/7 | 35.05 | 43.17 | 1.166× | 114.42 | 92.88 |
| call-p2p-opus-251b-delivery | Pion RTP + SRTP over UDP (Reference) | 7/7 | 20.48 | 4.73 | 0.205× | 11.69 | 50.64 |
| call-p2p-opus-51b-delivery | Pion RTP + SRTP over UDP (Reference) | 7/7 | 19.47 | 4.36 | 0.227× | 2.50 | 11.17 |
| call-p2p-vp8-3601b-delivery | Pion RTP + SRTP over UDP (Reference) | 7/7 | 36.41 | 30.34 | 0.766× | 94.32 | 113.19 |
| call-p2p-vp9-3601b-delivery | Pion RTP + SRTP over UDP (Reference) | 7/7 | 32.86 | 28.43 | 0.831× | 104.50 | 120.81 |

## calls

| Case | Peer / scope | Pairs | GoyGram µs/op | Peer µs/op | Paired factor | GoyGram MiB/s | Peer MiB/s |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| call-conference-key-rotation | Not compared: No paired peer executes the same conference epoch chain and post-rotation receive. | — | — | — | — | — | — |
| call-group-e2e-opus-251b | Not compared: The common SRTP backend cannot substitute for the extra conference audio encryption. | — | — | — | — | — | — |
| call-group-e2e-opus-51b | Not compared: The common SRTP backend cannot substitute for the extra conference audio encryption. | — | — | — | — | — | — |
| call-group-e2e-setup | Not compared: No equivalent peer group setup with the same Telegram control plane and extra audio encryption. | — | — | — | — | — | — |
| call-group-srtp-h264-32005b | Pion RTP + SRTP over UDP (Reference) | 7/7 | 143.18 | 262.66 | 1.908× | 213.17 | 116.21 |
| call-group-srtp-h264-4205b | Pion RTP + SRTP over UDP (Reference) | 7/7 | 43.25 | 44.69 | 0.790× | 92.73 | 89.74 |
| call-group-srtp-opus-251b | Pion RTP + SRTP over UDP (Reference) | 7/7 | 14.93 | 7.54 | 0.514× | 16.03 | 31.77 |
| call-group-srtp-opus-51b | Pion RTP + SRTP over UDP (Reference) | 7/7 | 15.06 | 5.15 | 0.296× | 3.23 | 9.45 |
| call-group-srtp-setup | Not compared: No equivalent peer group setup with the same Telegram control plane. | — | — | — | — | — | — |
| call-group-srtp-vp8-3601b | Pion RTP + SRTP over UDP (Reference) | 7/7 | 29.55 | 27.18 | 0.861× | 116.20 | 126.37 |
| call-group-srtp-vp9-3601b | Pion RTP + SRTP over UDP (Reference) | 7/7 | 33.95 | 33.89 | 0.884× | 101.16 | 101.32 |
| call-ivf-vp8-container | PyAV + FFmpeg (Reference) | 7/7 | 2.41 | 115.57 | 46.155× | 1424.49 | 29.71 |
| call-ivf-vp9-container | PyAV + FFmpeg (Reference) | 7/7 | 2.29 | 120.35 | 49.874× | 1501.47 | 28.54 |
| call-ogg-opus-container | PyAV + FFmpeg (Reference) | 7/7 | 2.73 | 210.39 | 76.773× | 17.80 | 0.23 |
| call-p2p-encrypted-signaling | Not compared: No same signaling messages and delivery semantics exposed by the paired peers. | — | — | — | — | — | — |
| call-p2p-h264-32005b | Pion RTP + SRTP over UDP (Reference) | 7/7 | 158.26 | 308.93 | 1.679× | 192.86 | 98.80 |
| call-p2p-h264-4205b | Pion RTP + SRTP over UDP (Reference) | 7/7 | 51.02 | 38.70 | 0.945× | 78.60 | 103.61 |
| call-p2p-opus-251b | Pion RTP + SRTP over UDP (Reference) | 7/7 | 18.48 | 6.04 | 0.236× | 12.95 | 39.60 |
| call-p2p-opus-51b | Pion RTP + SRTP over UDP (Reference) | 7/7 | 19.70 | 6.38 | 0.163× | 2.47 | 7.62 |
| call-p2p-video-setup | Not compared: No official client's complete Telegram request/accept and media setup path in the broker. | — | — | — | — | — | — |
| call-p2p-voice-setup | Not compared: No official client's complete Telegram request/accept and media setup path in the broker. | — | — | — | — | — | — |
| call-p2p-vp8-3601b | Pion RTP + SRTP over UDP (Reference) | 7/7 | 35.53 | 32.83 | 0.710× | 96.65 | 104.61 |
| call-p2p-vp9-3601b | Pion RTP + SRTP over UDP (Reference) | 7/7 | 31.47 | 30.76 | 0.843× | 109.12 | 111.65 |
| call-presentation-rpc | Not compared: The original checks Telegram presentation RPC arguments; the media references do not send them. | — | — | — | — | — | — |
| call-rtmp-live-read-signaling | Not compared: The original reads mocked Telegram live segments, not ordinary RTMP playback. | — | — | — | — | — | — |
| call-rtmp-publish | Not compared: No equivalently validated TCP RTMP publishing path in the paired runs. | — | — | — | — | — | — |

## encrypted-mtproto

| Case | Peer / scope | Pairs | GoyGram µs/op | Peer µs/op | Paired factor | GoyGram MiB/s | Peer MiB/s |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| charged-download-disk/c1/0ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 11058.42 | 12528.62 | 1.174× | 90.43 | 79.82 |
| charged-download-disk/c1/20ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 175916.82 | 182320.45 | 1.017× | 5.68 | 5.48 |
| charged-download-disk/c1/5ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 6/7 | 51747.92 | 56867.06 | — | 19.33 | 17.59 |
| charged-download-disk/c1/5ms | Telethon + cryptg, fresh confirmation (SDK) | 7/7 | 52356.53 | 55552.84 | 1.056× | 19.10 | 18.00 |
| charged-download-disk/c4/0ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 11713.94 | 14862.24 | 1.269× | 85.37 | 67.28 |
| charged-download-disk/c4/20ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 73327.08 | 76561.73 | 1.059× | 13.64 | 13.06 |
| charged-download-disk/c4/5ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 27252.28 | 29362.55 | 1.077× | 36.69 | 34.06 |
| charged-download-disk/c8/0ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 13722.51 | 14705.48 | 1.140× | 72.87 | 68.00 |
| charged-download-disk/c8/20ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 53700.98 | 56582.50 | 1.057× | 18.62 | 17.67 |
| charged-download-disk/c8/5ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 23424.64 | 26374.56 | 1.129× | 42.69 | 37.92 |
| download-disk/c1/0ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 11557.21 | 13444.06 | 1.147× | 86.53 | 74.38 |
| download-disk/c1/20ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 195848.61 | 199949.43 | 1.025× | 5.11 | 5.00 |
| download-disk/c1/5ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 59611.57 | 61184.14 | 1.018× | 16.78 | 16.34 |
| download-memory/c1/0ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 10315.48 | 11090.25 | 1.023× | 96.94 | 90.17 |
| download-memory/c1/20ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 192809.22 | 195051.34 | 1.011× | 5.19 | 5.13 |
| download-memory/c1/5ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 56858.71 | 60896.72 | 1.074× | 17.59 | 16.42 |
| fresh-ping/c1/0ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 18140.77 | 81669.48 | 4.155× | — | — |
| fresh-ping/c1/0ms | Grammers 0.12.0 SDK (SDK) | 7/7 | 16412.94 | 24098.04 | 1.480× | — | — |
| fresh-ping/c1/20ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 98855.87 | 156784.56 | 1.569× | — | — |
| fresh-ping/c1/20ms | Grammers 0.12.0 SDK (SDK) | 7/7 | 100937.04 | 129020.48 | 1.259× | — | — |
| fresh-ping/c1/5ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 38544.37 | 107674.04 | 2.698× | — | — |
| fresh-ping/c1/5ms | Grammers 0.12.0 SDK (SDK) | 7/7 | 37766.87 | 51376.48 | 1.340× | — | — |
| state-burst/c1/0ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 164.73 | 224.63 | 1.650× | — | — |
| state-burst/c1/0ms | Grammers 0.12.0 SDK (SDK) | 7/7 | 166.63 | 159.71 | 0.936× | — | — |
| state-burst/c1/20ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 21061.89 | 20963.88 | 1.005× | — | — |
| state-burst/c1/20ms | Grammers 0.12.0 SDK (SDK) | 7/7 | 20865.14 | 20632.94 | 0.990× | — | — |
| state-burst/c1/5ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 5602.13 | 5697.16 | 1.011× | — | — |
| state-burst/c1/5ms | Grammers 0.12.0 SDK (SDK) | 7/7 | 5393.44 | 5392.77 | 0.996× | — | — |
| state-burst/c20/0ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 65.17 | 101.64 | 1.234× | — | — |
| state-burst/c20/0ms | Grammers 0.12.0 SDK (SDK) | 7/7 | 65.58 | 48.95 | 0.844× | — | — |
| state-burst/c20/20ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 1142.60 | 1137.27 | 1.006× | — | — |
| state-burst/c20/20ms | Grammers 0.12.0 SDK (SDK) | 7/7 | 1107.23 | 1224.83 | 1.113× | — | — |
| state-burst/c20/5ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 325.83 | 341.10 | 1.050× | — | — |
| state-burst/c20/5ms | Grammers 0.12.0 SDK (SDK) | 7/7 | 325.56 | 346.67 | 1.065× | — | — |
| state-burst/c48/0ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 84.21 | 70.55 | 0.769× | — | — |
| state-burst/c48/0ms | Grammers 0.12.0 SDK (SDK) | 7/7 | 68.69 | 51.71 | 0.713× | — | — |
| state-burst/c48/20ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 491.29 | 490.90 | 0.981× | — | — |
| state-burst/c48/20ms | Grammers 0.12.0 SDK (SDK) | 7/7 | 494.66 | 578.77 | 1.190× | — | — |
| state-burst/c48/5ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 179.37 | 181.94 | 1.004× | — | — |
| state-burst/c48/5ms | Grammers 0.12.0 SDK (SDK) | 7/7 | 171.01 | 185.40 | 1.070× | — | — |
| state-burst/c8/0ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 76.64 | 91.95 | 1.156× | — | — |
| state-burst/c8/0ms | Grammers 0.12.0 SDK (SDK) | 7/7 | 99.91 | 53.91 | 0.669× | — | — |
| state-burst/c8/20ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 2691.47 | 2685.11 | 1.010× | — | — |
| state-burst/c8/20ms | Grammers 0.12.0 SDK (SDK) | 7/7 | 2601.23 | 2701.93 | 1.039× | — | — |
| state-burst/c8/5ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 740.70 | 746.62 | 1.008× | — | — |
| state-burst/c8/5ms | Grammers 0.12.0 SDK (SDK) | 7/7 | 719.33 | 719.46 | 1.004× | — | — |
| upload-disk/c1/0ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 15345.53 | 36843.47 | 2.746× | 65.17 | 27.14 |
| upload-disk/c1/20ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 185559.62 | 201207.56 | 1.126× | 5.39 | 4.97 |
| upload-disk/c1/5ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 56810.42 | 79914.72 | 1.429× | 17.60 | 12.51 |
| upload-disk/c4/0ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 11375.54 | 28933.95 | 2.699× | 87.91 | 34.56 |
| upload-disk/c4/20ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 50425.97 | 68847.45 | 1.358× | 19.83 | 14.52 |
| upload-disk/c4/5ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 19731.72 | 39082.28 | 1.985× | 50.68 | 25.59 |
| upload-disk/c8/0ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 11068.13 | 29267.00 | 2.560× | 90.35 | 34.17 |
| upload-disk/c8/20ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 32834.26 | 49319.49 | 1.572× | 30.46 | 20.28 |
| upload-disk/c8/5ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 16769.99 | 34708.48 | 2.051× | 59.63 | 28.81 |
| upload-memory/c1/0ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 11716.40 | 32897.44 | 2.821× | 85.35 | 30.40 |
| upload-memory/c1/20ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 175460.92 | 203890.23 | 1.172× | 5.70 | 4.90 |
| upload-memory/c1/5ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 54704.10 | 76072.58 | 1.369× | 18.28 | 13.15 |
| upload-memory/c4/0ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 9456.33 | 34476.85 | 3.448× | 105.75 | 29.00 |
| upload-memory/c4/20ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 49740.75 | 75844.14 | 1.542× | 20.10 | 13.18 |
| upload-memory/c4/5ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 18997.37 | 42722.51 | 2.376× | 52.64 | 23.41 |
| upload-memory/c8/0ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 11164.34 | 34598.15 | 3.140× | 89.57 | 28.90 |
| upload-memory/c8/20ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 33009.96 | 54057.32 | 1.721× | 30.29 | 18.50 |
| upload-memory/c8/5ms | Telethon 1.46.0 + cryptg 0.6.1 (SDK) | 7/7 | 16389.41 | 40885.28 | 2.765× | 61.01 | 24.46 |

## native-network

| Case | Peer / scope | Pairs | GoyGram µs/op | Peer µs/op | Paired factor | GoyGram MiB/s | Peer MiB/s |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| tcp-direct-rx-256b-c1 | Telegram mtproto-core + Tokio normal reads (Reference) | 7/7 | 9.50 | 23.36 | 1.321× | 51.40 | 20.90 |
| tcp-direct-rx-256b-c1 | Grammers Intermediate + Tokio normal reads (Reference) | 7/7 | 9.50 | 26.58 | 2.469× | 51.40 | 18.37 |
| tcp-direct-rx-256b-c32 | Telegram mtproto-core + Tokio normal reads (Reference) | 7/7 | 4.16 | 5.31 | 1.375× | 117.35 | 91.97 |
| tcp-direct-rx-256b-c32 | Grammers Intermediate + Tokio normal reads (Reference) | 7/7 | 4.16 | 4.55 | 1.093× | 117.35 | 107.34 |
| tcp-direct-rx-download-256k-c8 | Telegram mtproto-core + Tokio normal reads (Reference) | 7/7 | 107.46 | 110.48 | 0.982× | 2326.66 | 2263.04 |
| tcp-direct-rx-download-256k-c8 | Grammers Intermediate + Tokio normal reads (Reference) | 7/7 | 107.46 | 94.71 | 0.907× | 2326.66 | 2640.05 |
| tcp-download-256k-c8 | Telegram mtproto-core + Tokio (Reference) | 7/7 | 115.49 | 108.02 | 0.936× | 2164.86 | 2314.66 |
| tcp-download-256k-c8 | Grammers Intermediate 0.12.0 + Tokio (Reference) | 7/7 | 115.49 | 100.78 | 0.873× | 2164.86 | 2481.04 |
| tcp-echo-1m-c1 | Telegram mtproto-core + Tokio (Reference) | 7/7 | 755.08 | 797.58 | 1.261× | 2648.72 | 2507.59 |
| tcp-echo-1m-c1 | Grammers Intermediate 0.12.0 + Tokio (Reference) | 7/7 | 755.08 | 841.30 | 1.050× | 2648.72 | 2377.27 |
| tcp-echo-256b-20ms-c1 | Telegram mtproto-core + Tokio (Reference) | 7/7 | 21281.02 | 21280.29 | 0.999× | 0.02 | 0.02 |
| tcp-echo-256b-20ms-c1 | Grammers Intermediate 0.12.0 + Tokio (Reference) | 7/7 | 21281.02 | 21188.58 | 0.996× | 0.02 | 0.02 |
| tcp-echo-256b-20ms-c32 | Telegram mtproto-core + Tokio (Reference) | 7/7 | 667.82 | 666.83 | 0.999× | 0.73 | 0.73 |
| tcp-echo-256b-20ms-c32 | Grammers Intermediate 0.12.0 + Tokio (Reference) | 7/7 | 667.82 | 667.08 | 0.999× | 0.73 | 0.73 |
| tcp-echo-256b-20ms-c8 | Telegram mtproto-core + Tokio (Reference) | 7/7 | 2658.61 | 2660.92 | 1.001× | 0.18 | 0.18 |
| tcp-echo-256b-20ms-c8 | Grammers Intermediate 0.12.0 + Tokio (Reference) | 7/7 | 2658.61 | 2656.00 | 1.000× | 0.18 | 0.18 |
| tcp-echo-256b-20ms-four-links-c8 | Telegram mtproto-core + Tokio (Reference) | 7/7 | 672.21 | 670.00 | 0.996× | 0.73 | 0.73 |
| tcp-echo-256b-20ms-four-links-c8 | Grammers Intermediate 0.12.0 + Tokio (Reference) | 7/7 | 672.21 | 667.93 | 0.994× | 0.73 | 0.73 |
| tcp-echo-256b-5ms-c1 | Telegram mtproto-core + Tokio (Reference) | 7/7 | 6197.07 | 6222.56 | 1.006× | 0.08 | 0.08 |
| tcp-echo-256b-5ms-c1 | Grammers Intermediate 0.12.0 + Tokio (Reference) | 7/7 | 6197.07 | 6203.47 | 0.996× | 0.08 | 0.08 |
| tcp-echo-256b-c1 | Telegram mtproto-core + Tokio (Reference) | 7/7 | 27.41 | 27.09 | 0.991× | 17.82 | 18.02 |
| tcp-echo-256b-c1 | Grammers Intermediate 0.12.0 + Tokio (Reference) | 7/7 | 27.41 | 20.88 | 0.913× | 17.82 | 23.38 |
| tcp-echo-256b-c32 | Telegram mtproto-core + Tokio (Reference) | 7/7 | 5.80 | 5.19 | 0.877× | 84.14 | 94.00 |
| tcp-echo-256b-c32 | Grammers Intermediate 0.12.0 + Tokio (Reference) | 7/7 | 5.80 | 5.24 | 1.074× | 84.14 | 93.24 |
| tcp-echo-256b-c8 | Telegram mtproto-core + Tokio (Reference) | 7/7 | 11.16 | 6.28 | 0.561× | 43.76 | 77.78 |
| tcp-echo-256b-c8 | Grammers Intermediate 0.12.0 + Tokio (Reference) | 7/7 | 11.16 | 6.84 | 0.612× | 43.76 | 71.36 |
| tcp-echo-256b-four-links-c8 | Telegram mtproto-core + Tokio (Reference) | 7/7 | 6.17 | 4.83 | 0.821× | 79.15 | 101.03 |
| tcp-echo-256b-four-links-c8 | Grammers Intermediate 0.12.0 + Tokio (Reference) | 7/7 | 6.17 | 4.92 | 0.863× | 79.15 | 99.34 |
| tcp-echo-32b-c1 | Telegram mtproto-core + Tokio (Reference) | 7/7 | 25.68 | 27.76 | 0.980× | 2.38 | 2.20 |
| tcp-echo-32b-c1 | Grammers Intermediate 0.12.0 + Tokio (Reference) | 7/7 | 25.68 | 22.85 | 0.791× | 2.38 | 2.67 |
| tcp-echo-4k-c1 | Telegram mtproto-core + Tokio (Reference) | 7/7 | 31.62 | 24.62 | 0.813× | 247.05 | 317.35 |
| tcp-echo-4k-c1 | Grammers Intermediate 0.12.0 + Tokio (Reference) | 7/7 | 31.62 | 26.30 | 0.766× | 247.05 | 297.10 |
| tcp-echo-64k-c1 | Telegram mtproto-core + Tokio (Reference) | 7/7 | 84.63 | 56.93 | 0.645× | 1476.93 | 2195.85 |
| tcp-echo-64k-c1 | Grammers Intermediate 0.12.0 + Tokio (Reference) | 7/7 | 84.63 | 57.35 | 0.646× | 1476.93 | 2179.77 |
| tcp-echo-64k-c32 | Telegram mtproto-core + Tokio (Reference) | 7/7 | 58.28 | 54.03 | 0.768× | 2144.86 | 2313.39 |
| tcp-echo-64k-c32 | Grammers Intermediate 0.12.0 + Tokio (Reference) | 7/7 | 58.28 | 44.68 | 0.737× | 2144.86 | 2797.53 |
| tcp-echo-64k-c8 | Telegram mtproto-core + Tokio (Reference) | 7/7 | 48.29 | 40.16 | 0.855× | 2588.62 | 3112.31 |
| tcp-echo-64k-c8 | Grammers Intermediate 0.12.0 + Tokio (Reference) | 7/7 | 48.29 | 33.59 | 0.621× | 2588.62 | 3721.69 |
| tcp-echo-64k-four-links-c8 | Telegram mtproto-core + Tokio (Reference) | 7/7 | 59.00 | 37.04 | 0.578× | 2118.60 | 3374.76 |
| tcp-echo-64k-four-links-c8 | Grammers Intermediate 0.12.0 + Tokio (Reference) | 7/7 | 59.00 | 37.26 | 0.631× | 2118.60 | 3355.19 |
| tcp-failover-stalled-connect | Not compared: The full peer route race is not accessible through the plain Intermediate fixture. | — | — | — | — | — | — |
| tcp-recover-after-peer-close | Not compared: The peer codec is not the reconnecting client; recovery was not measured. | — | — | — | — | — | — |
| tcp-send-queue-byte-backpressure | Not compared: The codec has no matched item or byte admission policy to measure. | — | — | — | — | — | — |
| tcp-send-queue-count-backpressure | Not compared: The codec has no matched item or byte admission policy to measure. | — | — | — | — | — | — |
| tcp-upload-256k-c8 | Telegram mtproto-core + Tokio (Reference) | 7/7 | 99.47 | 113.74 | 1.021× | 2513.56 | 2198.24 |
| tcp-upload-256k-c8 | Grammers Intermediate 0.12.0 + Tokio (Reference) | 7/7 | 99.47 | 86.49 | 0.840× | 2513.56 | 2890.95 |

## secret-chats

| Case | Peer / scope | Pairs | GoyGram µs/op | Peer µs/op | Paired factor | GoyGram MiB/s | Peer MiB/s |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| secret-accept-first-text | tg-secret 0.1.3 + cryptg 0.6.1 (SDK) | 7/7 | 7762.80 | 60619.81 | 7.836× | — | — |
| secret-default-rekey | tg-secret 0.1.3 + cryptg 0.6.1 (Workflow) | 7/7 | 14881.71 | 168085.72 | — | — | — |
| secret-establish | tg-secret 0.1.3 + cryptg 0.6.1 (Workflow) | 7/7 | 10933.30 | 76117.77 | — | — | — |
| secret-file-disk-11534349b | tg-secret-core 0.1.1 + Teleproto (Workflow) | 7/7 | 47022.67 | 1300370.55 | — | 233.93 | 8.46 |
| secret-file-disk-716813b | tg-secret-core 0.1.1 + Teleproto (Workflow) | 7/7 | 3976.45 | 94591.27 | — | 171.91 | 7.23 |
| secret-file-memory-65549b | WTelegramClient 4.4.13 (SDK) | 7/7 | 872.24 | 12892.44 | 14.188× | 71.67 | 4.85 |
| secret-order-gap-recovery | tg-secret-core 0.1.1 + Teleproto (SDK) | 7/7 | 65.10 | 4381.54 | 64.303× | — | — |
| secret-persisted-reopen | tg-secret-core 0.1.1 + Teleproto (Workflow) | 7/7 | 174.55 | 2648.11 | — | — | — |
| secret-text-1024b | tg-secret 0.1.3 + cryptg 0.6.1 (SDK) | 7/7 | 21.89 | 159.11 | 7.661× | 44.62 | 6.14 |
| secret-text-4096b | tg-secret 0.1.3 + cryptg 0.6.1 (SDK) | 7/7 | 34.93 | 181.86 | 4.733× | 111.83 | 21.48 |
| secret-text-64b | tg-secret 0.1.3 + cryptg 0.6.1 (SDK) | 7/7 | 19.84 | 159.22 | 7.889× | 3.08 | 0.38 |
| secret-text-batch-32 | tg-secret 0.1.3 + cryptg 0.6.1 (SDK) | 7/7 | 9.40 | 126.80 | 13.163× | 11.26 | 0.83 |
| secret-ttl-read-delete | WTelegramClient 4.4.13 with app callbacks (Diagnostic) | 7/7 | 53.71 | 341.32 | — | — | — |
