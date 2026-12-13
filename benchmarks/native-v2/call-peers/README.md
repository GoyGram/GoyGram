# Calls: scoped peer references for GoyGram 2.0.0

These measurements compare **30 of the 43 existing call scenarios** at the media or container layer.
The references are not full Telegram SDKs. They do not prove call setup or compatibility with official clients.
The separate RTMP publish-through-close comparison uses a modified clock and is not counted among the 30.

- **Pion**: RTP v1.10.6 (`9a8f93554133824676326b43f068167fef01a884`), SRTP v3.1.3 (`508d3e9955121cfe30d7e15791d5810d1290c438`), Go 1.27.5.
  Actual loopback UDP and authenticated AES-128-GCM SRTP; 64-packet replay windows, a 1180-byte RTP packet budget before the authentication tag, the same encoded payloads and RTP timestamps. Pion uses fresh shared keys set up before measuring (no call setup or external route). GoyGram uses its Rust DTLS-SRTP pipeline with mock Telegram signaling. The clock begins after both setups. Pion is an established media-reference endpoint, not a Telegram group/SFU implementation. Its bare endpoints do not measure GoyGram's Python event delivery or asyncio tasks as an isolated cost; those are part of GoyGram's measured path. Duplex transfers two frames per operation, one each way; the slower observed delivery is measured. Neither side ran capture, encode/decode, rendering, live Telegram or a TURN relay.
- **PyAV**: 19.1.0, FFmpeg libavformat 63.16.100. Both write a fresh container in memory, then recover the same encoded packet. IVF keeps 640×360 metadata and timestamp; Ogg retains 48 kHz stereo. The PyAV writer remuxes packets without running an encoder in the clock. Container bytes need not be identical (e.g. vendor tags or Ogg page layout); validated media packets are identical.
- **Evidence**: seven batches per worker/scenario, randomized by the existing Rust stand, CPUs 3 and 6, identical installed 2.0.0 wheel. All 511 samples completed. All 210 matched pairs agreed on operation count, verified bytes, frame count and, where applicable, total RTP packet count. Values below are batch medians, not significance tests.

| Workload | Reference | GoyGram, µs/op | Reference, µs/op | GoyGram frame p95, µs | Reference frame p95, µs |
| --- | --- | ---: | ---: | ---: | ---: |
| `call-group-srtp-h264-32005b` | Pion RTP/SRTP | 143.18 | 262.66 | — | — |
| `call-group-srtp-h264-4205b` | Pion RTP/SRTP | 43.25 | 44.69 | — | — |
| `call-group-srtp-opus-251b` | Pion RTP/SRTP | 14.93 | 7.54 | — | — |
| `call-group-srtp-opus-51b` | Pion RTP/SRTP | 15.06 | 5.15 | — | — |
| `call-group-srtp-vp8-3601b` | Pion RTP/SRTP | 29.55 | 27.18 | — | — |
| `call-group-srtp-vp9-3601b` | Pion RTP/SRTP | 33.95 | 33.89 | — | — |
| `call-p2p-h264-32005b` | Pion RTP/SRTP | 158.26 | 308.93 | — | — |
| `call-p2p-h264-4205b` | Pion RTP/SRTP | 51.02 | 38.70 | — | — |
| `call-p2p-opus-251b` | Pion RTP/SRTP | 18.48 | 6.04 | — | — |
| `call-p2p-opus-51b` | Pion RTP/SRTP | 19.70 | 6.38 | — | — |
| `call-p2p-vp8-3601b` | Pion RTP/SRTP | 35.53 | 32.83 | — | — |
| `call-p2p-vp9-3601b` | Pion RTP/SRTP | 31.47 | 30.76 | — | — |
| `call-group-srtp-h264-32005b-delivery` | Pion RTP/SRTP | 135.71 | 311.57 | 193.05 | 495.72 |
| `call-group-srtp-h264-4205b-delivery` | Pion RTP/SRTP | 36.28 | 41.95 | 89.41 | 82.67 |
| `call-group-srtp-opus-251b-delivery` | Pion RTP/SRTP | 13.66 | 5.49 | 16.61 | 10.10 |
| `call-group-srtp-opus-51b-delivery` | Pion RTP/SRTP | 12.93 | 5.03 | 17.61 | 9.38 |
| `call-group-srtp-vp8-3601b-delivery` | Pion RTP/SRTP | 24.99 | 26.47 | 34.21 | 34.60 |
| `call-group-srtp-vp9-3601b-delivery` | Pion RTP/SRTP | 24.26 | 29.23 | 37.85 | 49.20 |
| `call-p2p-duplex-h264-delivery` | Pion RTP/SRTP | 187.60 | 282.68 | 257.45 | 439.71 |
| `call-p2p-duplex-mixed-delivery` | Pion RTP/SRTP | 56.62 | 50.00 | 81.11 | 73.15 |
| `call-p2p-duplex-opus-delivery` | Pion RTP/SRTP | 41.59 | 11.89 | 56.23 | 18.43 |
| `call-p2p-h264-32005b-delivery` | Pion RTP/SRTP | 145.05 | 252.38 | 211.34 | 477.17 |
| `call-p2p-h264-4205b-delivery` | Pion RTP/SRTP | 35.05 | 43.17 | 46.69 | 73.05 |
| `call-p2p-opus-251b-delivery` | Pion RTP/SRTP | 20.48 | 4.73 | 32.22 | 8.30 |
| `call-p2p-opus-51b-delivery` | Pion RTP/SRTP | 19.47 | 4.36 | 27.51 | 9.34 |
| `call-p2p-vp8-3601b-delivery` | Pion RTP/SRTP | 36.41 | 30.34 | 57.96 | 55.19 |
| `call-p2p-vp9-3601b-delivery` | Pion RTP/SRTP | 32.86 | 28.43 | 58.96 | 56.56 |
| `call-ivf-vp8-container` | PyAV/FFmpeg | 2.41 | 115.57 | — | — |
| `call-ivf-vp9-container` | PyAV/FFmpeg | 2.29 | 120.35 | — | — |
| `call-ogg-opus-container` | PyAV/FFmpeg | 2.73 | 210.39 | — | — |

## RTMP TCP publish through close

Both sessions connect to the same local RTMP fixture and send headers outside the clock. The publish batch, flush/close, and verification of every AAC tag and H.264 keyframe tag are timed. PyAV's interleaver holds the final AAC packet until close, so its previous clock would not end on the same result as GoyGram's original before-close case. Both subjects passed seven verified batches at eight media pairs each (2,368 bytes and 16 frames per batch); this is not a playback or capture benchmark.

| Workload | GoyGram, µs/pair | PyAV, µs/pair |
| --- | ---: | ---: |
| Publish and close | 305.94 | 243.36 |

## Existing scenarios with no matching peer

TDLib's [ready state](https://core.telegram.org/tdlib/docs/classtd_1_1td__api_1_1call_state_ready.html) exposes keys and settings for a separate media engine, not the encoded media transport measured here. [gotd](https://github.com/gotd/td) integrates tgcalls for voice/video; [ntgcalls](https://github.com/pytgcalls/ntgcalls) provides a different WebRTC media path and its documented [external audio example](https://github.com/pytgcalls/pytgcalls/blob/master/example/frame_sending/example_frame_sending.py) supplies PCM, not encoded Opus packets. A matching Telegram call or conference/SFU signaling fixture is not provided by these adapters. No times are assigned to them, MadelineProto, or libtgvoip for these cases:

- `call-conference-key-rotation`
- `call-group-e2e-opus-251b`
- `call-group-e2e-opus-251b-delivery`
- `call-group-e2e-opus-51b`
- `call-group-e2e-opus-51b-delivery`
- `call-group-e2e-setup`
- `call-group-srtp-setup`
- `call-p2p-encrypted-signaling`
- `call-p2p-video-setup`
- `call-p2p-voice-setup`
- `call-presentation-rpc`
- `call-rtmp-live-read-signaling`
- `call-rtmp-publish`

## Reproduce

Build the Pion adapter with Go 1.27.5 from `benchmarks/native-v2/call-peers/pion/` using
`go build -buildvcs=false -trimpath -o pion-media .`. Install the 2.0.0 wheel into
`.venv`, and install `av==19.1.0` and `goygram==2.0.0` into a separate
`.bench-call-refs` virtual environment with Python 3.13.18. Use the existing Rust
stand with the supplied configs, setting available CPUs if needed:

```sh
stand=benchmarks/native-v2/stand/target/release/goygram-native-bench
"$stand" benchmarks/native-v2/call-peers/paired-calls.json /tmp/goygram-call-peer-results
"$stand" benchmarks/native-v2/call-peers/paired-rtmp.json /tmp/goygram-rtmp-peer-results
```
