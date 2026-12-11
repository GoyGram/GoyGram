package main

import (
	"bufio"
	"bytes"
	"crypto/aes"
	"crypto/cipher"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"os"
	"time"
)

type Request struct {
	Size       int    `json:"size"`
	Iterations int    `json:"iterations"`
	Op         string `json:"op"`
	Mode       string `json:"mode"`
	Key        string `json:"key"`
	Ciphertext string `json:"ciphertext"`
	Expected   string `json:"expected"`
}

func setup(key []byte) cipher.AEAD {
	b, err := aes.NewCipher(key)
	if err != nil {
		panic(err)
	}
	g, err := cipher.NewGCM(b)
	if err != nil {
		panic(err)
	}
	return g
}

func trial(r Request) float64 {
	key, err := hex.DecodeString(r.Key)
	if err != nil {
		panic(err)
	}
	ct, err := hex.DecodeString(r.Ciphertext)
	if err != nil {
		panic(err)
	}
	msg := bytes.Repeat([]byte{0x42}, r.Size)
	aad := []byte("fixture:AES-256-GCM")
	nonces := make([][12]byte, r.Iterations)
	for i := range nonces {
		binary.BigEndian.PutUint64(nonces[i][4:], uint64(i)+1)
	}
	var zero [12]byte
	var owner cipher.AEAD
	fresh := r.Mode == "fresh"
	if !fresh {
		owner = setup(key)
	}
	encrypt := r.Op == "encrypt"
	var out []byte
	start := time.Now()
	for i := range r.Iterations {
		c := owner
		if fresh {
			c = setup(key)
		}
		if encrypt {
			out = c.Seal(nil, nonces[i][:], msg, aad)
		} else {
			out, err = c.Open(nil, zero[:], ct, aad)
			if err != nil {
				panic(err)
			}
		}
	}
	dt := time.Since(start).Nanoseconds()
	sum := sha256.Sum256(out)
	if hex.EncodeToString(sum[:]) != r.Expected {
		panic("fixture output mismatch")
	}
	return float64(dt) / float64(r.Iterations)
}

func main() {
	s := bufio.NewScanner(os.Stdin)
	s.Buffer(make([]byte, 4096), 1024*1024)
	w := json.NewEncoder(os.Stdout)
	for s.Scan() {
		var r Request
		if err := json.Unmarshal(s.Bytes(), &r); err != nil {
			panic(err)
		}
		if err := w.Encode(trial(r)); err != nil {
			panic(err)
		}
	}
	if err := s.Err(); err != nil {
		panic(err)
	}
}
