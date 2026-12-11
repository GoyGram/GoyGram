package main

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/sha3"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/i-execute/GTG/core"
	"github.com/i-execute/GTG/internal/bootstrap"
	"github.com/i-execute/GTG/schema"
	"github.com/i-execute/GTG/tl"
)

type endpoint struct {
	Address     string `json:"address"`
	Fingerprint uint64 `json:"fingerprint"`
	Modulus     string `json:"modulus"`
	Exponent    string `json:"exponent"`
}

var payload = fixtureBytes(0, 32<<10)
var fileBlocks = makeFileBlocks()
var fileHashes = makeFileHashes()
var fileMasks sync.Map
var message = strings.Repeat("telegram loopback ", 8)
var state = tl.Dynamic{Name: "updates.state", Fields: map[string]any{
	"pts": int32(12), "qts": int32(4), "date": int32(1797000000), "seq": int32(5), "unread_count": int32(0),
}}

func fixtureBytes(seed byte, size int) []byte {
	shake := sha3.NewSHAKE256()
	_, err := shake.Write([]byte{seed})
	check(err)
	out := make([]byte, size)
	_, err = shake.Read(out)
	check(err)
	return out
}

func makeFileBlocks() [8][]byte {
	var out [8][]byte
	for i := range out {
		out[i] = fixtureBytes(byte(i), 128<<10)
	}
	return out
}

func makeFileHashes() [8][32]byte {
	var out [8][32]byte
	for i := range out {
		out[i] = sha256.Sum256(fileBlocks[i])
	}
	return out
}

type fileProgress struct {
	mu   sync.Mutex
	mask uint8
}

func recordFilePart(id int64, index int32, data []byte) bool {
	if id <= 123 || index < 0 || index >= 8 || len(data) != 128<<10 || sha256.Sum256(data) != fileHashes[index] {
		return false
	}
	value, _ := fileMasks.LoadOrStore(id, new(fileProgress))
	f := value.(*fileProgress)
	f.mu.Lock()
	defer f.mu.Unlock()
	bit := uint8(1) << index
	if f.mask&bit != 0 {
		return false
	}
	f.mask |= bit
	if f.mask == 255 {
		fileMasks.Delete(id)
	}
	return true
}

func check(err error) {
	if err != nil {
		panic(err)
	}
}

func handler(r tl.Dynamic) ([]byte, error) {
	switch r.Name {
	case "updates.getState":
		return schema.Builtin().Encode(state)
	case "messages.sendMessage":
		peer, pOK := r.Fields["peer"].(tl.Dynamic)
		id, idOK := r.Fields["random_id"].(int64)
		if !pOK || peer.Name != "inputPeerSelf" || !idOK || id < 1 || id > 4 || r.Fields["message"] != message {
			break
		}
		return schema.Builtin().Encode(tl.Dynamic{Name: "updateShortSentMessage", Fields: map[string]any{"id": int32(id), "pts": int32(id), "pts_count": int32(1), "date": int32(1797000000), "out": true}})
	case "upload.saveFilePart":
		data, ok := r.Fields["bytes"].([]byte)
		id, idOK := r.Fields["file_id"].(int64)
		index, indexOK := r.Fields["file_part"].(int32)
		if !ok || !idOK || !indexOK {
			break
		}
		if id == 123 {
			if index != 0 || !bytes.Equal(data, payload) {
				break
			}
		} else if !recordFilePart(id, index, data) {
			break
		}
		return []byte{0xb5, 0x75, 0x72, 0x99}, nil
	}
	err := fmt.Errorf("unexpected or invalid mock request: %s", r.Name)
	fmt.Fprintln(os.Stderr, err)
	return nil, err
}

func serve(delay time.Duration) {
	_ = schema.Builtin()
	s, err := bootstrap.StartFake(bootstrap.FakeConfig{Handshake: true, ReplyDelay: delay, ConcurrentHandlers: true, Handler: handler})
	check(err)
	defer s.Close()
	pub, fp := s.PublicKey()
	check(json.NewEncoder(os.Stdout).Encode(endpoint{s.Addr(), fp, hex.EncodeToString(pub.Modulus), hex.EncodeToString(pub.Exponent)}))
	var line string
	for {
		_, err := fmt.Scanln(&line)
		if err != nil || line == "stop" {
			return
		}
		if line == "stats" {
			fmt.Println(s.Requests.Load())
		}
	}
}

type call struct {
	method string
	i      int
}
type sample struct {
	Handshake int64 `json:"handshake_ns"`
	Ready     int64 `json:"ready_ns"`
	Calls     int   `json:"calls"`
}

func callRPC(ctx context.Context, session *bootstrap.EncryptedSession, q call, fileID int64) error {
	reg := schema.Builtin()
	var body []byte
	if q.method == "ping" {
		body = []byte{0xec, 0x77, 0xbe, 0x7a, 1, 0, 0, 0, 0, 0, 0, 0}
	} else {
		req := tl.Dynamic{}
		switch q.method {
		case "state":
			req.Name = "updates.getState"
		case "send":
			req.Name = "messages.sendMessage"
			req.Fields = map[string]any{"peer": tl.Dynamic{Name: "inputPeerSelf"}, "message": message, "random_id": int64(q.i)}
		case "file":
			req.Name = "upload.saveFilePart"
			req.Fields = map[string]any{"file_id": fileID, "file_part": int32(q.i), "bytes": fileBlocks[q.i]}
		case "upload":
			req.Name = "upload.saveFilePart"
			req.Fields = map[string]any{"file_id": int64(123), "file_part": int32(0), "bytes": payload}
		default:
			return fmt.Errorf("unknown RPC profile %s", q.method)
		}
		var e error
		body, e = reg.Encode(req)
		if e != nil {
			return e
		}
	}
	id, messages, err := session.Exchange(ctx, body)
	if err != nil {
		return err
	}
	for _, m := range messages {
		if len(m) < 12 || binary.LittleEndian.Uint64(m[4:12]) != id {
			continue
		}
		if q.method == "ping" && len(m) == 20 && binary.LittleEndian.Uint32(m[:4]) == 0x347773c5 && binary.LittleEndian.Uint64(m[12:20]) == 1 {
			return nil
		}
		if binary.LittleEndian.Uint32(m[:4]) != 0xf35c6d01 {
			continue
		}
		if (q.method == "upload" || q.method == "file") && len(m) == 16 && binary.LittleEndian.Uint32(m[12:]) == 0x997275b5 {
			return nil
		}
		out, _, err := reg.Decode(m[12:])
		if err != nil {
			return err
		}
		switch q.method {
		case "state":
			if out.Name == state.Name {
				valid := true
				for k, v := range state.Fields {
					if out.Fields[k] != v {
						valid = false
					}
				}
				if valid {
					return nil
				}
			}
		case "send":
			if out.Name == "updateShortSentMessage" && out.Fields["id"] == int32(q.i) {
				return nil
			}
		}
	}
	return fmt.Errorf("wrong encrypted %s result: %x", q.method, messages)
}

func bench(ep endpoint, profile string) {
	if !strings.HasPrefix(ep.Address, "127.0.0.1:") {
		panic("expected local fixture")
	}
	modulus, err := hex.DecodeString(ep.Modulus)
	check(err)
	exponent, err := hex.DecodeString(ep.Exponent)
	check(err)
	keys := []core.RSAPublicKey{{Modulus: modulus, Exponent: exponent}}
	_ = schema.Builtin()
	waves := [][]call{{{profile, 1}}}
	var fileID int64
	switch profile {
	case "batch":
		waves = [][]call{{{"state", 1}, {"send", 1}, {"send", 2}, {"send", 3}, {"send", 4}}}
	case "dialog":
		waves = [][]call{{{"state", 1}}, {{"send", 1}}}
	case "file":
		var seed [8]byte
		_, err := rand.Read(seed[:])
		check(err)
		fileID = int64(binary.LittleEndian.Uint64(seed[:])&((1<<62)-1)) + 124
		waves = [][]call{{{"file", 0}, {"file", 1}, {"file", 2}, {"file", 3}}, {{"file", 4}, {"file", 5}, {"file", 6}, {"file", 7}}}
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	start := time.Now()
	auth, err := bootstrap.CreateAuthKeyWithKeys(ctx, ep.Address, bootstrap.Intermediate, false, 2, keys, rand.Reader)
	check(err)
	h := time.Since(start).Nanoseconds()
	if len(auth.AuthKey) != 256 {
		panic("no fresh transport key")
	}
	session, err := bootstrap.DialEncrypted(ctx, auth)
	check(err)
	defer session.Close()
	_, err = session.StartStream(32)
	check(err)
	n := 0
	for _, calls := range waves {
		n += len(calls)
		if len(calls) == 1 {
			check(callRPC(ctx, session, calls[0], fileID))
			continue
		}
		var wg sync.WaitGroup
		errCh := make(chan error, len(calls))
		for _, q := range calls {
			wg.Go(func() { errCh <- callRPC(ctx, session, q, fileID) })
		}
		wg.Wait()
		close(errCh)
		for e := range errCh {
			check(e)
		}
	}
	ready := time.Since(start).Nanoseconds()
	check(json.NewEncoder(os.Stdout).Encode(sample{h, ready, n}))
}

func main() {
	if os.Args[1] == "server" {
		delay := 0
		if len(os.Args) > 2 {
			var err error
			delay, err = strconv.Atoi(os.Args[2])
			check(err)
		}
		if delay < 0 || delay > 1000 {
			panic("bad delay")
		}
		serve(time.Duration(delay) * time.Millisecond)
		return
	}
	var ep endpoint
	check(json.Unmarshal([]byte(os.Args[1]), &ep))
	bench(ep, os.Args[2])
}
