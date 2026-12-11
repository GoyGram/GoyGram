package main

import (
	"bytes"
	"crypto/aes"
	"crypto/cipher"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"os"
	"strconv"
	"strings"
	"time"
)

var key [32]byte

func setup() cipher.AEAD {
	block, err := aes.NewCipher(key[:])
	if err != nil {
		panic(err)
	}
	aead, err := cipher.NewGCM(block)
	if err != nil {
		panic(err)
	}
	return aead
}
func env(name string, fallback int) int {
	raw, ok := os.LookupEnv(name)
	if !ok {
		return fallback
	}
	n, err := strconv.Atoi(raw)
	if err != nil || n <= 0 {
		panic("invalid " + name)
	}
	return n
}

type result struct {
	Implementation string    `json:"implementation"`
	Mode           string    `json:"mode"`
	Operation      string    `json:"operation"`
	Bytes          int       `json:"bytes"`
	Iterations     int       `json:"iterations"`
	Samples        []float64 `json:"ns_per_op"`
}

func main() {
	var nonce [12]byte
	zero := make([]byte, 16)
	aead := setup()
	got := aead.Seal(nil, nonce[:], zero, nil)
	want := "cea7403d4d606b6e074ec5d3baf39d18d0d1c8a799996bf0265b98b5d48ab919"
	plain, err := aead.Open(nil, nonce[:], got, nil)
	if hex.EncodeToString(got) != want || err != nil || !bytes.Equal(plain, zero) {
		panic("AES-GCM known-answer check")
	}
	got[len(got)-1] ^= 1
	if _, err = aead.Open(nil, nonce[:], got, nil); err == nil {
		panic("AES-GCM accepted invalid tag")
	}
	sizes := os.Getenv("BENCH_BYTES")
	if sizes == "" {
		sizes = "256,4096,65536"
	}
	samples := env("BENCH_SAMPLES", 5)
	results := []result{}
	var sequence uint32 = 1
	var sink byte
	for _, str := range strings.Split(sizes, ",") {
		size, err := strconv.Atoi(str)
		if err != nil || size <= 0 {
			panic("invalid BENCH_BYTES")
		}
		input := bytes.Repeat([]byte{0x42}, size)
		binary.BigEndian.PutUint32(nonce[8:], 0)
		encrypted := aead.Seal(nil, nonce[:], input, nil)
		baseline := 1048576 / size
		if baseline < 32 {
			baseline = 32
		}
		iterations := env("BENCH_ITERS", baseline)
		for _, mode := range []string{"fresh", "reused"} {
			fresh := mode == "fresh"
			for _, operation := range []string{"encrypt", "decrypt"} {
				encrypt := operation == "encrypt"
				run := func(n int) {
					for i := 0; i < n; i++ {
						ctx := aead
						if fresh {
							ctx = setup()
						}
						var out []byte
						if encrypt {
							binary.BigEndian.PutUint32(nonce[8:], sequence)
							sequence++
							out = ctx.Seal(nil, nonce[:], input, nil)
						} else {
							binary.BigEndian.PutUint32(nonce[8:], 0)
							out, err = ctx.Open(nil, nonce[:], encrypted, nil)
							if err != nil {
								panic(err)
							}
						}
						sink ^= out[0]
					}
				}
				warm := iterations
				if warm > 100 {
					warm = 100
				}
				run(warm)
				row := result{"go_std", mode, operation, size, iterations, nil}
				for s := 0; s < samples; s++ {
					start := time.Now()
					run(iterations)
					row.Samples = append(row.Samples, float64(time.Since(start).Nanoseconds())/float64(iterations))
				}
				results = append(results, row)
			}
		}
	}
	if err := json.NewEncoder(os.Stdout).Encode(map[string]any{"results": results, "sink": sink}); err != nil {
		panic(err)
	}
}
