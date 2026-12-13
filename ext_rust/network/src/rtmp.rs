use base64::{engine::general_purpose::STANDARD, Engine};
use rustls::crypto::ring;
use rustls::pki_types::{CertificateDer, ServerName};
use rustls::{ClientConfig, ClientConnection, RootCertStore};
use std::collections::HashMap;
use std::fs;
use std::io::{self, Read, Write};
use std::path::Path;
use std::sync::{Arc, OnceLock};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;

const RTMP_VERSION: u8 = 3;
const RTMP_HANDSHAKE_SIZE: usize = 1536;
const RTMP_DEFAULT_CHUNK_SIZE: usize = 128;
const RTMP_OUT_CHUNK_SIZE: usize = 4096;
const RTMP_WINDOW_ACK_SIZE: u32 = 2_500_000;
const RTMP_MAX_MSG_LEN: usize = 16 * 1024 * 1024;
const AMF0_MAX_DEPTH: usize = 32;

const MSG_SET_CHUNK_SIZE: u8 = 1;
const MSG_ABORT: u8 = 2;
const MSG_ACK: u8 = 3;
const MSG_USER_CONTROL: u8 = 4;
const MSG_WINDOW_ACK_SIZE: u8 = 5;
const MSG_SET_PEER_BANDWIDTH: u8 = 6;
const MSG_AUDIO: u8 = 8;
const MSG_VIDEO: u8 = 9;
const MSG_DATA_AMF0: u8 = 18;
const MSG_COMMAND_AMF0: u8 = 20;

const CSID_PROTOCOL: u32 = 2;
const CSID_COMMAND: u32 = 3;
const CSID_AUDIO: u32 = 4;
const CSID_VIDEO: u32 = 6;
const CSID_PUBLISH: u32 = 8;

#[derive(Clone, Debug, PartialEq)]
pub enum Amf0Value {
    Number(f64),
    Boolean(bool),
    String(String),
    Object(Vec<(String, Amf0Value)>),
    Null,
    EcmaArray(Vec<(String, Amf0Value)>),
}

pub fn amf0_encode(value: &Amf0Value, out: &mut Vec<u8>) {
    match value {
        Amf0Value::Number(n) => {
            out.push(0x00);
            out.extend_from_slice(&n.to_be_bytes());
        }
        Amf0Value::Boolean(b) => {
            out.push(0x01);
            out.push(u8::from(*b));
        }
        Amf0Value::String(s) => {
            let bytes = s.as_bytes();
            if bytes.len() <= u16::MAX as usize {
                out.push(0x02);
                out.extend_from_slice(&(bytes.len() as u16).to_be_bytes());
            } else {
                out.push(0x0c);
                out.extend_from_slice(&(bytes.len() as u32).to_be_bytes());
            }
            out.extend_from_slice(bytes);
        }
        Amf0Value::Object(props) => {
            out.push(0x03);
            amf0_encode_props(props, out);
        }
        Amf0Value::Null => {
            out.push(0x05);
        }
        Amf0Value::EcmaArray(props) => {
            out.push(0x08);
            out.extend_from_slice(&(props.len() as u32).to_be_bytes());
            amf0_encode_props(props, out);
        }
    }
}

fn amf0_encode_props(props: &[(String, Amf0Value)], out: &mut Vec<u8>) {
    for (k, v) in props {
        let kb = k.as_bytes();
        let len = kb.len().min(u16::MAX as usize);
        out.extend_from_slice(&(len as u16).to_be_bytes());
        out.extend_from_slice(&kb[..len]);
        amf0_encode(v, out);
    }
    out.extend_from_slice(&[0x00, 0x00, 0x09]);
}

pub fn amf0_encode_all(values: &[Amf0Value]) -> Vec<u8> {
    let mut out = Vec::with_capacity(128);
    for v in values {
        amf0_encode(v, &mut out);
    }
    out
}

pub fn amf0_decode(data: &[u8]) -> Result<(Amf0Value, usize), String> {
    amf0_decode_depth(data, 0)
}

pub fn amf0_decode_all(data: &[u8]) -> Result<Vec<Amf0Value>, String> {
    let mut out = Vec::new();
    let mut pos = 0usize;
    while pos < data.len() {
        let (val, used) = amf0_decode_depth(&data[pos..], 0)?;
        out.push(val);
        pos += used;
    }
    Ok(out)
}

fn amf0_decode_depth(data: &[u8], depth: usize) -> Result<(Amf0Value, usize), String> {
    if depth > AMF0_MAX_DEPTH {
        return Err("amf0 nesting too deep".to_string());
    }
    if data.is_empty() {
        return Err("amf0 unexpected eof".to_string());
    }
    let marker = data[0];
    match marker {
        0x00 => {
            if data.len() < 9 {
                return Err("amf0 truncated number".to_string());
            }
            let n = f64::from_be_bytes([
                data[1], data[2], data[3], data[4], data[5], data[6], data[7], data[8],
            ]);
            Ok((Amf0Value::Number(n), 9))
        }
        0x01 => {
            if data.len() < 2 {
                return Err("amf0 truncated boolean".to_string());
            }
            Ok((Amf0Value::Boolean(data[1] != 0), 2))
        }
        0x02 => {
            if data.len() < 3 {
                return Err("amf0 truncated string length".to_string());
            }
            let len = u16::from_be_bytes([data[1], data[2]]) as usize;
            if data.len() < 3 + len {
                return Err("amf0 truncated string".to_string());
            }
            let s = String::from_utf8(data[3..3 + len].to_vec())
                .map_err(|_| "amf0 invalid utf8 string".to_string())?;
            Ok((Amf0Value::String(s), 3 + len))
        }
        0x03 => {
            let (props, used) = amf0_decode_props(&data[1..], depth + 1)?;
            Ok((Amf0Value::Object(props), 1 + used))
        }
        0x05 | 0x06 | 0x0d => Ok((Amf0Value::Null, 1)),
        0x08 => {
            if data.len() < 5 {
                return Err("amf0 truncated ecma array".to_string());
            }
            let (props, used) = amf0_decode_props(&data[5..], depth + 1)?;
            Ok((Amf0Value::EcmaArray(props), 5 + used))
        }
        0x0c => {
            if data.len() < 5 {
                return Err("amf0 truncated long string length".to_string());
            }
            let len = u32::from_be_bytes([data[1], data[2], data[3], data[4]]) as usize;
            if data.len() < 5 + len {
                return Err("amf0 truncated long string".to_string());
            }
            let s = String::from_utf8(data[5..5 + len].to_vec())
                .map_err(|_| "amf0 invalid utf8 long string".to_string())?;
            Ok((Amf0Value::String(s), 5 + len))
        }
        _ => Err(format!("amf0 unsupported marker 0x{marker:02x}")),
    }
}

fn amf0_decode_props(
    data: &[u8],
    depth: usize,
) -> Result<(Vec<(String, Amf0Value)>, usize), String> {
    let mut props = Vec::new();
    let mut pos = 0usize;
    loop {
        if pos + 3 <= data.len()
            && data[pos] == 0x00
            && data[pos + 1] == 0x00
            && data[pos + 2] == 0x09
        {
            return Ok((props, pos + 3));
        }
        if pos + 2 > data.len() {
            return Err("amf0 truncated object key length".to_string());
        }
        let klen = u16::from_be_bytes([data[pos], data[pos + 1]]) as usize;
        pos += 2;
        if pos + klen > data.len() {
            return Err("amf0 truncated object key".to_string());
        }
        let key = String::from_utf8(data[pos..pos + klen].to_vec())
            .map_err(|_| "amf0 invalid utf8 key".to_string())?;
        pos += klen;
        let (val, used) = amf0_decode_depth(&data[pos..], depth)?;
        pos += used;
        props.push((key, val));
    }
}

fn amf0_get<'a>(value: &'a Amf0Value, key: &str) -> Option<&'a Amf0Value> {
    match value {
        Amf0Value::Object(props) | Amf0Value::EcmaArray(props) => {
            props.iter().find(|(k, _)| k == key).map(|(_, v)| v)
        }
        _ => None,
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RtmpUrl {
    pub tls: bool,
    pub host: String,
    pub port: u16,
    pub app: String,
    pub tc_url: String,
}

pub fn parse_rtmp_url(url: &str) -> Result<RtmpUrl, String> {
    let (tls, rest, default_port, scheme) = if let Some(r) = url.strip_prefix("rtmps://") {
        (true, r, 443u16, "rtmps")
    } else if let Some(r) = url.strip_prefix("rtmp://") {
        (false, r, 1935u16, "rtmp")
    } else {
        return Err("invalid rtmp url scheme".to_string());
    };

    let (authority, path) = match rest.find('/') {
        Some(idx) => (&rest[..idx], &rest[idx + 1..]),
        None => (rest, ""),
    };
    if authority.is_empty() {
        return Err("missing rtmp host".to_string());
    }

    let (host, port) = if let Some(stripped) = authority.strip_prefix('[') {
        let end = stripped
            .find(']')
            .ok_or_else(|| "invalid ipv6 host in rtmp url".to_string())?;
        let h = &stripped[..end];
        let after = &stripped[end + 1..];
        let p = if after.is_empty() {
            default_port
        } else if let Some(ps) = after.strip_prefix(':') {
            ps.parse::<u16>()
                .map_err(|_| "invalid port in rtmp url".to_string())?
        } else {
            return Err("invalid authority in rtmp url".to_string());
        };
        (h.to_string(), p)
    } else if let Some(colon) = authority.rfind(':') {
        let h = &authority[..colon];
        let p = authority[colon + 1..]
            .parse::<u16>()
            .map_err(|_| "invalid port in rtmp url".to_string())?;
        (h.to_string(), p)
    } else {
        (authority.to_string(), default_port)
    };

    if host.is_empty() {
        return Err("empty host in rtmp url".to_string());
    }

    let app = path.trim_end_matches('/').to_string();
    let tc_url = if app.is_empty() {
        format!("{scheme}://{authority}")
    } else {
        format!("{scheme}://{authority}/{app}")
    };

    Ok(RtmpUrl {
        tls,
        host,
        port,
        app,
        tc_url,
    })
}

#[allow(deprecated)]
pub fn build_c0_c1() -> Result<[u8; 1 + RTMP_HANDSHAKE_SIZE], String> {
    let mut buf = [0u8; 1 + RTMP_HANDSHAKE_SIZE];
    buf[0] = RTMP_VERSION;
    ring::default_provider()
        .secure_random
        .fill(&mut buf[9..])
        .map_err(|_| "random generator failed".to_string())?;
    Ok(buf)
}

pub fn build_c2(s1: &[u8]) -> Result<[u8; RTMP_HANDSHAKE_SIZE], String> {
    if s1.len() != RTMP_HANDSHAKE_SIZE {
        return Err("invalid s1 length".to_string());
    }
    let mut c2 = [0u8; RTMP_HANDSHAKE_SIZE];
    c2[0..4].copy_from_slice(&s1[0..4]);
    c2[8..].copy_from_slice(&s1[8..]);
    Ok(c2)
}

pub fn validate_s0_s1_s2(s0: u8, s1: &[u8], s2: &[u8], c1: &[u8]) -> Result<(), String> {
    if s0 != RTMP_VERSION {
        return Err(format!("unsupported rtmp server version {s0}"));
    }
    if s1.len() != RTMP_HANDSHAKE_SIZE
        || s2.len() != RTMP_HANDSHAKE_SIZE
        || c1.len() != RTMP_HANDSHAKE_SIZE
    {
        return Err("invalid rtmp handshake packet length".to_string());
    }
    Ok(())
}

pub fn build_avc_decoder_config(sps: &[u8], pps: &[u8]) -> Result<Vec<u8>, String> {
    if sps.len() < 4 || pps.is_empty() {
        return Err("invalid sps or pps".to_string());
    }
    if sps.len() > u16::MAX as usize || pps.len() > u16::MAX as usize {
        return Err("sps or pps too large".to_string());
    }
    let mut out = Vec::with_capacity(16 + sps.len() + pps.len());
    out.extend_from_slice(&[0x17, 0x00, 0x00, 0x00, 0x00]);
    out.push(0x01);
    out.push(sps[1]);
    out.push(sps[2]);
    out.push(sps[3]);
    out.push(0xff);
    out.push(0xe1);
    out.extend_from_slice(&(sps.len() as u16).to_be_bytes());
    out.extend_from_slice(sps);
    out.push(0x01);
    out.extend_from_slice(&(pps.len() as u16).to_be_bytes());
    out.extend_from_slice(pps);
    Ok(out)
}

pub fn build_avc_video_tag(keyframe: bool, nals: &[&[u8]]) -> Vec<u8> {
    let mut out = Vec::new();
    build_avc_video_tag_into(keyframe, nals, &mut out);
    out
}

fn build_avc_video_tag_into(keyframe: bool, nals: &[&[u8]], out: &mut Vec<u8>) {
    let body_len: usize = nals
        .iter()
        .filter(|n| !n.is_empty())
        .map(|n| 4 + n.len())
        .sum();
    out.clear();
    out.reserve(5 + body_len);
    out.push(if keyframe { 0x17 } else { 0x27 });
    out.push(0x01);
    out.extend_from_slice(&[0x00, 0x00, 0x00]);
    for nal in nals {
        if nal.is_empty() {
            continue;
        }
        out.extend_from_slice(&(nal.len() as u32).to_be_bytes());
        out.extend_from_slice(nal);
    }
}

pub fn build_aac_config_tag(config: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(2 + config.len());
    out.push(0xaf);
    out.push(0x00);
    out.extend_from_slice(config);
    out
}

pub fn build_aac_frame_tag(data: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(2 + data.len());
    out.push(0xaf);
    out.push(0x01);
    out.extend_from_slice(data);
    out
}

fn push_chunk_basic_header(fmt: u8, csid: u32, out: &mut Vec<u8>) {
    let f = (fmt & 0x03) << 6;
    if csid < 64 {
        out.push(f | (csid as u8));
    } else if csid < 320 {
        out.push(f);
        out.push((csid - 64) as u8);
    } else {
        let v = csid - 64;
        out.push(f | 1);
        out.push((v & 0xff) as u8);
        out.push(((v >> 8) & 0xff) as u8);
    }
}

pub fn encode_rtmp_chunks(
    csid: u32,
    timestamp: u32,
    msg_type_id: u8,
    msg_stream_id: u32,
    payload: &[u8],
    chunk_size: usize,
    out: &mut Vec<u8>,
) {
    let cs = chunk_size.max(1);
    let ext_ts = timestamp >= 0x00ff_ffff;
    let ts_field = if ext_ts { 0x00ff_ffff } else { timestamp };
    let msg_len = payload.len() as u32;

    out.clear();
    let chunks_est = payload.len() / cs + 1;
    out.reserve(payload.len() + chunks_est * 16);

    push_chunk_basic_header(0, csid, out);
    out.push(((ts_field >> 16) & 0xff) as u8);
    out.push(((ts_field >> 8) & 0xff) as u8);
    out.push((ts_field & 0xff) as u8);
    out.push(((msg_len >> 16) & 0xff) as u8);
    out.push(((msg_len >> 8) & 0xff) as u8);
    out.push((msg_len & 0xff) as u8);
    out.push(msg_type_id);
    out.extend_from_slice(&msg_stream_id.to_le_bytes());
    if ext_ts {
        out.extend_from_slice(&timestamp.to_be_bytes());
    }

    let first_end = payload.len().min(cs);
    out.extend_from_slice(&payload[..first_end]);

    let mut pos = first_end;
    while pos < payload.len() {
        push_chunk_basic_header(3, csid, out);
        if ext_ts {
            out.extend_from_slice(&timestamp.to_be_bytes());
        }
        let end = (pos + cs).min(payload.len());
        out.extend_from_slice(&payload[pos..end]);
        pos = end;
    }
}

static TLS_CONFIG: OnceLock<Result<Arc<ClientConfig>, String>> = OnceLock::new();

fn parse_pem_certs(pem: &str) -> Vec<CertificateDer<'static>> {
    let mut certs = Vec::new();
    let mut in_cert = false;
    let mut b64 = String::new();
    for line in pem.lines() {
        let trimmed = line.trim();
        if trimmed == "-----BEGIN CERTIFICATE-----" {
            in_cert = true;
            b64.clear();
        } else if trimmed == "-----END CERTIFICATE-----" && in_cert {
            in_cert = false;
            if let Ok(der) = STANDARD.decode(&b64) {
                certs.push(CertificateDer::from(der));
            }
            b64.clear();
        } else if in_cert {
            b64.push_str(trimmed);
        }
    }
    certs
}

fn load_system_roots() -> RootCertStore {
    let mut store = RootCertStore::empty();
    let mut loaded = false;

    if let Ok(path) = std::env::var("SSL_CERT_FILE") {
        if let Ok(pem) = fs::read_to_string(&path) {
            let (added, _) = store.add_parsable_certificates(parse_pem_certs(&pem));
            if added > 0 {
                loaded = true;
            }
        }
    }

    if !loaded {
        const BUNDLE_PATHS: &[&str] = &[
            "/etc/ssl/certs/ca-certificates.crt",
            "/etc/pki/tls/certs/ca-bundle.crt",
            "/etc/ssl/ca-bundle.pem",
            "/etc/pki/tls/cacert.pem",
            "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",
            "/etc/ssl/cert.pem",
            "/usr/local/etc/openssl/cert.pem",
            "/etc/ca-certificates/extracted/tls-ca-bundle.pem",
        ];
        for path in BUNDLE_PATHS {
            if let Ok(pem) = fs::read_to_string(path) {
                let (added, _) = store.add_parsable_certificates(parse_pem_certs(&pem));
                if added > 0 {
                    loaded = true;
                    break;
                }
            }
        }
    }

    if !loaded {
        let dir = std::env::var("SSL_CERT_DIR").unwrap_or_else(|_| "/etc/ssl/certs".to_string());
        if let Ok(entries) = fs::read_dir(Path::new(&dir)) {
            for entry in entries.flatten() {
                let p = entry.path();
                if matches!(
                    p.extension().and_then(|e| e.to_str()),
                    Some("pem" | "crt" | "cer")
                ) {
                    if let Ok(pem) = fs::read_to_string(&p) {
                        store.add_parsable_certificates(parse_pem_certs(&pem));
                    }
                }
            }
        }
    }

    store
}

#[allow(deprecated)]
fn tls_client_config() -> Result<Arc<ClientConfig>, String> {
    TLS_CONFIG
        .get_or_init(|| {
            let roots = load_system_roots();
            if roots.is_empty() {
                return Err("no system root CA certificates found".to_string());
            }
            let provider = Arc::new(ring::default_provider());
            let cfg = ClientConfig::builder_with_provider(provider)
                .with_safe_default_protocol_versions()
                .map_err(|e| format!("tls config error: {e}"))?
                .with_root_certificates(roots)
                .with_no_client_auth();
            Ok(Arc::new(cfg))
        })
        .clone()
}

struct AsyncTlsStream {
    tcp: TcpStream,
    conn: ClientConnection,
    tls_in: Vec<u8>,
    tls_out: Vec<u8>,
}

impl AsyncTlsStream {
    async fn connect(tcp: TcpStream, host: &str) -> Result<Self, String> {
        let cfg = tls_client_config()?;
        let server_name = ServerName::try_from(host.to_string())
            .map_err(|_| format!("invalid tls server name: {host}"))?;
        let conn = ClientConnection::new(cfg, server_name)
            .map_err(|e| format!("tls connection init error: {e}"))?;
        let mut stream = Self {
            tcp,
            conn,
            tls_in: vec![0u8; 16_384],
            tls_out: Vec::with_capacity(16_384),
        };
        stream.handshake().await?;
        Ok(stream)
    }

    async fn flush_tls(&mut self) -> Result<(), String> {
        while self.conn.wants_write() {
            self.tls_out.clear();
            self.conn
                .write_tls(&mut self.tls_out)
                .map_err(|e| format!("tls write_tls error: {e}"))?;
            if !self.tls_out.is_empty() {
                self.tcp
                    .write_all(&self.tls_out)
                    .await
                    .map_err(|e| format!("tcp write error: {e}"))?;
            }
        }
        Ok(())
    }

    async fn read_tls_chunk(&mut self) -> Result<bool, String> {
        let n = self
            .tcp
            .read(&mut self.tls_in)
            .await
            .map_err(|e| format!("tcp read error: {e}"))?;
        if n == 0 {
            return Ok(false);
        }
        let mut offset = 0usize;
        while offset < n {
            let mut cursor = io::Cursor::new(&self.tls_in[offset..n]);
            let consumed = self
                .conn
                .read_tls(&mut cursor)
                .map_err(|e| format!("tls read_tls error: {e}"))?;
            if consumed == 0 {
                break;
            }
            offset += consumed;
            self.conn
                .process_new_packets()
                .map_err(|e| format!("tls protocol error: {e}"))?;
        }
        Ok(true)
    }

    async fn handshake(&mut self) -> Result<(), String> {
        while self.conn.is_handshaking() {
            self.flush_tls().await?;
            if self.conn.wants_read() && !self.read_tls_chunk().await? {
                return Err("eof during tls handshake".to_string());
            }
        }
        self.flush_tls().await
    }

    async fn read_exact(&mut self, mut dst: &mut [u8]) -> Result<(), String> {
        while !dst.is_empty() {
            match self.conn.reader().read(dst) {
                Ok(0) => return Err("unexpected tls eof".to_string()),
                Ok(n) => dst = &mut dst[n..],
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                    self.flush_tls().await?;
                    if !self.read_tls_chunk().await? {
                        return Err("unexpected tls eof".to_string());
                    }
                    self.flush_tls().await?;
                }
                Err(e) => return Err(format!("tls read error: {e}")),
            }
        }
        Ok(())
    }

    async fn write_all(&mut self, mut data: &[u8]) -> Result<(), String> {
        while !data.is_empty() {
            let n = self
                .conn
                .writer()
                .write(data)
                .map_err(|e| format!("tls plaintext write error: {e}"))?;
            data = &data[n..];
            self.flush_tls().await?;
        }
        Ok(())
    }

    async fn shutdown(&mut self) -> Result<(), String> {
        self.conn.send_close_notify();
        let _ = self.flush_tls().await;
        let _ = self.tcp.shutdown().await;
        Ok(())
    }
}

enum Transport {
    Plain(TcpStream),
    Tls(Box<AsyncTlsStream>),
}

impl Transport {
    async fn read_exact(&mut self, buf: &mut [u8]) -> Result<(), String> {
        match self {
            Self::Plain(s) => s
                .read_exact(buf)
                .await
                .map(|_| ())
                .map_err(|e| format!("tcp read error: {e}")),
            Self::Tls(s) => s.read_exact(buf).await,
        }
    }

    async fn write_all(&mut self, buf: &[u8]) -> Result<(), String> {
        match self {
            Self::Plain(s) => s
                .write_all(buf)
                .await
                .map_err(|e| format!("tcp write error: {e}")),
            Self::Tls(s) => s.write_all(buf).await,
        }
    }

    async fn flush(&mut self) -> Result<(), String> {
        match self {
            Self::Plain(s) => s.flush().await.map_err(|e| format!("tcp flush error: {e}")),
            Self::Tls(s) => s.flush_tls().await,
        }
    }

    async fn shutdown(&mut self) -> Result<(), String> {
        match self {
            Self::Plain(s) => s
                .shutdown()
                .await
                .map_err(|e| format!("tcp shutdown error: {e}")),
            Self::Tls(s) => s.shutdown().await,
        }
    }
}

#[derive(Default)]
struct InChunkStream {
    timestamp: u32,
    timestamp_delta: u32,
    msg_len: usize,
    msg_type_id: u8,
    msg_stream_id: u32,
    has_ext_ts: bool,
    payload: Vec<u8>,
}

struct RtmpMessage {
    msg_type_id: u8,
    msg_stream_id: u32,
    payload: Vec<u8>,
}

pub struct RtmpPublisher {
    transport: Transport,
    stream_key: String,
    stream_id: u32,
    in_chunk_size: usize,
    out_chunk_size: usize,
    peer_window_ack_size: u32,
    bytes_received: u32,
    last_ack_sent: u32,
    in_streams: HashMap<u32, InChunkStream>,
    wire_buf: Vec<u8>,
    tag_buf: Vec<u8>,
    closed: bool,
}

impl RtmpPublisher {
    pub async fn connect(url: &str, stream_key: &str) -> Result<Self, String> {
        let parsed = parse_rtmp_url(url)?;
        let tcp = TcpStream::connect((parsed.host.as_str(), parsed.port))
            .await
            .map_err(|e| format!("rtmp tcp connect failed: {e}"))?;
        let _ = tcp.set_nodelay(true);

        let transport = if parsed.tls {
            Transport::Tls(Box::new(AsyncTlsStream::connect(tcp, &parsed.host).await?))
        } else {
            Transport::Plain(tcp)
        };

        let mut client = Self {
            transport,
            stream_key: stream_key.to_string(),
            stream_id: 1,
            in_chunk_size: RTMP_DEFAULT_CHUNK_SIZE,
            out_chunk_size: RTMP_DEFAULT_CHUNK_SIZE,
            peer_window_ack_size: 0,
            bytes_received: 0,
            last_ack_sent: 0,
            in_streams: HashMap::new(),
            wire_buf: Vec::with_capacity(8192),
            tag_buf: Vec::with_capacity(8192),
            closed: false,
        };

        client.handshake().await?;
        client
            .send_set_chunk_size(RTMP_OUT_CHUNK_SIZE as u32)
            .await?;
        client.out_chunk_size = RTMP_OUT_CHUNK_SIZE;
        client.send_window_ack_size(RTMP_WINDOW_ACK_SIZE).await?;

        let connect_cmd = amf0_encode_all(&[
            Amf0Value::String("connect".to_string()),
            Amf0Value::Number(1.0),
            Amf0Value::Object(vec![
                ("app".to_string(), Amf0Value::String(parsed.app)),
                (
                    "type".to_string(),
                    Amf0Value::String("nonprivate".to_string()),
                ),
                (
                    "flashVer".to_string(),
                    Amf0Value::String("FMLE/3.0 (compatible; GoyGram)".to_string()),
                ),
                ("tcUrl".to_string(), Amf0Value::String(parsed.tc_url)),
                ("fpad".to_string(), Amf0Value::Boolean(false)),
                ("capabilities".to_string(), Amf0Value::Number(15.0)),
                ("audioCodecs".to_string(), Amf0Value::Number(3191.0)),
                ("videoCodecs".to_string(), Amf0Value::Number(252.0)),
                ("videoFunction".to_string(), Amf0Value::Number(1.0)),
                ("objectEncoding".to_string(), Amf0Value::Number(0.0)),
            ]),
        ]);
        client
            .send_message(CSID_COMMAND, 0, MSG_COMMAND_AMF0, 0, &connect_cmd)
            .await?;
        client.wait_command_result(1.0).await?;

        let release_cmd = amf0_encode_all(&[
            Amf0Value::String("releaseStream".to_string()),
            Amf0Value::Number(2.0),
            Amf0Value::Null,
            Amf0Value::String(stream_key.to_string()),
        ]);
        client
            .send_message(CSID_COMMAND, 0, MSG_COMMAND_AMF0, 0, &release_cmd)
            .await?;

        let fcpublish_cmd = amf0_encode_all(&[
            Amf0Value::String("FCPublish".to_string()),
            Amf0Value::Number(3.0),
            Amf0Value::Null,
            Amf0Value::String(stream_key.to_string()),
        ]);
        client
            .send_message(CSID_COMMAND, 0, MSG_COMMAND_AMF0, 0, &fcpublish_cmd)
            .await?;

        let create_cmd = amf0_encode_all(&[
            Amf0Value::String("createStream".to_string()),
            Amf0Value::Number(4.0),
            Amf0Value::Null,
        ]);
        client
            .send_message(CSID_COMMAND, 0, MSG_COMMAND_AMF0, 0, &create_cmd)
            .await?;
        let create_res = client.wait_command_result(4.0).await?;
        if let Some(Amf0Value::Number(sid)) = create_res.get(3) {
            if *sid >= 1.0 {
                client.stream_id = *sid as u32;
            }
        }

        let publish_cmd = amf0_encode_all(&[
            Amf0Value::String("publish".to_string()),
            Amf0Value::Number(5.0),
            Amf0Value::Null,
            Amf0Value::String(stream_key.to_string()),
            Amf0Value::String("live".to_string()),
        ]);
        client
            .send_message(
                CSID_PUBLISH,
                0,
                MSG_COMMAND_AMF0,
                client.stream_id,
                &publish_cmd,
            )
            .await?;
        client.wait_publish_start().await?;

        Ok(client)
    }

    async fn handshake(&mut self) -> Result<(), String> {
        let c0_c1 = build_c0_c1()?;
        self.transport.write_all(&c0_c1).await?;
        self.transport.flush().await?;

        let mut s0 = [0u8; 1];
        self.transport.read_exact(&mut s0).await?;
        let mut s1 = [0u8; RTMP_HANDSHAKE_SIZE];
        self.transport.read_exact(&mut s1).await?;

        let c2 = build_c2(&s1)?;
        self.transport.write_all(&c2).await?;
        self.transport.flush().await?;

        let mut s2 = [0u8; RTMP_HANDSHAKE_SIZE];
        self.transport.read_exact(&mut s2).await?;

        validate_s0_s1_s2(s0[0], &s1, &s2, &c0_c1[1..])
    }

    async fn send_set_chunk_size(&mut self, size: u32) -> Result<(), String> {
        let payload = (size & 0x7fff_ffff).to_be_bytes();
        self.send_message(CSID_PROTOCOL, 0, MSG_SET_CHUNK_SIZE, 0, &payload)
            .await
    }

    async fn send_window_ack_size(&mut self, size: u32) -> Result<(), String> {
        let payload = size.to_be_bytes();
        self.send_message(CSID_PROTOCOL, 0, MSG_WINDOW_ACK_SIZE, 0, &payload)
            .await
    }

    async fn send_ack(&mut self, seq: u32) -> Result<(), String> {
        let payload = seq.to_be_bytes();
        self.send_message(CSID_PROTOCOL, 0, MSG_ACK, 0, &payload)
            .await
    }

    async fn send_message(
        &mut self,
        csid: u32,
        timestamp: u32,
        msg_type_id: u8,
        msg_stream_id: u32,
        payload: &[u8],
    ) -> Result<(), String> {
        encode_rtmp_chunks(
            csid,
            timestamp,
            msg_type_id,
            msg_stream_id,
            payload,
            self.out_chunk_size,
            &mut self.wire_buf,
        );
        self.transport.write_all(&self.wire_buf).await?;
        self.transport.flush().await
    }

    async fn read_bytes(&mut self, buf: &mut [u8]) -> Result<(), String> {
        self.transport.read_exact(buf).await?;
        self.bytes_received = self.bytes_received.wrapping_add(buf.len() as u32);
        if self.peer_window_ack_size > 0
            && self.bytes_received.wrapping_sub(self.last_ack_sent) >= self.peer_window_ack_size
        {
            self.last_ack_sent = self.bytes_received;
            self.send_ack(self.bytes_received).await?;
        }
        Ok(())
    }

    async fn read_message(&mut self) -> Result<RtmpMessage, String> {
        loop {
            let mut b0 = [0u8; 1];
            self.read_bytes(&mut b0).await?;
            let fmt = b0[0] >> 6;
            let csid_low = b0[0] & 0x3f;
            let csid = match csid_low {
                0 => {
                    let mut b1 = [0u8; 1];
                    self.read_bytes(&mut b1).await?;
                    64 + b1[0] as u32
                }
                1 => {
                    let mut b = [0u8; 2];
                    self.read_bytes(&mut b).await?;
                    64 + b[0] as u32 + ((b[1] as u32) << 8)
                }
                _ => csid_low as u32,
            };

            let (starting_new, prev_has_ext_ts) = match self.in_streams.get(&csid) {
                Some(st) => (st.payload.is_empty(), st.has_ext_ts),
                None => (true, false),
            };

            let mut hdr11 = [0u8; 11];
            let mut ext_buf = [0u8; 4];

            match fmt {
                0 => {
                    self.read_bytes(&mut hdr11).await?;
                    let ts_raw =
                        ((hdr11[0] as u32) << 16) | ((hdr11[1] as u32) << 8) | (hdr11[2] as u32);
                    let msg_len = ((hdr11[3] as usize) << 16)
                        | ((hdr11[4] as usize) << 8)
                        | (hdr11[5] as usize);
                    let msg_type_id = hdr11[6];
                    let msg_stream_id =
                        u32::from_le_bytes([hdr11[7], hdr11[8], hdr11[9], hdr11[10]]);
                    let has_ext_ts = ts_raw == 0x00ff_ffff;
                    let timestamp = if has_ext_ts {
                        self.read_bytes(&mut ext_buf).await?;
                        u32::from_be_bytes(ext_buf)
                    } else {
                        ts_raw
                    };
                    let st = self.in_streams.entry(csid).or_default();
                    st.msg_len = msg_len;
                    st.msg_type_id = msg_type_id;
                    st.msg_stream_id = msg_stream_id;
                    st.has_ext_ts = has_ext_ts;
                    st.timestamp = timestamp;
                    st.timestamp_delta = 0;
                    st.payload.clear();
                }
                1 => {
                    self.read_bytes(&mut hdr11[..7]).await?;
                    let delta_raw =
                        ((hdr11[0] as u32) << 16) | ((hdr11[1] as u32) << 8) | (hdr11[2] as u32);
                    let msg_len = ((hdr11[3] as usize) << 16)
                        | ((hdr11[4] as usize) << 8)
                        | (hdr11[5] as usize);
                    let msg_type_id = hdr11[6];
                    let has_ext_ts = delta_raw == 0x00ff_ffff;
                    let delta = if has_ext_ts {
                        self.read_bytes(&mut ext_buf).await?;
                        u32::from_be_bytes(ext_buf)
                    } else {
                        delta_raw
                    };
                    let st = self.in_streams.entry(csid).or_default();
                    st.msg_len = msg_len;
                    st.msg_type_id = msg_type_id;
                    st.has_ext_ts = has_ext_ts;
                    st.timestamp_delta = delta;
                    st.timestamp = st.timestamp.wrapping_add(delta);
                    st.payload.clear();
                }
                2 => {
                    self.read_bytes(&mut hdr11[..3]).await?;
                    let delta_raw =
                        ((hdr11[0] as u32) << 16) | ((hdr11[1] as u32) << 8) | (hdr11[2] as u32);
                    let has_ext_ts = delta_raw == 0x00ff_ffff;
                    let delta = if has_ext_ts {
                        self.read_bytes(&mut ext_buf).await?;
                        u32::from_be_bytes(ext_buf)
                    } else {
                        delta_raw
                    };
                    let st = self.in_streams.entry(csid).or_default();
                    st.has_ext_ts = has_ext_ts;
                    st.timestamp_delta = delta;
                    st.timestamp = st.timestamp.wrapping_add(delta);
                    st.payload.clear();
                }
                _ => {
                    let ext_val = if prev_has_ext_ts {
                        self.read_bytes(&mut ext_buf).await?;
                        Some(u32::from_be_bytes(ext_buf))
                    } else {
                        None
                    };
                    let st = self.in_streams.entry(csid).or_default();
                    if let Some(ext) = ext_val {
                        if starting_new {
                            st.timestamp = st.timestamp.wrapping_add(ext);
                        }
                    } else if starting_new {
                        st.timestamp = st.timestamp.wrapping_add(st.timestamp_delta);
                    }
                }
            }

            let (to_read, msg_len, msg_type_id, msg_stream_id) = {
                let st = self.in_streams.entry(csid).or_default();
                if st.msg_len > RTMP_MAX_MSG_LEN {
                    return Err("rtmp incoming message too large".to_string());
                }
                let remaining = st.msg_len.saturating_sub(st.payload.len());
                (
                    remaining.min(self.in_chunk_size),
                    st.msg_len,
                    st.msg_type_id,
                    st.msg_stream_id,
                )
            };

            let mut chunk = vec![0u8; to_read];
            if to_read > 0 {
                self.read_bytes(&mut chunk).await?;
            }

            let complete = {
                let st = self.in_streams.get_mut(&csid).unwrap();
                st.payload.extend_from_slice(&chunk);
                if st.payload.len() >= msg_len {
                    Some(std::mem::take(&mut st.payload))
                } else {
                    None
                }
            };

            let Some(payload) = complete else {
                continue;
            };

            match msg_type_id {
                MSG_SET_CHUNK_SIZE if payload.len() >= 4 => {
                    let sz = u32::from_be_bytes([payload[0], payload[1], payload[2], payload[3]])
                        & 0x7fff_ffff;
                    self.in_chunk_size = (sz as usize).max(1);
                }
                MSG_ABORT if payload.len() >= 4 => {
                    let abort_csid =
                        u32::from_be_bytes([payload[0], payload[1], payload[2], payload[3]]);
                    if let Some(st) = self.in_streams.get_mut(&abort_csid) {
                        st.payload.clear();
                    }
                }
                MSG_ACK => {}
                MSG_USER_CONTROL if payload.len() >= 6 => {
                    let event_type = u16::from_be_bytes([payload[0], payload[1]]);
                    if event_type == 6 {
                        let mut pong = [0u8; 6];
                        pong[0..2].copy_from_slice(&7u16.to_be_bytes());
                        pong[2..6].copy_from_slice(&payload[2..6]);
                        self.send_message(CSID_PROTOCOL, 0, MSG_USER_CONTROL, 0, &pong)
                            .await?;
                    }
                }
                MSG_WINDOW_ACK_SIZE if payload.len() >= 4 => {
                    self.peer_window_ack_size =
                        u32::from_be_bytes([payload[0], payload[1], payload[2], payload[3]]);
                }
                MSG_SET_PEER_BANDWIDTH if payload.len() >= 4 => {
                    let bw = u32::from_be_bytes([payload[0], payload[1], payload[2], payload[3]]);
                    self.send_window_ack_size(bw).await?;
                }
                _ => {
                    return Ok(RtmpMessage {
                        msg_type_id,
                        msg_stream_id,
                        payload,
                    });
                }
            }
        }
    }

    async fn wait_command_result(&mut self, expected_txn: f64) -> Result<Vec<Amf0Value>, String> {
        for _ in 0..64 {
            let msg = self.read_message().await?;
            if msg.msg_type_id != MSG_COMMAND_AMF0 {
                continue;
            }
            let vals = amf0_decode_all(&msg.payload)?;
            let name = match vals.first() {
                Some(Amf0Value::String(s)) => s.as_str(),
                _ => continue,
            };
            let txn = match vals.get(1) {
                Some(Amf0Value::Number(n)) => *n,
                _ => -1.0,
            };
            if (txn - expected_txn).abs() < 0.001 {
                if name == "_result" {
                    return Ok(vals);
                }
                if name == "_error" {
                    let desc = vals
                        .get(3)
                        .and_then(|v| amf0_get(v, "description"))
                        .and_then(|v| match v {
                            Amf0Value::String(s) => Some(s.as_str()),
                            _ => None,
                        })
                        .unwrap_or("rtmp server returned _error");
                    return Err(format!("rtmp command error: {desc}"));
                }
            }
        }
        Err("rtmp timed out waiting for command _result".to_string())
    }

    async fn wait_publish_start(&mut self) -> Result<(), String> {
        for _ in 0..64 {
            let msg = self.read_message().await?;
            if msg.msg_type_id != MSG_COMMAND_AMF0 {
                continue;
            }
            if msg.msg_stream_id != 0 && msg.msg_stream_id != self.stream_id {
                continue;
            }
            let vals = amf0_decode_all(&msg.payload)?;
            let name = match vals.first() {
                Some(Amf0Value::String(s)) => s.as_str(),
                _ => continue,
            };
            if name == "_error" {
                return Err("rtmp publish rejected with _error".to_string());
            }
            if name == "onStatus" {
                if let Some(info) = vals.get(3) {
                    let level = amf0_get(info, "level").and_then(|v| match v {
                        Amf0Value::String(s) => Some(s.as_str()),
                        _ => None,
                    });
                    let code = amf0_get(info, "code").and_then(|v| match v {
                        Amf0Value::String(s) => Some(s.as_str()),
                        _ => None,
                    });
                    if level == Some("error") {
                        return Err(format!(
                            "rtmp publish failed: {}",
                            code.unwrap_or("unknown")
                        ));
                    }
                    if code == Some("NetStream.Publish.Start") {
                        return Ok(());
                    }
                }
            }
        }
        Err("rtmp did not receive NetStream.Publish.Start".to_string())
    }

    pub async fn send_metadata(
        &mut self,
        width: u32,
        height: u32,
        fps: f64,
        audio_rate: u32,
    ) -> Result<(), String> {
        let payload = amf0_encode_all(&[
            Amf0Value::String("@setDataFrame".to_string()),
            Amf0Value::String("onMetaData".to_string()),
            Amf0Value::EcmaArray(vec![
                ("width".to_string(), Amf0Value::Number(width as f64)),
                ("height".to_string(), Amf0Value::Number(height as f64)),
                ("framerate".to_string(), Amf0Value::Number(fps)),
                ("videocodecid".to_string(), Amf0Value::Number(7.0)),
                ("audiocodecid".to_string(), Amf0Value::Number(10.0)),
                (
                    "audiosamplerate".to_string(),
                    Amf0Value::Number(audio_rate as f64),
                ),
                ("audiosamplesize".to_string(), Amf0Value::Number(16.0)),
                ("stereo".to_string(), Amf0Value::Boolean(true)),
            ]),
        ]);
        self.send_message(CSID_AUDIO, 0, MSG_DATA_AMF0, self.stream_id, &payload)
            .await
    }

    pub async fn send_h264_config(&mut self, sps: &[u8], pps: &[u8]) -> Result<(), String> {
        let tag = build_avc_decoder_config(sps, pps)?;
        self.send_message(CSID_VIDEO, 0, MSG_VIDEO, self.stream_id, &tag)
            .await
    }

    pub async fn send_h264_frame(
        &mut self,
        timestamp_ms: u32,
        keyframe: bool,
        nals: &[&[u8]],
    ) -> Result<(), String> {
        build_avc_video_tag_into(keyframe, nals, &mut self.tag_buf);
        let tag = std::mem::take(&mut self.tag_buf);
        let res = self
            .send_message(CSID_VIDEO, timestamp_ms, MSG_VIDEO, self.stream_id, &tag)
            .await;
        self.tag_buf = tag;
        res
    }

    pub async fn send_aac_config(&mut self, config: &[u8]) -> Result<(), String> {
        self.tag_buf.clear();
        self.tag_buf.reserve(2 + config.len());
        self.tag_buf.push(0xaf);
        self.tag_buf.push(0x00);
        self.tag_buf.extend_from_slice(config);
        let tag = std::mem::take(&mut self.tag_buf);
        let res = self
            .send_message(CSID_AUDIO, 0, MSG_AUDIO, self.stream_id, &tag)
            .await;
        self.tag_buf = tag;
        res
    }

    pub async fn send_aac_frame(&mut self, timestamp_ms: u32, data: &[u8]) -> Result<(), String> {
        self.tag_buf.clear();
        self.tag_buf.reserve(2 + data.len());
        self.tag_buf.push(0xaf);
        self.tag_buf.push(0x01);
        self.tag_buf.extend_from_slice(data);
        let tag = std::mem::take(&mut self.tag_buf);
        let res = self
            .send_message(CSID_AUDIO, timestamp_ms, MSG_AUDIO, self.stream_id, &tag)
            .await;
        self.tag_buf = tag;
        res
    }

    pub async fn send_raw_audio_tag(
        &mut self,
        timestamp_ms: u32,
        flv_tag: &[u8],
    ) -> Result<(), String> {
        self.send_message(CSID_AUDIO, timestamp_ms, MSG_AUDIO, self.stream_id, flv_tag)
            .await
    }

    pub async fn close(&mut self) -> Result<(), String> {
        if self.closed {
            return Ok(());
        }
        self.closed = true;
        let unpublish = amf0_encode_all(&[
            Amf0Value::String("FCUnpublish".to_string()),
            Amf0Value::Number(0.0),
            Amf0Value::Null,
            Amf0Value::String(self.stream_key.clone()),
        ]);
        let _ = self
            .send_message(CSID_COMMAND, 0, MSG_COMMAND_AMF0, 0, &unpublish)
            .await;
        let del_stream = amf0_encode_all(&[
            Amf0Value::String("deleteStream".to_string()),
            Amf0Value::Number(0.0),
            Amf0Value::Null,
            Amf0Value::Number(self.stream_id as f64),
        ]);
        let _ = self
            .send_message(CSID_COMMAND, 0, MSG_COMMAND_AMF0, 0, &del_stream)
            .await;
        self.transport.shutdown().await
    }
}

pub struct SyncRtmpPublisher {
    inner: Arc<tokio::sync::Mutex<RtmpPublisher>>,
}

impl SyncRtmpPublisher {
    pub fn connect(url: &str, stream_key: &str) -> Result<Self, String> {
        let rt = crate::shared_runtime().map_err(|e| e.to_string())?;
        let pub_conn = rt.block_on(RtmpPublisher::connect(url, stream_key))?;
        Ok(Self {
            inner: Arc::new(tokio::sync::Mutex::new(pub_conn)),
        })
    }

    pub fn send_metadata(
        &self,
        width: u32,
        height: u32,
        fps: f64,
        audio_rate: u32,
    ) -> Result<(), String> {
        let rt = crate::shared_runtime().map_err(|e| e.to_string())?;
        let inner = self.inner.clone();
        rt.block_on(async move {
            inner
                .lock()
                .await
                .send_metadata(width, height, fps, audio_rate)
                .await
        })
    }

    pub fn send_h264_config(&self, sps: &[u8], pps: &[u8]) -> Result<(), String> {
        let rt = crate::shared_runtime().map_err(|e| e.to_string())?;
        let inner = self.inner.clone();
        rt.block_on(async move { inner.lock().await.send_h264_config(sps, pps).await })
    }

    pub fn send_h264_frame(
        &self,
        timestamp_ms: u32,
        keyframe: bool,
        nals: &[&[u8]],
    ) -> Result<(), String> {
        let rt = crate::shared_runtime().map_err(|e| e.to_string())?;
        let inner = self.inner.clone();
        rt.block_on(async move {
            inner
                .lock()
                .await
                .send_h264_frame(timestamp_ms, keyframe, nals)
                .await
        })
    }

    pub fn send_aac_config(&self, config: &[u8]) -> Result<(), String> {
        let rt = crate::shared_runtime().map_err(|e| e.to_string())?;
        let inner = self.inner.clone();
        rt.block_on(async move { inner.lock().await.send_aac_config(config).await })
    }

    pub fn send_aac_frame(&self, timestamp_ms: u32, data: &[u8]) -> Result<(), String> {
        let rt = crate::shared_runtime().map_err(|e| e.to_string())?;
        let inner = self.inner.clone();
        rt.block_on(async move { inner.lock().await.send_aac_frame(timestamp_ms, data).await })
    }

    pub fn close(&self) -> Result<(), String> {
        let rt = crate::shared_runtime().map_err(|e| e.to_string())?;
        let inner = self.inner.clone();
        rt.block_on(async move { inner.lock().await.close().await })
    }
}
