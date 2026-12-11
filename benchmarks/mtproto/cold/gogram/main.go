package main

import (
	"context"
	"crypto/rand"
	"crypto/rsa"
	"crypto/sha3"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math/big"
	"net"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/amarnathcjd/gogram"
	"github.com/amarnathcjd/gogram/telegram"
)

type endpoint struct {
	Address  string `json:"address"`
	Modulus  string `json:"modulus"`
	Exponent string `json:"exponent"`
}
type sample struct {
	Handshake int64 `json:"handshake_ns"`
	Ready     int64 `json:"ready_ns"`
	Calls     int   `json:"calls"`
}

func payload(seed byte, n int) []byte {
	h := sha3.NewSHAKE256()
	_, _ = h.Write([]byte{seed})
	b := make([]byte, n)
	_, _ = h.Read(b)
	return b
}
func bench(ep endpoint, mode string) (sample, error) {
	var out sample
	host, _, err := net.SplitHostPort(ep.Address)
	if err != nil || (host != "127.0.0.1" && host != "::1") {
		return out, errors.New("fixture must be loopback")
	}
	mod, ok := new(big.Int).SetString(ep.Modulus, 16)
	if !ok || mod.BitLen() != 2048 {
		return out, errors.New("bad modulus")
	}
	exponent, err := strconv.ParseUint(ep.Exponent, 16, 32)
	if err != nil || exponent != 65537 {
		return out, errors.New("bad exponent")
	}
	var buf [8]byte
	if _, err := rand.Read(buf[:]); err != nil {
		return out, err
	}
	fileID := int64(binary.LittleEndian.Uint64(buf[:])&((1<<62)-1)) + 124
	part := payload(0, 32768)
	var blocks [8][]byte
	for i := range blocks {
		blocks[i] = payload(byte(i), 131072)
	}
	m, err := gogram.NewMTProto(gogram.Config{ServerHost: ep.Address, DataCenter: 2, CustomHost: true, Mode: "modeIntermediate",
		MemorySession: true, AppID: 1, MaxReconnectAttempts: 1, Timeout: 12, ReqTimeout: 12, PublicKey: &rsa.PublicKey{N: mod, E: int(exponent)}})
	if err != nil {
		return out, err
	}
	if os.Getenv("BENCH_LOG") == "1" {
		m.Logger.SetOutput(os.Stderr).SetLevel(1)
	} else {
		m.Logger.SetOutput(io.Discard)
	}
	defer m.Terminate()
	if len(m.GetAuthKey()) != 0 {
		return out, errors.New("unexpected existing auth key")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	state := func() error {
		r, err := m.MakeRequestCtx(ctx, &telegram.UpdatesGetStateParams{})
		if err != nil {
			return err
		}
		v, ok := r.(*telegram.UpdatesState)
		if !ok || v.Pts != 12 || v.Qts != 4 || v.Date != 1797000000 || v.Seq != 5 || v.UnreadCount != 0 {
			return fmt.Errorf("bad state: %T %v", r, r)
		}
		return nil
	}
	send := func(i int) error {
		r, err := m.MakeRequestCtx(ctx, &telegram.MessagesSendMessageParams{Peer: &telegram.InputPeerSelf{}, Message: strings.Repeat("telegram loopback ", 8), RandomID: int64(i)})
		if err != nil {
			return err
		}
		v, ok := r.(*telegram.UpdateShortSentMessage)
		if !ok || v.ID != int32(i) {
			return fmt.Errorf("bad sent reply: %T %v", r, r)
		}
		return nil
	}
	upload := func(id int64, i int, data []byte) error {
		r, err := m.MakeRequestCtx(ctx, &telegram.UploadSaveFilePartParams{FileID: id, FilePart: int32(i), Bytes: data})
		if err != nil {
			return err
		}
		if v, ok := r.(bool); !ok || !v {
			return fmt.Errorf("bad upload reply: %T %v", r, r)
		}
		return nil
	}
	wave := func(fn []func() error) error {
		var wg sync.WaitGroup
		errs := make([]error, len(fn))
		for i, f := range fn {
			wg.Go(func() { errs[i] = f() })
		}
		wg.Wait()
		for _, err := range errs {
			if err != nil {
				return err
			}
		}
		return nil
	}
	started := time.Now()
	if err := m.CreateConnection(false); err != nil {
		return out, fmt.Errorf("fresh exchange: %w", err)
	}
	out.Handshake = time.Since(started).Nanoseconds()
	if len(m.GetAuthKey()) != 256 {
		return out, errors.New("no new auth key")
	}
	switch mode {
	case "state":
		out.Calls = 1
		err = state()
	case "send":
		out.Calls = 1
		err = send(1)
	case "upload":
		out.Calls = 1
		err = upload(123, 0, part)
	case "dialog":
		out.Calls = 2
		err = state()
		if err == nil {
			err = send(1)
		}
	case "batch":
		out.Calls = 5
		tasks := []func() error{state}
		for i := 1; i <= 4; i++ {
			tasks = append(tasks, func() error { return send(i) })
		}
		err = wave(tasks)
	case "file":
		out.Calls = 8
		for offset := 0; offset < 8; offset += 4 {
			var tasks []func() error
			for i := offset; i < offset+4; i++ {
				tasks = append(tasks, func() error { return upload(fileID, i, blocks[i]) })
			}
			if err = wave(tasks); err != nil {
				break
			}
		}
	default:
		return out, errors.New("unsupported workload")
	}
	if err != nil {
		return out, fmt.Errorf("%s: %w", mode, err)
	}
	out.Ready = time.Since(started).Nanoseconds()
	return out, nil
}
func main() {
	if len(os.Args) != 4 {
		panic("usage: gogram platform_endpoint_json state|send|upload|dialog|batch|file count")
	}
	var ep endpoint
	if err := json.Unmarshal([]byte(os.Args[1]), &ep); err != nil {
		panic(err)
	}
	n, err := strconv.Atoi(os.Args[3])
	if err != nil || n < 1 {
		panic("invalid count")
	}
	out := make([]sample, 0, n)
	for i := 0; i < n; i++ {
		s, err := bench(ep, os.Args[2])
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		out = append(out, s)
	}
	if err := json.NewEncoder(os.Stdout).Encode(out); err != nil {
		panic(err)
	}
}
