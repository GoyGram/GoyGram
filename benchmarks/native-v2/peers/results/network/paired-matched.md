# Established plain TCP Intermediate: matched transport comparison

7 process batches per worker and workload, 378/378 valid. Each worker validated the same
bidirectional payload bytes on a shared loopback fixture. Worker and fixture CPUs 5,7. The
peer rows measure the codecs plus the thin Tokio driver. All numbers are descriptive medians.

| Workload | MiB/s GoyGram | Telegram codec | Grammers codec | p95 µs GoyGram | Telegram codec | Grammers codec |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| tcp-echo-256b-c8 | 43.760 | 77.782 | 71.359 | 161.764 | 89.940 | 70.116 |
| tcp-echo-256b-20ms-four-links-c8 | 0.726 | 0.729 | 0.731 | 21631.795 | 21482.806 | 21430.843 |
| tcp-upload-256k-c8 | 2513.565 | 2198.240 | 2890.949 | 1370.015 | 1303.404 | 960.027 |
| tcp-echo-1m-c1 | 2648.717 | 2507.594 | 2377.270 | 2074.366 | 1565.224 | 1745.821 |
| tcp-echo-256b-20ms-c8 | 0.184 | 0.184 | 0.184 | 21460.804 | 21447.158 | 21377.952 |
| tcp-echo-32b-c1 | 2.377 | 2.199 | 2.671 | 41.863 | 36.734 | 35.268 |
| tcp-echo-64k-four-links-c8 | 2118.602 | 3374.756 | 3355.194 | 3373.965 | 1906.723 | 1482.895 |
| tcp-echo-64k-c1 | 1476.931 | 2195.848 | 2179.768 | 118.489 | 85.428 | 74.312 |
| tcp-echo-4k-c1 | 247.051 | 317.349 | 297.098 | 59.590 | 39.214 | 39.761 |
| tcp-echo-256b-c1 | 17.816 | 18.023 | 23.381 | 39.589 | 35.568 | 31.467 |
| tcp-download-256k-c8 | 2164.862 | 2314.662 | 2481.037 | 1509.244 | 1108.630 | 1465.914 |
| tcp-echo-256b-four-links-c8 | 79.153 | 101.028 | 99.336 | 211.379 | 186.105 | 160.101 |
| tcp-echo-256b-5ms-c1 | 0.079 | 0.078 | 0.079 | 6265.112 | 6334.512 | 6252.226 |
| tcp-echo-64k-c8 | 2588.618 | 3112.315 | 3721.694 | 625.683 | 511.270 | 369.106 |
| tcp-echo-256b-20ms-c1 | 0.023 | 0.023 | 0.023 | 21402.489 | 21772.306 | 21335.839 |
| tcp-echo-256b-20ms-c32 | 0.731 | 0.732 | 0.732 | 21359.375 | 21349.060 | 21348.383 |
| tcp-echo-64k-c32 | 2144.864 | 2313.395 | 2797.526 | 2445.255 | 2292.625 | 1387.741 |
| tcp-echo-256b-c32 | 84.139 | 94.003 | 93.240 | 172.270 | 165.309 | 137.327 |
