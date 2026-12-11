package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"sort"
	"time"

	"github.com/i-execute/GTG/core"
)

var sink []byte

func main() {
	var key, iv [32]byte
	for i := range key {
		key[i] = byte(i)
		iv[i] = byte(i + 32)
	}
	cipher, err := core.NewIGE(key[:])
	if err != nil {
		panic(err)
	}
	defer cipher.Destroy()
	var rows []map[string]any
	for _, n := range []int{256, 4096, 65536} {
		src := make([]byte, n)
		for i := range src {
			src[i] = byte(i % 256)
		}
		encoded := make([]byte, n)
		if err := cipher.Encrypt(encoded, src, iv[:]); err != nil {
			panic(err)
		}
		check := make([]byte, n)
		if err := cipher.Decrypt(check, encoded, iv[:]); err != nil || !bytes.Equal(src, check) {
			panic("round-trip mismatch")
		}
		digest := sha256.Sum256(encoded)
		for _, decrypt := range []bool{false, true} {
			op, fun, input := "encrypt", cipher.Encrypt, src
			if decrypt {
				op, fun, input = "decrypt", cipher.Decrypt, encoded
			}
			const iterations = 2000
			samples := make([]float64, 0, 7)
			for r := 0; r < 7; r++ {
				start := time.Now()
				for i := 0; i < iterations; i++ {
					dst := make([]byte, n)
					if err := fun(dst, input, iv[:]); err != nil {
						panic(err)
					}
					sink = dst
				}
				samples = append(samples, float64(time.Since(start).Nanoseconds())/iterations)
			}
			sorted := append([]float64(nil), samples...)
			sort.Float64s(sorted)
			rows = append(rows, map[string]any{"implementation": "GTG / reused key", "language": "Go", "version": "a425eaf57", "operation": op, "bytes": n, "iterations": iterations, "ciphertext_sha256": hex.EncodeToString(digest[:]), "ns_per_op": samples, "median_ns": sorted[3]})
		}
	}
	if json.NewEncoder(os.Stdout).Encode(rows) != nil {
		panic("write failed")
	}
}
