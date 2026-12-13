package main

import (
	"bytes"
	"crypto/rand"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/pion/rtp"
	"github.com/pion/rtp/codecs"
	"github.com/pion/srtp/v3"
)

type frame struct {
	codec string
	data  []byte
}

type testCase struct {
	first, second frame
	duplex        bool
}

type endpoint struct {
	conn        *net.UDPConn
	encrypt     *srtp.Context
	decrypt     *srtp.Context
	sequence    uint16
	ssrc        uint32
	remote      *endpoint
	sendPayload rtp.Payloader
	readPayload rtp.Depacketizer
	datagram    [1500]byte
}

type result struct {
	ElapsedNS  int64            `json:"elapsed_ns"`
	Operations int              `json:"operations"`
	Metrics    map[string]int64 `json:"metrics"`
}

func must[T any](value T, err error) T {
	if err != nil {
		panic(err)
	}
	return value
}

func check(condition bool, message string) {
	if !condition {
		panic(message)
	}
}

func pattern(header []byte, size, multiplier, modulus int) []byte {
	body := make([]byte, len(header)+size)
	copy(body, header)
	for i := 0; i < size; i++ {
		body[len(header)+i] = byte((i * multiplier) % modulus)
	}
	return body
}

func scenarios() map[string]testCase {
	frames := map[string]frame{
		"opus-51b":    {"opus", pattern([]byte{0xf8, 0xff, 0xfe}, 48, 1, 256)},
		"opus-251b":   {"opus", pattern([]byte{0xf8}, 250, 1, 256)},
		"h264-4205b":  {"h264", pattern([]byte{0, 0, 0, 1, 0x65}, 4200, 1, 251)},
		"h264-32005b": {"h264", pattern([]byte{0, 0, 0, 1, 0x65}, 32000, 1, 251)},
		"vp8-3601b":   {"vp8", pattern([]byte{0x10}, 3600, 7, 251)},
		"vp9-3601b":   {"vp9", pattern([]byte{0x82}, 3600, 11, 251)},
	}
	cases := make(map[string]testCase)
	for key, item := range frames {
		for _, prefix := range []string{"call-p2p-", "call-group-srtp-"} {
			for _, suffix := range []string{"", "-delivery"} {
				cases[prefix+key+suffix] = testCase{first: item}
			}
		}
	}
	for name, keys := range map[string][2]string{
		"opus":  {"opus-251b", "opus-51b"},
		"h264":  {"h264-4205b", "h264-32005b"},
		"mixed": {"opus-251b", "h264-4205b"},
	} {
		cases["call-p2p-duplex-"+name+"-delivery"] = testCase{
			first: frames[keys[0]], second: frames[keys[1]], duplex: true,
		}
	}
	return cases
}

func codecPair(name string) (rtp.Payloader, rtp.Depacketizer) {
	switch name {
	case "opus":
		return &codecs.OpusPayloader{}, &codecs.OpusPacket{}
	case "h264":
		return &codecs.H264Payloader{}, &codecs.H264Packet{}
	case "vp8":
		return &codecs.VP8Payloader{}, &codecs.VP8Packet{}
	case "vp9":
		return &codecs.VP9Payloader{FlexibleMode: true}, &codecs.VP9Packet{}
	default:
		panic("unknown media codec")
	}
}

func connect() (*endpoint, *endpoint) {
	addr := &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)}
	left := &endpoint{conn: must(net.ListenUDP("udp4", addr)), ssrc: 101}
	right := &endpoint{conn: must(net.ListenUDP("udp4", addr)), ssrc: 202}
	left.remote, right.remote = right, left
	for _, source := range []*endpoint{left, right} {
		var material [28]byte
		must(rand.Read(material[:]))
		source.encrypt = must(srtp.CreateContext(material[:16], material[16:], srtp.ProtectionProfileAeadAes128Gcm))
		source.remote.decrypt = must(srtp.CreateContext(material[:16], material[16:], srtp.ProtectionProfileAeadAes128Gcm, srtp.SRTPReplayProtection(64)))
	}
	if err := left.conn.SetDeadline(time.Now().Add(time.Minute)); err != nil {
		panic(err)
	}
	if err := right.conn.SetDeadline(time.Now().Add(time.Minute)); err != nil {
		panic(err)
	}
	return left, right
}

func payloadType(codec string) uint8 {
	switch codec {
	case "opus":
		return 111
	case "h264":
		return 102
	case "vp8":
		return 96
	case "vp9":
		return 98
	default:
		panic("unknown payload type")
	}
}

func (e *endpoint) send(item frame, timestamp uint32) int {
	fragments := e.sendPayload.Payload(1180-12, item.data)
	check(len(fragments) != 0, "Pion produced no fragments")
	for i, fragment := range fragments {
		e.sequence++
		packet := rtp.Packet{
			Header: rtp.Header{
				Version: 2, Marker: i == len(fragments)-1, PayloadType: payloadType(item.codec),
				SequenceNumber: e.sequence, Timestamp: timestamp, SSRC: e.ssrc,
			},
			Payload: fragment,
		}
		plain := must(packet.Marshal())
		wire := must(e.encrypt.EncryptRTP(nil, plain, nil))
		check(!bytes.Equal(plain, wire), "RTP is not protected")
		check(must(e.conn.WriteToUDP(wire, e.remote.conn.LocalAddr().(*net.UDPAddr))) == len(wire), "short UDP write")
	}
	return len(fragments)
}

func (e *endpoint) receive(item frame, timestamp uint32) {
	body := make([]byte, 0, len(item.data))
	peer := e.remote.conn.LocalAddr().(*net.UDPAddr)
	for {
		n, from, err := e.conn.ReadFromUDP(e.datagram[:])
		if err != nil {
			panic(err)
		}
		check(from.Port == peer.Port && from.IP.Equal(peer.IP), "wrong UDP endpoint")
		plain := must(e.decrypt.DecryptRTP(nil, e.datagram[:n], nil))
		var pkt rtp.Packet
		if err := pkt.Unmarshal(plain); err != nil {
			panic(err)
		}
		check(pkt.Timestamp == timestamp && pkt.SSRC == e.remote.ssrc && pkt.PayloadType == payloadType(item.codec), "RTP metadata mismatch")
		body = append(body, must(e.readPayload.Unmarshal(pkt.Payload))...)
		if pkt.Marker {
			break
		}
		check(len(body) <= len(item.data), "oversized RTP frame")
	}
	check(bytes.Equal(body, item.data), "reassembled payload mismatch")
}

func timestamp(codec string, index int) uint32 {
	if codec == "opus" {
		return uint32(index) * 960
	}
	return uint32(index) * 3000
}

func percentile(values []int64, p int) int64 {
	values = append([]int64(nil), values...)
	sort.Slice(values, func(i, j int) bool { return values[i] < values[j] })
	return values[(len(values)*p+99)/100-1]
}

func run(test testCase, n int, delivery bool) result {
	left, right := connect()
	defer left.conn.Close()
	defer right.conn.Close()
	left.sendPayload, right.readPayload = codecPair(test.first.codec)
	if test.duplex {
		right.sendPayload, left.readPayload = codecPair(test.second.codec)
	}
	latencies := make([]int64, 0, n)
	packets := 0
	start := time.Now()
	for i := 1; i <= n; i++ {
		tsLeft := timestamp(test.first.codec, i)
		sentLeft := time.Now()
		packets += left.send(test.first, tsLeft)
		if test.duplex {
			tsRight := timestamp(test.second.codec, i) + 10
			sentRight := time.Now()
			packets += right.send(test.second, tsRight)
			right.receive(test.first, tsLeft)
			leftDelay := time.Since(sentLeft)
			left.receive(test.second, tsRight)
			latencies = append(latencies, max(leftDelay, time.Since(sentRight)).Nanoseconds())
		} else {
			right.receive(test.first, tsLeft)
			if delivery {
				latencies = append(latencies, time.Since(sentLeft).Nanoseconds())
			}
		}
	}
	elapsed := time.Since(start).Nanoseconds()
	metrics := map[string]int64{
		"verified_bytes":   int64(n) * int64(len(test.first.data)+len(test.second.data)),
		"sent_rtp_packets": int64(packets),
	}
	if delivery {
		variation := make([]int64, 0, n)
		for i := 1; i < n; i++ {
			delta := latencies[i] - latencies[i-1]
			variation = append(variation, max(delta, -delta))
		}
		if len(variation) == 0 {
			variation = append(variation, 0)
		}
		metrics["verified_frames"] = int64(n)
		if test.duplex {
			metrics["verified_frames"] *= 2
		}
		metrics["undelivered_frames"] = 0
		metrics["delivery_p50_ns"] = percentile(latencies, 50)
		metrics["delivery_p95_ns"] = percentile(latencies, 95)
		metrics["delivery_p99_ns"] = percentile(latencies, 99)
		metrics["delivery_delta_p95_ns"] = percentile(variation, 95)
	} else {
		metrics["frames"] = int64(n)
	}
	return result{ElapsedNS: elapsed, Operations: n, Metrics: metrics}
}

func main() {
	cases := scenarios()
	if len(os.Args) == 2 && os.Args[1] == "LIST" {
		keys := make([]string, 0, len(cases))
		for key := range cases {
			keys = append(keys, key)
		}
		sort.Strings(keys)
		json.NewEncoder(os.Stdout).Encode(keys)
		return
	}
	if len(os.Args) != 3 {
		fmt.Fprintln(os.Stderr, "usage: pion-media LIST | pion-media CASE ITERATIONS")
		os.Exit(2)
	}
	test, ok := cases[os.Args[1]]
	check(ok, "unknown benchmark case")
	n := must(strconv.Atoi(os.Args[2]))
	check(n > 0, "iterations must be positive")
	if err := json.NewEncoder(os.Stdout).Encode(run(test, n, strings.HasSuffix(os.Args[1], "-delivery"))); err != nil {
		panic(err)
	}
}
