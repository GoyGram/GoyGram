# GoyGram 2.0.0 benchmarks

[Fresh MTProto](#fresh-mtproto) · [Established MTProto](#established-mtproto) · [Bot API](#bot-api) · [HTML](#html) · [TL, cryptography and imports](#tl-cryptography-and-imports) · [Reproduce](#reproduce)

These results use an installed Linux x86-64 wheel built with the default release settings. The Rust stand runs local fixtures and validates the work done by each SDK. These are not measurements of public Telegram latency.

The stand adds twelve SDKs or peers: Pyrogram, Hydrogram, Kurigram, pyTelegramBotAPI, telepot, node-telegram-bot-api, puregram, TeleBot (JS), telegram-bot-api (Go), Telebot (Go), WTelegramClient, and TDLib. WTelegramClient and TDLib support secret chats. Their measured operations here are AES-IGE and HTML respectively, not a whole secret chat. GoyGram's secret chat and call workflows passed local two-peer regression tests. They are not ranked by speed and the local tests do not establish interoperability with official Telegram apps.

For a deeper look at the new runtime, see [129 native network, encrypted MTProto, call and secret-chat scenarios](native-v2/README.md). These use the published 2.0.0 wheel and separate local transport, control-plane and media measurements.

## Fresh MTProto

**760/760 attempts succeeded** across seven workflows. Each trial starts a new process, negotiates a fresh authorization key, and verifies the reply. There is no saved client key or priming RPC. The protocol clock excludes local schema setup; the process clock includes SDK startup, local schema setup when needed, and exit. Neither includes internet downloads.

First-send medians, in milliseconds. TDLib does not use the raw loopback fixture: its public API starts with account and database setup, not a raw request to the fixture's generated trust root.

| SDK | Protocol · 0 ms | Process · 0 ms | Protocol · 20 ms | Process · 20 ms |
| --- | --- | --- | --- | --- |
| GoyGram 2.0.0 | 22.29 | 178.08 | 106.50 | 272.83 |
| Grammers 0.12.0 | 38.02 | 44.48 | 137.46 | 144.08 |
| Hydrogram 0.2.0 | 127.00 | 1,209.05 | 206.59 | 1,341.18 |
| Kurigram 2.2.28 | 130.67 | 1,698.27 | 222.15 | 1,992.22 |
| Pyrogram 2.0.106 | 169.49 | 1,152.97 | 203.72 | 1,114.32 |
| Teleproto 1.236.0 | 240.72 | 865.75 | 301.87 | 913.38 |
| Telethon 1.46.0 / cryptg 0.6.1 | 125.05 | 908.69 | 226.22 | 987.51 |
| TDLib 1.8.71 | — | — | — | — |

![Fresh MTProto: first send](34-v2-first-send.png)

[Raw runs](results/mtproto-2.0.0.json.gz) · [Failed attempts](results/mtproto-2.0.0-failures.json) · [Setup](config/2.0.0.md).

## Established MTProto

One newly authenticated connection per batch and 96 validated updates.getState replies, with no priming RPC. All 192 batches completed, with 18,432 verified replies. The table shows median RPC/s. TDLib does not expose an equivalent raw RPC.

| In flight | Fixture delay | GoyGram 2.0.0 | Grammers 0.12.0 | TDLib 1.8.71 |
| --- | --- | --- | --- | --- |
| 1 | 0 ms | 4,031.7 | 5,911.3 | — |
| 5 | 0 ms | 13,285.8 | 13,613.7 | — |
| 20 | 0 ms | 20,107.0 | 18,539.2 | — |
| 48 | 0 ms | 16,111.7 | 17,541.1 | — |
| 1 | 20 ms | 47.5 | 47.6 | — |
| 5 | 20 ms | 230.7 | 221.9 | — |
| 20 | 20 ms | 903.8 | 752.7 | — |
| 48 | 20 ms | 2,030.3 | 1,450.5 | — |

At 20 ms, the paired throughput advantage was **1.20×** with 20 requests in flight and **1.43×** with 48 in flight (95% interval 1.40–1.45× at 48). In the no-delay runs Grammers had the higher median at concurrency 1, 5 and 48, but the paired analysis did not establish a winner for those cases.

![Established encrypted batch latency](35-v2-established.png)

[Raw runs](results/established-2.0.0.json.gz) · [Paired analysis](results/established-2.0.0-paired.md).

## Bot API

**1,885 fresh-worker batches, 45,240 verified HTTP requests.** Each setting uses 5 repetitions of 24 requests. The first HTTP request is timed; interpreter startup is not. This is plaintext HTTP on loopback. The [fixture config](config/botapi-2.0.0.json) lists the newer fields some typed SDKs drop.

| SDK | Version | getMe · RPC/s | ASCII send · RPC/s | 50 updates · RPC/s |
| --- | --- | --- | --- | --- |
| GoyGram | 2.0.0 | 1,773 | 1,799 | 1,401 |
| aiogram | 3.34.0 | 2,783 | 1,870 | 484 |
| go-telegram/bot | 1.31.1 | 7,672 | 6,399 | — |
| grammY | 1.48.0 | 942 | 956 | 813 |
| node-telegram-bot-api | 2.5.0 | 400 | 330 | 331 |
| puregram | 3.12.0 | 384 | 417 | 313 |
| pyTelegramBotAPI | 4.38.0 | 3,681 | 3,533 | 1,068 |
| python-telegram-bot | 22.8 | 671 | 587 | 201 |
| Telebot (Go) | 4.0.1 | 6,374 | 6,891 | 1,780 |
| TeleBot (JS) | 1.4.1 | 709 | 704 | — |
| Telegraf | 4.16.3 | 939 | 864 | 799 |
| telegram-bot-api | 5.5.1 | 6,843 | 6,884 | 2,692 |
| telepot | 12.7 | 3,187 | 2,600 | 2,131 |
| tgbot | 0.49.0 | 12,148 | 12,383 | 2,107 |
| TDLib | 1.8.71 | — | — | — |

tgbot had the highest observed ASCII-send median (12,383 RPC/s). GoyGram measured 1,799 RPC/s. These are descriptive medians, not statistical win claims. TDLib is an MTProto client, not an HTTP Bot API SDK.

![Bot API ASCII send latency](36-v2-bot-api.png)

[All 29 workload settings and raw samples](results/botapi-2.0.0.json.gz).

## HTML

Only matching text and UTF-16 entities are included. TDLib calls its public td_execute JSON interface, while some peers return native Python or Rust objects.

| SDK | Plain ASCII · µs | Bold & italic · µs | Dense markup · µs |
| --- | --- | --- | --- |
| GoyGram 2.0.0 | 0.093 | 0.764 | 2.073 |
| Ferogram parsers 0.6.8 | 0.326 | 0.844 | — |
| mtcute HTML 0.32.8 | 0.641 | 3.605 | 6.046 |
| TDLib 1.8.71 | 1.060 | 1.869 | 3.988 |
| Teleproto 1.236.0 | 0.244 | 3.121 | 6.759 |
| Telethon 1.46.0 | 3.865 | 15.014 | 50.272 |

![Dense Telegram HTML with equivalent outputs](37-v2-html.png)

[Raw timings](results/html-2.0.0.json) · [Non-equivalent outputs](results/html-2.0.0-mismatches.json).

## TL, cryptography and imports

- **TL codec:** [verified byte and object comparisons](results/tl-2.0.0.json). TDLib does not expose a public raw TL codec.
- **AES-GCM:** [fresh and reused context results](results/gcm-2.0.0.json). This is a vault primitive, not a TDLib API operation.
- **AES-IGE:** [equal-ciphertext samples](results/ige-2.0.0.json). WTelegramClient creates a cipher context per call. TDLib does not expose this operation in tdjson.
- **Imports and memory:** [fresh process probes](results/imports-2.0.0.json). An import does not start a client. TDLib's database and authorization startup is not an equivalent measurement.

## Reproduce

[2.0.0 setup and commands](config/2.0.0.md) · [Paired statistics](stand/STATS.md). The tests ran on AMD EPYC 9V74, Linux 6.18.64, CPython 3.13.18 and Rust 1.100.1. The host is shared; runtime scheduling and contention are not fully controlled. SHA-256 of the tested local wheel: 997a412dd241c80aabd62c6534f9c369af40fec5f08eb5f8c7dba7925b7d7529.

Earlier results stay tied to their original releases. See the [0.8.37 report](https://github.com/GoyGram/GoyGram/blob/fb429b2e9ef6069b9e8d54890cecc24859967a8d/benchmarks/README.md), [other historical measurements](HISTORICAL.md), and [schema methodology](mtproto/cold/SCHEMA.md).
