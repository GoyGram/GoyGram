use md5::{Digest as _, Md5};
use sha1::Sha1;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr};
use subtle::ConstantTimeEq;

pub(crate) const STUN_MAGIC_COOKIE: u32 = 0x2112_A442;
pub(crate) const STUN_FINGERPRINT_XOR: u32 = 0x5354_554E;

pub(crate) const STUN_BINDING_REQUEST: u16 = 0x0001;
pub(crate) const STUN_BINDING_RESPONSE: u16 = 0x0101;
pub(crate) const STUN_BINDING_ERROR: u16 = 0x0111;

pub(crate) const TURN_ALLOCATE_REQUEST: u16 = 0x0003;
pub(crate) const TURN_ALLOCATE_RESPONSE: u16 = 0x0103;
pub(crate) const TURN_ALLOCATE_ERROR: u16 = 0x0113;

pub(crate) const TURN_REFRESH_REQUEST: u16 = 0x0004;
pub(crate) const TURN_REFRESH_RESPONSE: u16 = 0x0104;
pub(crate) const TURN_REFRESH_ERROR: u16 = 0x0114;

pub(crate) const TURN_SEND_INDICATION: u16 = 0x0016;
pub(crate) const TURN_DATA_INDICATION: u16 = 0x0017;

pub(crate) const TURN_CREATE_PERMISSION_REQUEST: u16 = 0x0008;
pub(crate) const TURN_CREATE_PERMISSION_RESPONSE: u16 = 0x0108;
pub(crate) const TURN_CREATE_PERMISSION_ERROR: u16 = 0x0118;

pub(crate) const TURN_CHANNEL_BIND_REQUEST: u16 = 0x0009;
pub(crate) const TURN_CHANNEL_BIND_RESPONSE: u16 = 0x0109;
pub(crate) const TURN_CHANNEL_BIND_ERROR: u16 = 0x0119;

const ATTR_MAPPED_ADDRESS: u16 = 0x0001;
const ATTR_USERNAME: u16 = 0x0006;
const ATTR_MESSAGE_INTEGRITY: u16 = 0x0008;
const ATTR_ERROR_CODE: u16 = 0x0009;
const ATTR_CHANNEL_NUMBER: u16 = 0x000C;
const ATTR_XOR_PEER_ADDRESS: u16 = 0x0012;
const ATTR_REALM: u16 = 0x0014;
const ATTR_NONCE: u16 = 0x0015;
const ATTR_XOR_RELAYED_ADDRESS: u16 = 0x0016;
const ATTR_REQUESTED_TRANSPORT: u16 = 0x0019;
const ATTR_XOR_MAPPED_ADDRESS: u16 = 0x0020;
const ATTR_PRIORITY: u16 = 0x0024;
const ATTR_USE_CANDIDATE: u16 = 0x0025;
const ATTR_FINGERPRINT: u16 = 0x8028;
const ATTR_ICE_CONTROLLED: u16 = 0x8029;
const ATTR_ICE_CONTROLLING: u16 = 0x802A;

const CRC32_TABLE: [u32; 256] = {
    let mut table = [0u32; 256];
    let mut i = 0usize;
    while i < 256 {
        let mut c = i as u32;
        let mut j = 0usize;
        while j < 8 {
            if (c & 1) != 0 {
                c = 0xEDB8_8320 ^ (c >> 1);
            } else {
                c >>= 1;
            }
            j += 1;
        }
        table[i] = c;
        i += 1;
    }
    table
};

pub(crate) fn crc32_ieee(data: &[u8]) -> u32 {
    let mut crc = 0xFFFF_FFFFu32;
    for &b in data {
        let idx = ((crc ^ (b as u32)) & 0xFF) as usize;
        crc = (crc >> 8) ^ CRC32_TABLE[idx];
    }
    !crc
}

pub(crate) fn hmac_sha1(key: &[u8], data: &[u8]) -> [u8; 20] {
    hmac_sha1_parts(key, &[data])
}

pub(crate) fn hmac_sha1_parts(key: &[u8], parts: &[&[u8]]) -> [u8; 20] {
    let mut block = [0u8; 64];
    if key.len() > 64 {
        let digest = Sha1::digest(key);
        block[..20].copy_from_slice(&digest);
    } else {
        block[..key.len()].copy_from_slice(key);
    }
    let mut ipad = [0x36u8; 64];
    let mut opad = [0x5Cu8; 64];
    for i in 0..64 {
        ipad[i] ^= block[i];
        opad[i] ^= block[i];
    }
    let mut inner = Sha1::new();
    inner.update(ipad);
    for p in parts {
        inner.update(p);
    }
    let inner_hash = inner.finalize();
    let mut outer = Sha1::new();
    outer.update(opad);
    outer.update(inner_hash);
    outer.finalize().into()
}

pub(crate) fn is_stun(packet: &[u8]) -> bool {
    if packet.len() < 20 || (packet[0] & 0xC0) != 0 {
        return false;
    }
    let cookie = u32::from_be_bytes([packet[4], packet[5], packet[6], packet[7]]);
    if cookie != STUN_MAGIC_COOKIE {
        return false;
    }
    let msg_len = u16::from_be_bytes([packet[2], packet[3]]) as usize;
    (msg_len & 3) == 0 && 20 + msg_len <= packet.len()
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct StunMessage {
    pub msg_type: u16,
    pub tx_id: [u8; 12],
    pub username: Option<String>,
    pub xor_mapped_addr: Option<SocketAddr>,
    pub xor_relayed_addr: Option<SocketAddr>,
    pub realm: Option<String>,
    pub nonce: Option<String>,
    pub priority: Option<u32>,
    pub use_candidate: bool,
    pub error_code: Option<u16>,
}

fn parse_xor_addr(val: &[u8], tx_id: &[u8; 12]) -> Result<SocketAddr, &'static str> {
    if val.len() < 8 {
        return Err("STUN XOR address too short");
    }
    let family = val[1];
    let xport = u16::from_be_bytes([val[2], val[3]]) ^ ((STUN_MAGIC_COOKIE >> 16) as u16);
    match family {
        0x01 => {
            let cookie = STUN_MAGIC_COOKIE.to_be_bytes();
            let ip = Ipv4Addr::new(
                val[4] ^ cookie[0],
                val[5] ^ cookie[1],
                val[6] ^ cookie[2],
                val[7] ^ cookie[3],
            );
            Ok(SocketAddr::new(IpAddr::V4(ip), xport))
        }
        0x02 => {
            if val.len() < 20 {
                return Err("STUN XOR IPv6 address too short");
            }
            let cookie = STUN_MAGIC_COOKIE.to_be_bytes();
            let mut octets = [0u8; 16];
            for i in 0..4 {
                octets[i] = val[4 + i] ^ cookie[i];
            }
            for i in 0..12 {
                octets[4 + i] = val[8 + i] ^ tx_id[i];
            }
            Ok(SocketAddr::new(IpAddr::V6(Ipv6Addr::from(octets)), xport))
        }
        _ => Err("unsupported STUN address family"),
    }
}

fn parse_mapped_addr(val: &[u8]) -> Result<SocketAddr, &'static str> {
    if val.len() < 8 {
        return Err("STUN mapped address too short");
    }
    let family = val[1];
    let port = u16::from_be_bytes([val[2], val[3]]);
    match family {
        0x01 => Ok(SocketAddr::new(
            IpAddr::V4(Ipv4Addr::new(val[4], val[5], val[6], val[7])),
            port,
        )),
        0x02 => {
            if val.len() < 20 {
                return Err("STUN mapped IPv6 address too short");
            }
            let octets: [u8; 16] = val[4..20].try_into().unwrap();
            Ok(SocketAddr::new(IpAddr::V6(Ipv6Addr::from(octets)), port))
        }
        _ => Err("unsupported STUN address family"),
    }
}

pub(crate) fn parse_stun(
    packet: &[u8],
    integrity_key: Option<&[u8]>,
) -> Result<StunMessage, &'static str> {
    if packet.len() < 20 {
        return Err("STUN packet too short");
    }
    if (packet[0] & 0xC0) != 0 {
        return Err("invalid STUN leading bits");
    }
    let cookie = u32::from_be_bytes([packet[4], packet[5], packet[6], packet[7]]);
    if cookie != STUN_MAGIC_COOKIE {
        return Err("invalid STUN magic cookie");
    }
    let msg_type = u16::from_be_bytes([packet[0], packet[1]]);
    let msg_len = u16::from_be_bytes([packet[2], packet[3]]) as usize;
    if (msg_len & 3) != 0 || 20 + msg_len > packet.len() {
        return Err("invalid STUN message length");
    }
    let mut tx_id = [0u8; 12];
    tx_id.copy_from_slice(&packet[8..20]);

    let mut msg = StunMessage {
        msg_type,
        tx_id,
        username: None,
        xor_mapped_addr: None,
        xor_relayed_addr: None,
        realm: None,
        nonce: None,
        priority: None,
        use_candidate: false,
        error_code: None,
    };

    let mut integrity_checked = false;
    let mut pos = 20usize;
    let end = 20 + msg_len;
    while pos < end {
        if pos + 4 > end {
            return Err("truncated STUN attribute header");
        }
        let attr_type = u16::from_be_bytes([packet[pos], packet[pos + 1]]);
        let attr_len = u16::from_be_bytes([packet[pos + 2], packet[pos + 3]]) as usize;
        let val_start = pos + 4;
        let val_end = val_start + attr_len;
        if val_end > end {
            return Err("truncated STUN attribute value");
        }
        let val = &packet[val_start..val_end];
        let padded = (attr_len + 3) & !3;
        let next_pos = val_start + padded;
        if next_pos > end {
            return Err("truncated STUN attribute padding");
        }

        match attr_type {
            ATTR_FINGERPRINT => {
                if attr_len != 4 {
                    return Err("invalid STUN FINGERPRINT length");
                }
                let expected = crc32_ieee(&packet[..pos]) ^ STUN_FINGERPRINT_XOR;
                let expected_bytes = expected.to_be_bytes();
                if !bool::from(expected_bytes.ct_eq(val)) {
                    return Err("STUN FINGERPRINT mismatch");
                }
            }
            ATTR_MESSAGE_INTEGRITY => {
                if attr_len != 20 {
                    return Err("invalid STUN MESSAGE-INTEGRITY length");
                }
                if let Some(key) = integrity_key {
                    let adjusted_len = (pos + 24 - 20) as u16;
                    let len_be = adjusted_len.to_be_bytes();
                    let computed = hmac_sha1_parts(
                        key,
                        &[&packet[0..2], &len_be, &packet[4..20], &packet[20..pos]],
                    );
                    if !bool::from(computed.ct_eq(val)) {
                        return Err("STUN MESSAGE-INTEGRITY mismatch");
                    }
                    integrity_checked = true;
                }
            }
            ATTR_USERNAME => {
                let s = std::str::from_utf8(val).map_err(|_| "invalid UTF-8 in STUN USERNAME")?;
                msg.username = Some(s.to_owned());
            }
            ATTR_REALM => {
                let s = std::str::from_utf8(val).map_err(|_| "invalid UTF-8 in STUN REALM")?;
                msg.realm = Some(s.to_owned());
            }
            ATTR_NONCE => {
                let s = std::str::from_utf8(val).map_err(|_| "invalid UTF-8 in STUN NONCE")?;
                msg.nonce = Some(s.to_owned());
            }
            ATTR_XOR_MAPPED_ADDRESS => {
                msg.xor_mapped_addr = Some(parse_xor_addr(val, &tx_id)?);
            }
            ATTR_MAPPED_ADDRESS => {
                if msg.xor_mapped_addr.is_none() {
                    msg.xor_mapped_addr = Some(parse_mapped_addr(val)?);
                }
            }
            ATTR_XOR_RELAYED_ADDRESS => {
                msg.xor_relayed_addr = Some(parse_xor_addr(val, &tx_id)?);
            }
            ATTR_PRIORITY => {
                if attr_len != 4 {
                    return Err("invalid STUN PRIORITY length");
                }
                msg.priority = Some(u32::from_be_bytes([val[0], val[1], val[2], val[3]]));
            }
            ATTR_USE_CANDIDATE => {
                msg.use_candidate = true;
            }
            ATTR_ERROR_CODE => {
                if attr_len < 4 {
                    return Err("invalid STUN ERROR-CODE length");
                }
                let class = (val[2] & 0x07) as u16;
                let number = val[3] as u16;
                msg.error_code = Some(class * 100 + number);
            }
            _ => {}
        }
        pos = next_pos;
    }

    if integrity_key.is_some() && !integrity_checked {
        return Err("missing STUN MESSAGE-INTEGRITY");
    }
    Ok(msg)
}

fn start_stun(msg_type: u16, tx_id: [u8; 12], out: &mut Vec<u8>) {
    out.clear();
    out.reserve(128);
    out.extend_from_slice(&msg_type.to_be_bytes());
    out.extend_from_slice(&0u16.to_be_bytes());
    out.extend_from_slice(&STUN_MAGIC_COOKIE.to_be_bytes());
    out.extend_from_slice(&tx_id);
}

fn push_attr(out: &mut Vec<u8>, attr_type: u16, val: &[u8]) {
    out.extend_from_slice(&attr_type.to_be_bytes());
    out.extend_from_slice(&(val.len() as u16).to_be_bytes());
    out.extend_from_slice(val);
    let pad = (4 - (val.len() & 3)) & 3;
    for _ in 0..pad {
        out.push(0);
    }
}

fn push_xor_addr(out: &mut Vec<u8>, attr_type: u16, addr: SocketAddr, tx_id: &[u8; 12]) {
    let xport = addr.port() ^ ((STUN_MAGIC_COOKIE >> 16) as u16);
    let cookie = STUN_MAGIC_COOKIE.to_be_bytes();
    match addr.ip() {
        IpAddr::V4(ip) => {
            let oct = ip.octets();
            let buf = [
                0x00,
                0x01,
                (xport >> 8) as u8,
                (xport & 0xFF) as u8,
                oct[0] ^ cookie[0],
                oct[1] ^ cookie[1],
                oct[2] ^ cookie[2],
                oct[3] ^ cookie[3],
            ];
            push_attr(out, attr_type, &buf);
        }
        IpAddr::V6(ip) => {
            let oct = ip.octets();
            let mut buf = [0u8; 20];
            buf[1] = 0x02;
            buf[2] = (xport >> 8) as u8;
            buf[3] = (xport & 0xFF) as u8;
            for i in 0..4 {
                buf[4 + i] = oct[i] ^ cookie[i];
            }
            for i in 0..12 {
                buf[8 + i] = oct[4 + i] ^ tx_id[i];
            }
            push_attr(out, attr_type, &buf);
        }
    }
}

fn finish_stun(out: &mut Vec<u8>, integrity_key: Option<&[u8]>) {
    if let Some(key) = integrity_key {
        let len_with_mi = (out.len() - 20 + 24) as u16;
        out[2..4].copy_from_slice(&len_with_mi.to_be_bytes());
        let mac = hmac_sha1(key, out);
        push_attr(out, ATTR_MESSAGE_INTEGRITY, &mac);
    }
    let len_with_fp = (out.len() - 20 + 8) as u16;
    out[2..4].copy_from_slice(&len_with_fp.to_be_bytes());
    let fp = crc32_ieee(out) ^ STUN_FINGERPRINT_XOR;
    push_attr(out, ATTR_FINGERPRINT, &fp.to_be_bytes());
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn build_binding_request(
    tx_id: [u8; 12],
    username: Option<&str>,
    ice_pwd: Option<&str>,
    priority: u32,
    controlling: bool,
    tie_breaker: u64,
    use_candidate: bool,
    out: &mut Vec<u8>,
) {
    start_stun(STUN_BINDING_REQUEST, tx_id, out);
    if let Some(u) = username {
        push_attr(out, ATTR_USERNAME, u.as_bytes());
    }
    push_attr(out, ATTR_PRIORITY, &priority.to_be_bytes());
    if controlling {
        push_attr(out, ATTR_ICE_CONTROLLING, &tie_breaker.to_be_bytes());
    } else {
        push_attr(out, ATTR_ICE_CONTROLLED, &tie_breaker.to_be_bytes());
    }
    if use_candidate {
        push_attr(out, ATTR_USE_CANDIDATE, &[]);
    }
    finish_stun(out, ice_pwd.map(str::as_bytes));
}

pub(crate) fn build_binding_response(
    tx_id: [u8; 12],
    peer: SocketAddr,
    ice_pwd: Option<&str>,
    out: &mut Vec<u8>,
) {
    start_stun(STUN_BINDING_RESPONSE, tx_id, out);
    push_xor_addr(out, ATTR_XOR_MAPPED_ADDRESS, peer, &tx_id);
    finish_stun(out, ice_pwd.map(str::as_bytes));
}

pub(crate) fn turn_long_term_key(username: &str, realm: &str, password: &str) -> [u8; 16] {
    let mut h = Md5::new();
    h.update(username.as_bytes());
    h.update(b":");
    h.update(realm.as_bytes());
    h.update(b":");
    h.update(password.as_bytes());
    h.finalize().into()
}

pub(crate) fn build_turn_allocate(
    tx_id: [u8; 12],
    username: Option<&str>,
    realm: Option<&str>,
    nonce: Option<&str>,
    long_term_key: Option<&[u8; 16]>,
    out: &mut Vec<u8>,
) {
    start_stun(TURN_ALLOCATE_REQUEST, tx_id, out);
    push_attr(out, ATTR_REQUESTED_TRANSPORT, &[17, 0, 0, 0]);
    if let Some(u) = username {
        push_attr(out, ATTR_USERNAME, u.as_bytes());
    }
    if let Some(r) = realm {
        push_attr(out, ATTR_REALM, r.as_bytes());
    }
    if let Some(n) = nonce {
        push_attr(out, ATTR_NONCE, n.as_bytes());
    }
    finish_stun(out, long_term_key.map(|k| k.as_slice()));
}

pub(crate) fn build_turn_create_permission(
    tx_id: [u8; 12],
    peer: SocketAddr,
    username: &str,
    realm: &str,
    nonce: &str,
    long_term_key: &[u8; 16],
    out: &mut Vec<u8>,
) {
    start_stun(TURN_CREATE_PERMISSION_REQUEST, tx_id, out);
    push_xor_addr(out, ATTR_XOR_PEER_ADDRESS, peer, &tx_id);
    push_attr(out, ATTR_USERNAME, username.as_bytes());
    push_attr(out, ATTR_REALM, realm.as_bytes());
    push_attr(out, ATTR_NONCE, nonce.as_bytes());
    finish_stun(out, Some(long_term_key.as_slice()));
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn build_turn_channel_bind(
    tx_id: [u8; 12],
    channel: u16,
    peer: SocketAddr,
    username: &str,
    realm: &str,
    nonce: &str,
    long_term_key: &[u8; 16],
    out: &mut Vec<u8>,
) {
    start_stun(TURN_CHANNEL_BIND_REQUEST, tx_id, out);
    let ch = [((channel >> 8) as u8), ((channel & 0xFF) as u8), 0, 0];
    push_attr(out, ATTR_CHANNEL_NUMBER, &ch);
    push_xor_addr(out, ATTR_XOR_PEER_ADDRESS, peer, &tx_id);
    push_attr(out, ATTR_USERNAME, username.as_bytes());
    push_attr(out, ATTR_REALM, realm.as_bytes());
    push_attr(out, ATTR_NONCE, nonce.as_bytes());
    finish_stun(out, Some(long_term_key.as_slice()));
}

pub(crate) fn wrap_channel_data(channel: u16, payload: &[u8], out: &mut Vec<u8>) {
    out.clear();
    out.reserve(4 + payload.len());
    out.extend_from_slice(&channel.to_be_bytes());
    out.extend_from_slice(&(payload.len() as u16).to_be_bytes());
    out.extend_from_slice(payload);
}

pub(crate) fn unwrap_channel_data(packet: &[u8]) -> Option<(u16, &[u8])> {
    if packet.len() < 4 {
        return None;
    }
    let ch = u16::from_be_bytes([packet[0], packet[1]]);
    if !(0x4000..=0x7FFF).contains(&ch) {
        return None;
    }
    let len = u16::from_be_bytes([packet[2], packet[3]]) as usize;
    if 4 + len > packet.len() {
        return None;
    }
    Some((ch, &packet[4..4 + len]))
}
