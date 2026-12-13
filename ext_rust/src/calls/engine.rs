use crate::calls::conference::ConferenceState;
use crate::calls::dtls::{is_dtls, DtlsPeer};
use crate::calls::media::{
    split_annex_b_nals, IvfReader, IvfWriter, OggOpusReader, OggOpusWriter, OpusCodec,
};
use crate::calls::rtp::{
    build_rtcp_nack, build_rtcp_pli, depacketize_opus, is_rtcp, is_rtp_or_rtcp, packetize_h264,
    packetize_opus, packetize_vp8, packetize_vp9, parse_rtcp_nack, parse_rtp_header,
    H264Depacketizer, JitterBuffer, RtxBuffer, Vp8Depacketizer, Vp9Depacketizer,
};
use crate::calls::srtp::{
    call_emoji_fingerprint, open_call_signaling, seal_call_signaling, SrtpContext,
};
use crate::calls::stun::{
    build_binding_request, build_binding_response, is_stun, parse_stun, STUN_BINDING_REQUEST,
};
use crate::secret::crypto::{key_fingerprint, sha256_one};
use crate::secret::dh::{dh_accept, dh_compute_shared, dh_generate_keypair, validate_dh_group};
use goygram_net::rtmp::SyncRtmpPublisher;
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use std::collections::HashMap;
use std::fs::File;
use std::io::ErrorKind;
use std::net::{SocketAddr, UdpSocket};
use std::path::PathBuf;
use std::sync::Arc;
use zeroize::Zeroizing;

const PT_OPUS: u8 = 111;
const PT_H264: u8 = 102;
const PT_VP8: u8 = 96;
const PT_VP9: u8 = 98;
const DEFAULT_MTU: usize = 1180;

struct RxStreamState {
    jitter: JitterBuffer,
    h264: H264Depacketizer,
    vp8: Vp8Depacketizer,
    vp9: Vp9Depacketizer,
}

impl RxStreamState {
    fn new() -> Self {
        Self {
            jitter: JitterBuffer::new(),
            h264: H264Depacketizer::new(),
            vp8: Vp8Depacketizer::new(),
            vp9: Vp9Depacketizer::new(),
        }
    }
}

#[pyclass(module = "goygram.ext")]
pub(crate) struct _CallSession {
    socket: Option<UdpSocket>,
    remote: Option<SocketAddr>,
    is_client: bool,
    local_ufrag: String,
    local_pwd: String,
    remote_ufrag: String,
    remote_pwd: String,
    audio_ssrc: u32,
    video_ssrc: u32,
    audio_seq: u16,
    video_seq: u16,
    dtls: DtlsPeer,
    dtls_started: bool,
    srtp_send: Option<SrtpContext>,
    srtp_recv: Option<SrtpContext>,
    conference: Option<ConferenceState>,
    rtx_audio: RtxBuffer,
    rtx_video: RtxBuffer,
    rx_streams: HashMap<u32, RxStreamState>,
    tx_scratch: Vec<u8>,
    rx_scratch: Vec<u8>,
    e2e_scratch: Vec<u8>,
    nack_scratch: Vec<u16>,
    sent_packets: u64,
    recv_packets: u64,
    nacks_answered: u64,
}

impl _CallSession {
    fn send_raw(&mut self, data: &[u8]) -> Result<(), &'static str> {
        let Some(sock) = self.socket.as_ref() else {
            return Err("call session closed");
        };
        let Some(remote) = self.remote else {
            return Err("remote call endpoint not set");
        };
        sock.send_to(data, remote).map_err(|_| "UDP send failed")?;
        Ok(())
    }

    fn activate_srtp_if_ready(&mut self) -> Result<(), &'static str> {
        if self.srtp_send.is_some() {
            return Ok(());
        }
        if let Some(keys) = self.dtls.take_srtp_keys() {
            let (send_k, send_s, recv_k, recv_s) = if self.is_client {
                (
                    &keys.client_key,
                    &keys.client_salt,
                    &keys.server_key,
                    &keys.server_salt,
                )
            } else {
                (
                    &keys.server_key,
                    &keys.server_salt,
                    &keys.client_key,
                    &keys.client_salt,
                )
            };
            self.srtp_send = Some(SrtpContext::new(keys.profile, send_k, send_s)?);
            self.srtp_recv = Some(SrtpContext::new(keys.profile, recv_k, recv_s)?);
        }
        Ok(())
    }

    fn send_rtp_protected(&mut self, is_audio: bool, seq: u16) -> Result<(), &'static str> {
        let srtp = self.srtp_send.as_mut().ok_or("SRTP not established yet")?;
        srtp.protect_rtp_in_place(&mut self.tx_scratch)?;
        if is_audio {
            self.rtx_audio.store(seq, &self.tx_scratch);
        } else {
            self.rtx_video.store(seq, &self.tx_scratch);
        }
        let Some(sock) = self.socket.as_ref() else {
            return Err("call session closed");
        };
        let Some(remote) = self.remote else {
            return Err("remote call endpoint not set");
        };
        sock.send_to(&self.tx_scratch, remote)
            .map_err(|_| "UDP send failed")?;
        self.sent_packets += 1;
        Ok(())
    }

    fn send_rtcp_protected(&mut self, pkt: &mut Vec<u8>) -> Result<(), &'static str> {
        let srtp = self.srtp_send.as_mut().ok_or("SRTP not established yet")?;
        srtp.protect_rtcp_in_place(pkt)?;
        let Some(sock) = self.socket.as_ref() else {
            return Err("call session closed");
        };
        let Some(remote) = self.remote else {
            return Err("remote call endpoint not set");
        };
        sock.send_to(pkt, remote).map_err(|_| "UDP send failed")?;
        Ok(())
    }
}

#[pymethods]
impl _CallSession {
    #[staticmethod]
    #[pyo3(signature = (bind_addr="0.0.0.0:0", remote_addr=None, local_ufrag="", local_pwd="", remote_ufrag="", remote_pwd="", expected_peer_fp=None, audio_ssrc=1, video_ssrc=2))]
    #[allow(clippy::too_many_arguments)]
    fn new_client(
        bind_addr: &str,
        remote_addr: Option<&str>,
        local_ufrag: &str,
        local_pwd: &str,
        remote_ufrag: &str,
        remote_pwd: &str,
        expected_peer_fp: Option<&str>,
        audio_ssrc: u32,
        video_ssrc: u32,
    ) -> PyResult<Self> {
        let sock =
            UdpSocket::bind(bind_addr).map_err(|e| PyRuntimeError::new_err(e.to_string()))?;
        sock.set_nonblocking(true)
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))?;
        let remote = match remote_addr {
            Some(r) => Some(
                r.parse::<SocketAddr>()
                    .map_err(|e| PyValueError::new_err(e.to_string()))?,
            ),
            None => None,
        };
        let dtls = DtlsPeer::new_client(expected_peer_fp).map_err(PyRuntimeError::new_err)?;
        Ok(Self {
            socket: Some(sock),
            remote,
            is_client: true,
            local_ufrag: local_ufrag.to_owned(),
            local_pwd: local_pwd.to_owned(),
            remote_ufrag: remote_ufrag.to_owned(),
            remote_pwd: remote_pwd.to_owned(),
            audio_ssrc,
            video_ssrc,
            audio_seq: 1,
            video_seq: 1,
            dtls,
            dtls_started: false,
            srtp_send: None,
            srtp_recv: None,
            conference: None,
            rtx_audio: RtxBuffer::new(),
            rtx_video: RtxBuffer::new(),
            rx_streams: HashMap::new(),
            tx_scratch: Vec::with_capacity(1500),
            rx_scratch: vec![0u8; 2048],
            e2e_scratch: Vec::new(),
            nack_scratch: Vec::new(),
            sent_packets: 0,
            recv_packets: 0,
            nacks_answered: 0,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (bind_addr="0.0.0.0:0", local_ufrag="", local_pwd="", remote_ufrag="", remote_pwd="", expected_peer_fp=None, audio_ssrc=1, video_ssrc=2))]
    #[allow(clippy::too_many_arguments)]
    fn new_server(
        bind_addr: &str,
        local_ufrag: &str,
        local_pwd: &str,
        remote_ufrag: &str,
        remote_pwd: &str,
        expected_peer_fp: Option<&str>,
        audio_ssrc: u32,
        video_ssrc: u32,
    ) -> PyResult<Self> {
        let sock =
            UdpSocket::bind(bind_addr).map_err(|e| PyRuntimeError::new_err(e.to_string()))?;
        sock.set_nonblocking(true)
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))?;
        let dtls = DtlsPeer::new_server(expected_peer_fp).map_err(PyRuntimeError::new_err)?;
        Ok(Self {
            socket: Some(sock),
            remote: None,
            is_client: false,
            local_ufrag: local_ufrag.to_owned(),
            local_pwd: local_pwd.to_owned(),
            remote_ufrag: remote_ufrag.to_owned(),
            remote_pwd: remote_pwd.to_owned(),
            audio_ssrc,
            video_ssrc,
            audio_seq: 1,
            video_seq: 1,
            dtls,
            dtls_started: false,
            srtp_send: None,
            srtp_recv: None,
            conference: None,
            rtx_audio: RtxBuffer::new(),
            rtx_video: RtxBuffer::new(),
            rx_streams: HashMap::new(),
            tx_scratch: Vec::with_capacity(1500),
            rx_scratch: vec![0u8; 2048],
            e2e_scratch: Vec::new(),
            nack_scratch: Vec::new(),
            sent_packets: 0,
            recv_packets: 0,
            nacks_answered: 0,
        })
    }

    #[cfg(unix)]
    fn fd(&self) -> PyResult<i32> {
        use std::os::unix::io::AsRawFd;
        let sock = self
            .socket
            .as_ref()
            .ok_or_else(|| PyRuntimeError::new_err("call session closed"))?;
        Ok(sock.as_raw_fd())
    }

    #[cfg(not(unix))]
    fn fd(&self) -> PyResult<i32> {
        Ok(-1)
    }

    fn local_addr(&self) -> PyResult<(String, u16)> {
        let sock = self
            .socket
            .as_ref()
            .ok_or_else(|| PyRuntimeError::new_err("call session closed"))?;
        let addr = sock
            .local_addr()
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))?;
        Ok((addr.ip().to_string(), addr.port()))
    }

    fn local_fingerprint(&self) -> String {
        self.dtls.local_fingerprint().to_owned()
    }

    fn peer_fingerprint(&self) -> Option<String> {
        self.dtls.peer_fingerprint().map(str::to_owned)
    }

    fn is_ready(&self) -> bool {
        self.dtls.is_established() && self.srtp_send.is_some() && self.srtp_recv.is_some()
    }

    fn set_remote(&mut self, host: &str, port: u16) -> PyResult<()> {
        let addr: SocketAddr = format!("{host}:{port}")
            .parse()
            .map_err(|e: std::net::AddrParseError| PyValueError::new_err(e.to_string()))?;
        self.remote = Some(addr);
        Ok(())
    }

    fn set_remote_ice(&mut self, remote_ufrag: &str, remote_pwd: &str) {
        self.remote_ufrag = remote_ufrag.to_owned();
        self.remote_pwd = remote_pwd.to_owned();
    }

    fn enable_conference_e2e(&mut self, group_secret: &[u8]) -> PyResult<()> {
        let arr: [u8; 32] = group_secret
            .try_into()
            .map_err(|_| PyValueError::new_err("group_secret must be 32 bytes"))?;
        self.conference = Some(ConferenceState::new(arr));
        Ok(())
    }

    fn apply_chain_block(&mut self, sub_chain_id: i32, block_bytes: &[u8]) -> PyResult<u32> {
        let conf = self
            .conference
            .as_mut()
            .ok_or_else(|| PyRuntimeError::new_err("conference E2E not enabled"))?;
        conf.apply_chain_block(sub_chain_id, block_bytes)
            .map_err(PyValueError::new_err)
    }

    fn start_handshake(&mut self) -> PyResult<usize> {
        let mut count = 0usize;
        if !self.remote_ufrag.is_empty() && !self.local_ufrag.is_empty() && self.remote.is_some() {
            let mut tx = [0u8; 12];
            getrandom::fill(&mut tx).map_err(|_| PyRuntimeError::new_err("rng failed"))?;
            let uname = format!("{}:{}", self.remote_ufrag, self.local_ufrag);
            let pwd = (!self.remote_pwd.is_empty()).then_some(self.remote_pwd.as_str());
            build_binding_request(
                tx,
                Some(&uname),
                pwd,
                0x6e00_ffff,
                self.is_client,
                1,
                self.is_client,
                &mut self.tx_scratch,
            );
            let pkt = self.tx_scratch.clone();
            self.send_raw(&pkt).map_err(PyRuntimeError::new_err)?;
            count += 1;
        }
        if self.is_client && self.remote.is_some() && !self.dtls_started {
            self.dtls_started = true;
            let flights = self.dtls.start().map_err(PyRuntimeError::new_err)?;
            for dg in flights {
                self.send_raw(&dg).map_err(PyRuntimeError::new_err)?;
                count += 1;
            }
        }
        Ok(count)
    }

    fn send_stun_probe(&mut self) -> PyResult<()> {
        let mut tx = [0u8; 12];
        getrandom::fill(&mut tx).map_err(|_| PyRuntimeError::new_err("rng failed"))?;
        let uname = (!self.remote_ufrag.is_empty() && !self.local_ufrag.is_empty())
            .then(|| format!("{}:{}", self.remote_ufrag, self.local_ufrag));
        let pwd = (!self.remote_pwd.is_empty()).then_some(self.remote_pwd.as_str());
        build_binding_request(
            tx,
            uname.as_deref(),
            pwd,
            0x6e00_ffff,
            self.is_client,
            1,
            self.is_client,
            &mut self.tx_scratch,
        );
        let pkt = self.tx_scratch.clone();
        self.send_raw(&pkt).map_err(PyRuntimeError::new_err)
    }

    #[pyo3(signature = (frame, timestamp, marker=false))]
    fn send_opus(&mut self, frame: &[u8], timestamp: u32, marker: bool) -> PyResult<u16> {
        let payload = if let Some(conf) = self.conference.as_mut() {
            conf.seal_frame(u64::from(self.audio_ssrc), frame, &mut self.e2e_scratch)
                .map_err(PyRuntimeError::new_err)?;
            self.e2e_scratch.as_slice()
        } else {
            frame
        };
        let seq_used = self.audio_seq;
        packetize_opus(
            payload,
            PT_OPUS,
            marker,
            &mut self.audio_seq,
            timestamp,
            self.audio_ssrc,
            &mut self.tx_scratch,
        );
        self.send_rtp_protected(true, seq_used)
            .map_err(PyRuntimeError::new_err)?;
        Ok(seq_used)
    }

    fn send_h264(&mut self, annex_b: &[u8], timestamp: u32) -> PyResult<usize> {
        let nals = split_annex_b_nals(annex_b);
        if nals.is_empty() {
            return Ok(0);
        }
        let mut pkts = Vec::new();
        let start_seq = self.video_seq;
        packetize_h264(
            &nals,
            DEFAULT_MTU,
            PT_H264,
            &mut self.video_seq,
            timestamp,
            self.video_ssrc,
            &mut pkts,
        );
        let count = pkts.len();
        for (i, pkt) in pkts.into_iter().enumerate() {
            self.tx_scratch = pkt;
            self.send_rtp_protected(false, start_seq.wrapping_add(i as u16))
                .map_err(PyRuntimeError::new_err)?;
        }
        Ok(count)
    }

    fn send_vp8(&mut self, frame: &[u8], timestamp: u32) -> PyResult<usize> {
        let mut pkts = Vec::new();
        let start_seq = self.video_seq;
        packetize_vp8(
            frame,
            DEFAULT_MTU,
            PT_VP8,
            &mut self.video_seq,
            timestamp,
            self.video_ssrc,
            &mut pkts,
        );
        let count = pkts.len();
        for (i, pkt) in pkts.into_iter().enumerate() {
            self.tx_scratch = pkt;
            self.send_rtp_protected(false, start_seq.wrapping_add(i as u16))
                .map_err(PyRuntimeError::new_err)?;
        }
        Ok(count)
    }

    fn send_vp9(&mut self, frame: &[u8], timestamp: u32) -> PyResult<usize> {
        let mut pkts = Vec::new();
        let start_seq = self.video_seq;
        packetize_vp9(
            frame,
            DEFAULT_MTU,
            PT_VP9,
            &mut self.video_seq,
            timestamp,
            self.video_ssrc,
            &mut pkts,
        );
        let count = pkts.len();
        for (i, pkt) in pkts.into_iter().enumerate() {
            self.tx_scratch = pkt;
            self.send_rtp_protected(false, start_seq.wrapping_add(i as u16))
                .map_err(PyRuntimeError::new_err)?;
        }
        Ok(count)
    }

    fn request_keyframe(&mut self, media_ssrc: u32) -> PyResult<()> {
        let mut pkt = Vec::with_capacity(32);
        build_rtcp_pli(self.video_ssrc, media_ssrc, &mut pkt);
        self.send_rtcp_protected(&mut pkt)
            .map_err(PyRuntimeError::new_err)
    }

    fn poll<'py>(&mut self, py: Python<'py>) -> PyResult<Py<PyList>> {
        let out = PyList::empty(py);
        loop {
            let (n, src) = {
                let Some(sock) = self.socket.as_ref() else {
                    break;
                };
                match sock.recv_from(&mut self.rx_scratch) {
                    Ok(v) => v,
                    Err(e) if e.kind() == ErrorKind::WouldBlock => break,
                    Err(e) => return Err(PyRuntimeError::new_err(e.to_string())),
                }
            };
            if n == 0 {
                continue;
            }
            if self.remote.is_none() {
                self.remote = Some(src);
            }
            if is_stun(&self.rx_scratch[..n]) {
                let key = (!self.local_pwd.is_empty()).then_some(self.local_pwd.as_bytes());
                if let Ok(msg) = parse_stun(&self.rx_scratch[..n], key) {
                    if msg.msg_type == STUN_BINDING_REQUEST {
                        let pwd = (!self.local_pwd.is_empty()).then_some(self.local_pwd.as_str());
                        build_binding_response(msg.tx_id, src, pwd, &mut self.tx_scratch);
                        if let Some(sock) = self.socket.as_ref() {
                            let _ = sock.send_to(&self.tx_scratch, src);
                        }
                    }
                }
                continue;
            }
            if is_dtls(&self.rx_scratch[..n]) {
                let dg = self.rx_scratch[..n].to_vec();
                let replies = self
                    .dtls
                    .handle_packet(&dg)
                    .map_err(PyRuntimeError::new_err)?;
                if let Some(sock) = self.socket.as_ref() {
                    for r in replies {
                        let _ = sock.send_to(&r, src);
                    }
                }
                self.activate_srtp_if_ready()
                    .map_err(PyRuntimeError::new_err)?;
                continue;
            }
            if !is_rtp_or_rtcp(&self.rx_scratch[..n]) {
                continue;
            }
            let Some(srtp_recv) = self.srtp_recv.as_mut() else {
                continue;
            };
            let mut pkt = self.rx_scratch[..n].to_vec();
            if is_rtcp(&pkt) {
                if srtp_recv.unprotect_rtcp_in_place(&mut pkt).is_ok() {
                    if let Some((media_ssrc, lost)) = parse_rtcp_nack(&pkt) {
                        if let Some(sock) = self.socket.as_ref() {
                            let rtx = if media_ssrc == self.audio_ssrc {
                                &self.rtx_audio
                            } else {
                                &self.rtx_video
                            };
                            for seq in lost {
                                if let Some(cached) = rtx.get(seq) {
                                    let _ = sock.send_to(cached, src);
                                    self.nacks_answered += 1;
                                }
                            }
                        }
                    }
                }
                continue;
            }
            if srtp_recv.unprotect_rtp_in_place(&mut pkt).is_err() {
                continue;
            }
            self.recv_packets += 1;
            let Ok(hdr) = parse_rtp_header(&pkt) else {
                continue;
            };
            let payload = &pkt[hdr.header_len..];
            let stream = self
                .rx_streams
                .entry(hdr.ssrc)
                .or_insert_with(RxStreamState::new);
            stream.jitter.push(&hdr, payload);
            while let Some(jp) = stream.jitter.pop() {
                match jp.payload_type {
                    PT_OPUS => {
                        let raw = depacketize_opus(&jp.payload);
                        let final_bytes = if let Some(conf) = self.conference.as_ref() {
                            if conf
                                .open_frame(u64::from(hdr.ssrc), raw, &mut self.e2e_scratch)
                                .is_ok()
                            {
                                self.e2e_scratch.as_slice()
                            } else {
                                continue;
                            }
                        } else {
                            raw
                        };
                        out.append((
                            pyo3::intern!(py, "opus"),
                            hdr.ssrc,
                            jp.timestamp,
                            PyBytes::new(py, final_bytes),
                        ))?;
                    }
                    PT_H264 => {
                        if let Some(frame) = stream.h264.push(&jp.payload, jp.marker) {
                            out.append((
                                pyo3::intern!(py, "h264"),
                                hdr.ssrc,
                                jp.timestamp,
                                PyBytes::new(py, &frame),
                            ))?;
                        }
                    }
                    PT_VP8 => {
                        if let Some(frame) = stream.vp8.push(&jp.payload, jp.marker) {
                            out.append((
                                pyo3::intern!(py, "vp8"),
                                hdr.ssrc,
                                jp.timestamp,
                                PyBytes::new(py, &frame),
                            ))?;
                        }
                    }
                    PT_VP9 => {
                        if let Some(frame) = stream.vp9.push(&jp.payload, jp.marker) {
                            out.append((
                                pyo3::intern!(py, "vp9"),
                                hdr.ssrc,
                                jp.timestamp,
                                PyBytes::new(py, &frame),
                            ))?;
                        }
                    }
                    _ => {
                        out.append((
                            pyo3::intern!(py, "raw"),
                            hdr.ssrc,
                            jp.timestamp,
                            PyBytes::new(py, &jp.payload),
                        ))?;
                    }
                }
            }
            self.nack_scratch.clear();
            stream.jitter.missing_seqs(&mut self.nack_scratch);
            if !self.nack_scratch.is_empty() {
                let mut nack_pkt = Vec::with_capacity(32);
                build_rtcp_nack(self.audio_ssrc, hdr.ssrc, &self.nack_scratch, &mut nack_pkt);
                let _ = self.send_rtcp_protected(&mut nack_pkt);
            }
        }
        Ok(out.unbind())
    }

    fn stats(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        let d = PyDict::new(py);
        d.set_item("sent_packets", self.sent_packets)?;
        d.set_item("recv_packets", self.recv_packets)?;
        d.set_item("nacks_answered", self.nacks_answered)?;
        d.set_item("dtls_ready", self.dtls.is_established())?;
        d.set_item("srtp_ready", self.srtp_send.is_some())?;
        Ok(d.unbind())
    }

    fn close(&mut self) {
        self.socket = None;
        self.srtp_send = None;
        self.srtp_recv = None;
        self.conference = None;
        self.rx_streams.clear();
        self.rtx_audio.clear();
        self.rtx_video.clear();
    }
}

#[pyclass(module = "goygram.ext")]
pub(crate) struct _RtmpPublisher {
    inner: Option<Arc<SyncRtmpPublisher>>,
}

#[pymethods]
impl _RtmpPublisher {
    #[staticmethod]
    fn connect(py: Python<'_>, url: &str, stream_key: &str) -> PyResult<Self> {
        let url_s = url.to_owned();
        let key_s = stream_key.to_owned();
        let pub_conn = py
            .allow_threads(move || SyncRtmpPublisher::connect(&url_s, &key_s))
            .map_err(PyRuntimeError::new_err)?;
        Ok(Self {
            inner: Some(Arc::new(pub_conn)),
        })
    }

    fn send_metadata(
        &self,
        py: Python<'_>,
        width: u32,
        height: u32,
        fps: f64,
        audio_rate: u32,
    ) -> PyResult<()> {
        let inner = self
            .inner
            .as_ref()
            .cloned()
            .ok_or_else(|| PyRuntimeError::new_err("RTMP publisher closed"))?;
        py.allow_threads(move || inner.send_metadata(width, height, fps, audio_rate))
            .map_err(PyRuntimeError::new_err)
    }

    fn send_h264_config(&self, py: Python<'_>, sps: &[u8], pps: &[u8]) -> PyResult<()> {
        let inner = self
            .inner
            .as_ref()
            .cloned()
            .ok_or_else(|| PyRuntimeError::new_err("RTMP publisher closed"))?;
        let sps_v = sps.to_vec();
        let pps_v = pps.to_vec();
        py.allow_threads(move || inner.send_h264_config(&sps_v, &pps_v))
            .map_err(PyRuntimeError::new_err)
    }

    fn send_h264_frame(
        &self,
        py: Python<'_>,
        timestamp_ms: u32,
        keyframe: bool,
        annex_b: &[u8],
    ) -> PyResult<()> {
        let inner = self
            .inner
            .as_ref()
            .cloned()
            .ok_or_else(|| PyRuntimeError::new_err("RTMP publisher closed"))?;
        let buf = annex_b.to_vec();
        py.allow_threads(move || {
            let nals = split_annex_b_nals(&buf);
            inner.send_h264_frame(timestamp_ms, keyframe, &nals)
        })
        .map_err(PyRuntimeError::new_err)
    }

    fn send_aac_config(&self, py: Python<'_>, config: &[u8]) -> PyResult<()> {
        let inner = self
            .inner
            .as_ref()
            .cloned()
            .ok_or_else(|| PyRuntimeError::new_err("RTMP publisher closed"))?;
        let cfg = config.to_vec();
        py.allow_threads(move || inner.send_aac_config(&cfg))
            .map_err(PyRuntimeError::new_err)
    }

    fn send_aac_frame(&self, py: Python<'_>, timestamp_ms: u32, data: &[u8]) -> PyResult<()> {
        let inner = self
            .inner
            .as_ref()
            .cloned()
            .ok_or_else(|| PyRuntimeError::new_err("RTMP publisher closed"))?;
        let buf = data.to_vec();
        py.allow_threads(move || inner.send_aac_frame(timestamp_ms, &buf))
            .map_err(PyRuntimeError::new_err)
    }

    fn close(&mut self, py: Python<'_>) -> PyResult<()> {
        if let Some(inner) = self.inner.take() {
            py.allow_threads(move || inner.close())
                .map_err(PyRuntimeError::new_err)?;
        }
        Ok(())
    }
}

#[pyclass(module = "goygram.ext")]
pub(crate) struct _OggOpusReader {
    inner: OggOpusReader,
}

#[pymethods]
impl _OggOpusReader {
    #[staticmethod]
    fn from_bytes(data: &[u8]) -> PyResult<Self> {
        let inner = OggOpusReader::from_slice(data).map_err(PyValueError::new_err)?;
        Ok(Self { inner })
    }

    #[staticmethod]
    fn open(path: PathBuf) -> PyResult<Self> {
        let f = File::open(path)?;
        let inner = OggOpusReader::from_file(f).map_err(PyValueError::new_err)?;
        Ok(Self { inner })
    }

    fn sample_rate(&self) -> u32 {
        self.inner.sample_rate()
    }

    fn channels(&self) -> u8 {
        self.inner.channels()
    }

    fn pre_skip(&self) -> u16 {
        self.inner.pre_skip()
    }

    fn next_packet(&mut self, py: Python<'_>) -> Option<Py<PyBytes>> {
        self.inner
            .next_packet()
            .map(|p| PyBytes::new(py, &p).unbind())
    }
}

#[pyclass(module = "goygram.ext")]
pub(crate) struct _OggOpusWriter {
    inner: Option<OggOpusWriter>,
}

#[pymethods]
impl _OggOpusWriter {
    #[new]
    #[pyo3(signature = (channels=2))]
    fn new(channels: u8) -> Self {
        Self {
            inner: Some(OggOpusWriter::new(channels)),
        }
    }

    #[staticmethod]
    #[pyo3(signature = (path, channels=2))]
    fn create(path: PathBuf, channels: u8) -> PyResult<Self> {
        let f = File::create(path)?;
        let inner = OggOpusWriter::new_file(f, channels)?;
        Ok(Self { inner: Some(inner) })
    }

    #[pyo3(signature = (opus, samples_48k=960))]
    fn write_packet(&mut self, opus: &[u8], samples_48k: u64) -> PyResult<()> {
        let w = self
            .inner
            .as_mut()
            .ok_or_else(|| PyRuntimeError::new_err("writer finished"))?;
        w.write_packet(opus, samples_48k)?;
        Ok(())
    }

    fn finish_bytes(&mut self, py: Python<'_>) -> PyResult<Py<PyBytes>> {
        let w = self
            .inner
            .take()
            .ok_or_else(|| PyRuntimeError::new_err("writer finished"))?;
        Ok(PyBytes::new(py, &w.finish()).unbind())
    }

    fn finish_file(&mut self) -> PyResult<()> {
        let w = self
            .inner
            .take()
            .ok_or_else(|| PyRuntimeError::new_err("writer finished"))?;
        w.finish_file()?;
        Ok(())
    }
}

#[pyclass(module = "goygram.ext")]
pub(crate) struct _IvfReader {
    inner: IvfReader,
}

#[pymethods]
impl _IvfReader {
    #[staticmethod]
    fn from_bytes(data: &[u8]) -> PyResult<Self> {
        let inner = IvfReader::from_slice(data).map_err(PyValueError::new_err)?;
        Ok(Self { inner })
    }

    #[staticmethod]
    fn open(path: PathBuf) -> PyResult<Self> {
        let f = File::open(path)?;
        let inner = IvfReader::from_file(f).map_err(PyValueError::new_err)?;
        Ok(Self { inner })
    }

    fn codec(&self) -> String {
        String::from_utf8_lossy(&self.inner.fourcc()).into_owned()
    }

    fn width(&self) -> u16 {
        self.inner.width()
    }

    fn height(&self) -> u16 {
        self.inner.height()
    }

    fn next_frame(&mut self, py: Python<'_>) -> Option<(u64, Py<PyBytes>)> {
        self.inner
            .next_frame()
            .map(|(pts, data)| (pts, PyBytes::new(py, &data).unbind()))
    }
}

#[pyclass(module = "goygram.ext")]
pub(crate) struct _IvfWriter {
    inner: Option<IvfWriter>,
}

#[pymethods]
impl _IvfWriter {
    #[new]
    #[pyo3(signature = (codec, width, height, fps_num=30, fps_den=1))]
    fn new(codec: &str, width: u16, height: u16, fps_num: u32, fps_den: u32) -> PyResult<Self> {
        let fourcc: [u8; 4] = codec
            .as_bytes()
            .try_into()
            .map_err(|_| PyValueError::new_err("codec must be 4 bytes (VP80/VP90)"))?;
        Ok(Self {
            inner: Some(IvfWriter::new(fourcc, width, height, fps_num, fps_den)),
        })
    }

    fn write_frame(&mut self, pts: u64, data: &[u8]) -> PyResult<()> {
        let w = self
            .inner
            .as_mut()
            .ok_or_else(|| PyRuntimeError::new_err("writer finished"))?;
        w.write_frame(pts, data)?;
        Ok(())
    }

    fn finish_bytes(&mut self, py: Python<'_>) -> PyResult<Py<PyBytes>> {
        let w = self
            .inner
            .take()
            .ok_or_else(|| PyRuntimeError::new_err("writer finished"))?;
        Ok(PyBytes::new(py, &w.finish()).unbind())
    }
}

#[pyclass(module = "goygram.ext")]
pub(crate) struct _OpusCodec {
    inner: OpusCodec,
    enc_buf: Vec<u8>,
    dec_buf: Vec<i16>,
}

#[pymethods]
impl _OpusCodec {
    #[staticmethod]
    fn available() -> bool {
        OpusCodec::available()
    }

    #[new]
    #[pyo3(signature = (sample_rate=48000, channels=2))]
    fn new(sample_rate: i32, channels: i32) -> PyResult<Self> {
        let inner = OpusCodec::new(sample_rate, channels).map_err(PyRuntimeError::new_err)?;
        Ok(Self {
            inner,
            enc_buf: Vec::with_capacity(4000),
            dec_buf: Vec::new(),
        })
    }

    fn encode_pcm16(&mut self, py: Python<'_>, pcm_le: &[u8]) -> PyResult<Py<PyBytes>> {
        if !pcm_le.len().is_multiple_of(2) {
            return Err(PyValueError::new_err("pcm16 must be 2-byte aligned"));
        }
        let samples: Vec<i16> = pcm_le
            .chunks_exact(2)
            .map(|c| i16::from_le_bytes([c[0], c[1]]))
            .collect();
        self.inner
            .encode_pcm16(&samples, &mut self.enc_buf)
            .map_err(PyRuntimeError::new_err)?;
        Ok(PyBytes::new(py, &self.enc_buf).unbind())
    }

    #[pyo3(signature = (opus, frame_samples=960))]
    fn decode_pcm16(
        &mut self,
        py: Python<'_>,
        opus: &[u8],
        frame_samples: usize,
    ) -> PyResult<Py<PyBytes>> {
        self.inner
            .decode_pcm16(opus, frame_samples, &mut self.dec_buf)
            .map_err(PyRuntimeError::new_err)?;
        let mut out = Vec::with_capacity(self.dec_buf.len() * 2);
        for &s in &self.dec_buf {
            out.extend_from_slice(&s.to_le_bytes());
        }
        Ok(PyBytes::new(py, &out).unbind())
    }
}

#[pyfunction]
#[pyo3(signature = (p, g, server_random=None))]
pub(crate) fn call_dh_prepare(
    py: Python<'_>,
    p: &[u8],
    g: u32,
    server_random: Option<&[u8]>,
) -> PyResult<(Py<PyBytes>, Py<PyBytes>, Py<PyBytes>)> {
    let p_arr: [u8; 256] = p
        .try_into()
        .map_err(|_| PyValueError::new_err("p must be 256 bytes"))?;
    let rnd = server_random.unwrap_or(&[]).to_vec();
    let (secret, g_a, g_a_hash) = py
        .allow_threads(
            move || -> Result<(Zeroizing<[u8; 256]>, [u8; 256], [u8; 32]), &'static str> {
                validate_dh_group(&p_arr, g)?;
                let (secret, g_a) = dh_generate_keypair(&p_arr, g, &rnd)?;
                let hash = sha256_one(&g_a);
                Ok((secret, g_a, hash))
            },
        )
        .map_err(PyRuntimeError::new_err)?;
    Ok((
        PyBytes::new(py, &*secret).unbind(),
        PyBytes::new(py, &g_a).unbind(),
        PyBytes::new(py, &g_a_hash).unbind(),
    ))
}

#[pyfunction]
#[pyo3(signature = (p, g, g_a, server_random=None))]
pub(crate) fn call_dh_accept(
    py: Python<'_>,
    p: &[u8],
    g: u32,
    g_a: &[u8],
    server_random: Option<&[u8]>,
) -> PyResult<(Py<PyBytes>, Py<PyBytes>, i64, Vec<String>)> {
    let p_arr: [u8; 256] = p
        .try_into()
        .map_err(|_| PyValueError::new_err("p must be 256 bytes"))?;
    let g_a_arr: [u8; 256] = g_a
        .try_into()
        .map_err(|_| PyValueError::new_err("g_a must be 256 bytes"))?;
    let rnd = server_random.unwrap_or(&[]).to_vec();
    let (g_b, shared, fp, emojis) = py
        .allow_threads(move || -> Result<([u8; 256], Zeroizing<[u8; 256]>, i64, [&'static str; 4]), &'static str> {
            validate_dh_group(&p_arr, g)?;
            let (g_b, shared) = dh_accept(&p_arr, g, &g_a_arr, &rnd)?;
            let fp = key_fingerprint(&shared);
            let emojis = call_emoji_fingerprint(&shared, &g_a_arr);
            Ok((g_b, shared, fp, emojis))
        })
        .map_err(PyRuntimeError::new_err)?;
    Ok((
        PyBytes::new(py, &g_b).unbind(),
        PyBytes::new(py, &*shared).unbind(),
        fp,
        emojis.into_iter().map(str::to_owned).collect(),
    ))
}

#[pyfunction]
pub(crate) fn call_dh_confirm(
    py: Python<'_>,
    p: &[u8],
    g_b: &[u8],
    secret: &[u8],
    g_a: &[u8],
) -> PyResult<(Py<PyBytes>, i64, Vec<String>)> {
    let p_arr: [u8; 256] = p
        .try_into()
        .map_err(|_| PyValueError::new_err("p must be 256 bytes"))?;
    let g_b_arr: [u8; 256] = g_b
        .try_into()
        .map_err(|_| PyValueError::new_err("g_b must be 256 bytes"))?;
    let sec_arr: [u8; 256] = secret
        .try_into()
        .map_err(|_| PyValueError::new_err("secret must be 256 bytes"))?;
    let g_a_arr: [u8; 256] = g_a
        .try_into()
        .map_err(|_| PyValueError::new_err("g_a must be 256 bytes"))?;
    let (shared, fp, emojis) = py
        .allow_threads(
            move || -> Result<(Zeroizing<[u8; 256]>, i64, [&'static str; 4]), &'static str> {
                let sec = Zeroizing::new(sec_arr);
                let shared = dh_compute_shared(&p_arr, &g_b_arr, &sec)?;
                let fp = key_fingerprint(&shared);
                let emojis = call_emoji_fingerprint(&shared, &g_a_arr);
                Ok((shared, fp, emojis))
            },
        )
        .map_err(PyRuntimeError::new_err)?;
    Ok((
        PyBytes::new(py, &*shared).unbind(),
        fp,
        emojis.into_iter().map(str::to_owned).collect(),
    ))
}

#[pyfunction]
pub(crate) fn call_signaling_encrypt(
    py: Python<'_>,
    key: &[u8],
    is_originator: bool,
    payload: &[u8],
) -> PyResult<Py<PyBytes>> {
    let k: [u8; 256] = key
        .try_into()
        .map_err(|_| PyValueError::new_err("call key must be 256 bytes"))?;
    let enc = seal_call_signaling(&k, is_originator, payload).map_err(PyRuntimeError::new_err)?;
    Ok(PyBytes::new(py, &enc).unbind())
}

#[pyfunction]
pub(crate) fn call_signaling_decrypt(
    py: Python<'_>,
    key: &[u8],
    from_originator: bool,
    packet: &[u8],
) -> PyResult<Py<PyBytes>> {
    let k: [u8; 256] = key
        .try_into()
        .map_err(|_| PyValueError::new_err("call key must be 256 bytes"))?;
    let dec = open_call_signaling(&k, from_originator, packet).map_err(PyValueError::new_err)?;
    Ok(PyBytes::new(py, &dec).unbind())
}

#[pyfunction]
pub(crate) fn call_emojis(key: &[u8], g_a: &[u8]) -> PyResult<Vec<String>> {
    let k: [u8; 256] = key
        .try_into()
        .map_err(|_| PyValueError::new_err("call key must be 256 bytes"))?;
    let ga: [u8; 256] = g_a
        .try_into()
        .map_err(|_| PyValueError::new_err("g_a must be 256 bytes"))?;
    Ok(call_emoji_fingerprint(&k, &ga)
        .into_iter()
        .map(str::to_owned)
        .collect())
}
