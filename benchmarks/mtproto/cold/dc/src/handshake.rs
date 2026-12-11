use crate::wire::{
    Cursor, invalid, message_id, put_bytes, read_frame, u32s, u64s, unix, write_frame,
};
use grammers_crypto::aes::{ige_decrypt, ige_encrypt};
use num_bigint::BigUint;
use rand_core_06::OsRng;
use rsa::{RsaPrivateKey, traits::PublicKeyParts};
use sha1::{Digest, Sha1};
use sha2::Sha256;
use std::{io, net::TcpStream, sync::Mutex, thread, time::Duration};
use subtle::ConstantTimeEq;

const REQ_PQ: u32 = 0x60469778;
const REQ_PQ_MULTI: u32 = 0xbe7e8ef1;
const RES_PQ: u32 = 0x05162463;
const REQ_DH_PARAMS: u32 = 0xd712e4be;
const PQ_INNER: u32 = 0x83c95aec;
const PQ_INNER_DC: u32 = 0xa9f55f95;
const SERVER_DH_INNER: u32 = 0xb5890dba;
const SERVER_DH_PARAMS_OK: u32 = 0xd0e8075c;
const SET_CLIENT_DH: u32 = 0xf5045f1f;
const CLIENT_DH_INNER: u32 = 0x6643b654;
const DH_GEN_OK: u32 = 0x3bcbf734;
const VECTOR: u32 = 0x1cb5c415;
const P: u64 = 1_229_739_323;
const Q: u64 = 1_402_015_859;
const PRIME: &str = "C71CAEB9C6B1C9048E6C522F70F13F73980D40238E3E21C14934D037563D930F48198A0AA7C14058229493D22530F4DBFA336F6E0AC925139543AED44CCE7C3720FD51F69458705AC68CD4FE6B6B13ABDC9746512969328454F18FAF8C595F642477FE96BB2A941D5BCD1D4AC8CC49880708FA9B378E3C4F3A9060BEE67CF9A4A4A695811051907E162753B56B0F6B410DBA74D8A84B2A14B3144E0EF1284754FD17ED950D5965B4B9DD46582DB1178D169C6BC465B0D6FF9CA3928FEF5B9AE4E418FC15E83EBEA0F87FA9FF5EED70050DED2849F47BF959D956850CE929851F0D8115F635B105EE2E4E15D04B2454BF6F4FADF034B10403119CD8E3B92FCC5B";

pub struct Identity {
    pub modulus: String,
    pub exponent: String,
    pub fingerprint: u64,
    key: RsaPrivateKey,
}

fn hash1(parts: &[&[u8]]) -> [u8; 20] {
    let mut h = Sha1::new();
    for part in parts {
        h.update(part);
    }
    h.finalize().into()
}

pub fn identity() -> io::Result<Identity> {
    let key = RsaPrivateKey::new(&mut OsRng, 2048)
        .map_err(|err| io::Error::other(format!("fixture RSA generation: {err}")))?;
    let modulus = key.n().to_bytes_be();
    let exponent = key.e().to_bytes_be();
    let mut fingerprint_input = Vec::new();
    put_bytes(&mut fingerprint_input, &modulus);
    put_bytes(&mut fingerprint_input, &exponent);
    let fingerprint = u64::from_le_bytes(hash1(&[&fingerprint_input])[12..].try_into().unwrap());
    Ok(Identity {
        modulus: hex::encode(modulus),
        exponent: hex::encode(exponent),
        fingerprint,
        key,
    })
}

fn plain_body(packet: &[u8]) -> io::Result<&[u8]> {
    let mut c = Cursor::new(packet);
    if c.u64()? != 0 || c.u64()? % 4 != 0 {
        return Err(invalid("fixture handshake plain header"));
    }
    let length = c.u32()? as usize;
    if length != c.rest.len() || length < 4 || length % 4 != 0 {
        return Err(invalid("fixture handshake body length"));
    }
    Ok(c.rest)
}

fn reply(
    stream: &mut TcpStream,
    previous: &mut u64,
    body: &[u8],
    delay: Duration,
) -> io::Result<()> {
    if !delay.is_zero() {
        thread::sleep(delay);
    }
    let mut packet = Vec::with_capacity(body.len() + 20);
    u64s(&mut packet, &[0, message_id(previous)]);
    u32s(&mut packet, &[body.len() as u32]);
    packet.extend_from_slice(body);
    write_frame(stream, &packet)
}

fn parse_number(bytes: &[u8], expected: u64) -> bool {
    bytes.len() <= 8 && bytes.iter().fold(0u64, |acc, n| (acc << 8) | u64::from(*n)) == expected
}

fn parse_factors(first: &[u8], second: &[u8]) -> bool {
    (parse_number(first, P) && parse_number(second, Q))
        || (parse_number(first, Q) && parse_number(second, P))
}

fn parse_pq(data: &[u8], nonce: &[u8], server_nonce: &[u8]) -> io::Result<([u8; 32], usize)> {
    let mut c = Cursor::new(data);
    let ctor = c.u32()?;
    if ctor != PQ_INNER && ctor != PQ_INNER_DC {
        return Err(invalid("fixture PQ inner constructor"));
    }
    if !parse_number(c.bytes()?, P * Q) || !parse_factors(c.bytes()?, c.bytes()?) {
        return Err(invalid("fixture PQ inner factor mismatch"));
    }
    if !bool::from(c.take(16)?.ct_eq(nonce)) || !bool::from(c.take(16)?.ct_eq(server_nonce)) {
        return Err(invalid("fixture PQ inner nonce mismatch"));
    }
    let next: [u8; 32] = c.take(32)?.try_into().unwrap();
    if ctor == PQ_INNER_DC {
        c.u32()?;
    }
    Ok((next, data.len() - c.rest.len()))
}

fn unpack_rsa(candidate: &[u8; 256], nonce: &[u8], server_nonce: &[u8]) -> io::Result<[u8; 32]> {
    if candidate[0] == 0 {
        let data = &candidate[21..];
        if let Ok((next, used)) = parse_pq(data, nonce, server_nonce) {
            if bool::from(hash1(&[&data[..used]]).ct_eq(&candidate[1..21])) {
                return Ok(next);
            }
        }
    }
    let mask = Sha256::digest(&candidate[32..]);
    let mut key = [0; 32];
    for i in 0..32 {
        key[i] = candidate[i] ^ mask[i];
    }
    let mut clear: [u8; 224] = candidate[32..].try_into().unwrap();
    ige_decrypt(&mut clear, &key, &[0; 32]);
    clear[..192].reverse();
    let mut h = Sha256::new();
    h.update(key);
    h.update(&clear[..192]);
    if !bool::from(h.finalize().ct_eq(&clear[192..])) {
        return Err(invalid("fixture RSA inner integrity"));
    }
    parse_pq(&clear[..192], nonce, server_nonce).map(|(next, _)| next)
}

fn decrypt_rsa(
    identity: &Identity,
    data: &[u8],
    nonce: &[u8],
    server_nonce: &[u8],
) -> io::Result<[u8; 32]> {
    if data.len() != 256 {
        return Err(invalid("fixture RSA block length"));
    }
    let ciphertext = rsa::BigUint::from_bytes_be(data);
    if &ciphertext >= identity.key.n() {
        return Err(invalid("fixture RSA block range"));
    }
    let decoded = rsa::hazmat::rsa_decrypt_and_check(&identity.key, Some(&mut OsRng), &ciphertext)
        .map_err(|_| invalid("fixture RSA private operation"))?
        .to_bytes_be();
    let mut candidate = [0; 256];
    candidate[256 - decoded.len()..].copy_from_slice(&decoded);
    unpack_rsa(&candidate, nonce, server_nonce)
}

fn temporary(next: &[u8; 32], server: &[u8; 16]) -> ([u8; 32], [u8; 32]) {
    let a = hash1(&[next, server]);
    let b = hash1(&[server, next]);
    let c = hash1(&[next, next]);
    let mut key = [0; 32];
    let mut iv = [0; 32];
    key[..20].copy_from_slice(&a);
    key[20..].copy_from_slice(&b[..12]);
    iv[..8].copy_from_slice(&b[12..]);
    iv[8..28].copy_from_slice(&c);
    iv[28..].copy_from_slice(&next[..4]);
    (key, iv)
}

fn pad_big(value: &BigUint) -> io::Result<[u8; 256]> {
    let n = value.to_bytes_be();
    if n.len() > 256 {
        return Err(invalid("fixture DH length"));
    }
    let mut out = [0u8; 256];
    out[256 - n.len()..].copy_from_slice(&n);
    Ok(out)
}

fn checked_public(value: &BigUint, prime: &BigUint) -> bool {
    let minimum = BigUint::from(1u8) << 1984usize;
    value > &minimum && value < &(prime - minimum)
}

pub type DhPool = Mutex<Vec<(BigUint, BigUint)>>;

pub fn prepare_pool(count: usize) -> DhPool {
    let prime = BigUint::parse_bytes(PRIME.as_bytes(), 16).unwrap();
    Mutex::new((0..count).map(|_| server_dh(&prime)).collect())
}

fn server_dh(prime: &BigUint) -> (BigUint, BigUint) {
    let generator = BigUint::from(3u8);
    loop {
        let mut random = [0u8; 256];
        rand::fill(&mut random);
        let secret = BigUint::from_bytes_be(&random);
        if secret <= BigUint::from(1u8) || &secret >= prime {
            continue;
        }
        let public = generator.modpow(&secret, prime);
        if checked_public(&public, prime) {
            return (secret, public);
        }
    }
}

pub fn negotiate(
    stream: &mut TcpStream,
    identity: &Identity,
    delay: Duration,
    prepared: Option<&DhPool>,
    packet: Vec<u8>,
    register: impl FnOnce([u8; 256], [u8; 8]),
) -> io::Result<([u8; 256], [u8; 8])> {
    if !stream.local_addr()?.ip().is_loopback() || !stream.peer_addr()?.ip().is_loopback() {
        return Err(invalid("benchmark handshake is loopback only"));
    }
    let mut last_id = 0;
    let mut c = Cursor::new(plain_body(&packet)?);
    if !matches!(c.u32()?, REQ_PQ | REQ_PQ_MULTI) || c.rest.len() != 16 {
        return Err(invalid("fixture expected req_pq"));
    }
    let nonce: [u8; 16] = c.take(16)?.try_into().unwrap();
    let server_nonce: [u8; 16] = rand::random();
    let mut out = Vec::with_capacity(360);
    u32s(&mut out, &[RES_PQ]);
    out.extend_from_slice(&nonce);
    out.extend_from_slice(&server_nonce);
    put_bytes(&mut out, &(P * Q).to_be_bytes());
    u32s(&mut out, &[VECTOR, 1]);
    u64s(&mut out, &[identity.fingerprint]);
    reply(stream, &mut last_id, &out, delay)?;

    let packet = read_frame(stream)?;
    let mut c = Cursor::new(plain_body(&packet)?);
    if c.u32()? != REQ_DH_PARAMS
        || !bool::from(c.take(16)?.ct_eq(&nonce))
        || !bool::from(c.take(16)?.ct_eq(&server_nonce))
        || !parse_factors(c.bytes()?, c.bytes()?)
        || c.u64()? != identity.fingerprint
    {
        return Err(invalid("fixture expected req_DH_params"));
    }
    let encrypted = c.bytes()?;
    if !c.rest.is_empty() {
        return Err(invalid("fixture unexpected DH params tail"));
    }
    let new_nonce = decrypt_rsa(identity, encrypted, &nonce, &server_nonce)?;
    let (key, iv) = temporary(&new_nonce, &server_nonce);
    let prime = BigUint::parse_bytes(PRIME.as_bytes(), 16).unwrap();
    let (secret, public) = match prepared {
        Some(pool) => pool
            .lock()
            .map_err(|_| invalid("fixture DH pool lock"))?
            .pop()
            .ok_or_else(|| invalid("fixture DH pool exhausted"))?,
        None => server_dh(&prime),
    };
    let mut inner = Vec::with_capacity(560);
    u32s(&mut inner, &[SERVER_DH_INNER]);
    inner.extend_from_slice(&nonce);
    inner.extend_from_slice(&server_nonce);
    u32s(&mut inner, &[3]);
    put_bytes(&mut inner, &pad_big(&prime)?);
    put_bytes(&mut inner, &pad_big(&public)?);
    u32s(&mut inner, &[unix() as u32]);
    let mut sealed = hash1(&[&inner]).to_vec();
    sealed.extend_from_slice(&inner);
    let pad = (16 - sealed.len() % 16) % 16;
    let mut scratch = [0u8; 16];
    rand::fill(&mut scratch[..pad]);
    sealed.extend_from_slice(&scratch[..pad]);
    ige_encrypt(&mut sealed, &key, &iv);
    out.clear();
    u32s(&mut out, &[SERVER_DH_PARAMS_OK]);
    out.extend_from_slice(&nonce);
    out.extend_from_slice(&server_nonce);
    put_bytes(&mut out, &sealed);
    reply(stream, &mut last_id, &out, delay)?;

    let packet = read_frame(stream)?;
    let mut c = Cursor::new(plain_body(&packet)?);
    if c.u32()? != SET_CLIENT_DH
        || !bool::from(c.take(16)?.ct_eq(&nonce))
        || !bool::from(c.take(16)?.ct_eq(&server_nonce))
    {
        return Err(invalid("fixture expected set_client_DH_params"));
    }
    let mut encrypted = c.bytes()?.to_vec();
    if !c.rest.is_empty()
        || encrypted.len() < 36
        || encrypted.len() > 512
        || encrypted.len() % 16 != 0
    {
        return Err(invalid("fixture invalid client DH block length"));
    }
    ige_decrypt(&mut encrypted, &key, &iv);
    let data = &encrypted[20..];
    let mut c = Cursor::new(data);
    if c.u32()? != CLIENT_DH_INNER
        || !bool::from(c.take(16)?.ct_eq(&nonce))
        || !bool::from(c.take(16)?.ct_eq(&server_nonce))
    {
        return Err(invalid("fixture client DH inner header"));
    }
    c.u64()?;
    let public = c.bytes()?;
    if public.is_empty()
        || public.len() > 256
        || c.rest.len() > 15
        || !bool::from(hash1(&[&data[..data.len() - c.rest.len()]]).ct_eq(&encrypted[..20]))
    {
        return Err(invalid("fixture client DH integrity"));
    }
    let client_public = BigUint::from_bytes_be(public);
    if !checked_public(&client_public, &prime) {
        return Err(invalid("fixture client DH public range"));
    }
    let auth_key = pad_big(&client_public.modpow(&secret, &prime))?;
    let auth_hash = hash1(&[&auth_key]);
    let confirm = hash1(&[&new_nonce, &[1], &auth_hash[..8]]);
    out.clear();
    u32s(&mut out, &[DH_GEN_OK]);
    out.extend_from_slice(&nonce);
    out.extend_from_slice(&server_nonce);
    out.extend_from_slice(&confirm[4..]);
    let salt = std::array::from_fn(|i| new_nonce[i] ^ server_nonce[i]);
    register(auth_key, salt);
    reply(stream, &mut last_id, &out, delay)?;
    Ok((auth_key, salt))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_trailing_plain_bytes_and_bad_id() {
        let mut packet = Vec::new();
        u64s(&mut packet, &[0, 4]);
        u32s(&mut packet, &[4, REQ_PQ]);
        assert_eq!(plain_body(&packet).unwrap(), REQ_PQ.to_le_bytes());
        packet[8] = 3;
        assert!(plain_body(&packet).is_err());
        packet[8] = 4;
        packet.extend_from_slice(&[0; 4]);
        assert!(plain_body(&packet).is_err());
    }

    #[test]
    fn verifies_legacy_fixture_rsa_payload_hash_and_nonces() {
        let nonce = [7; 16];
        let server = [11; 16];
        let new_nonce = [19; 32];
        let mut body = Vec::new();
        u32s(&mut body, &[PQ_INNER]);
        for n in [P * Q, P, Q] {
            put_bytes(&mut body, &n.to_be_bytes());
        }
        body.extend_from_slice(&nonce);
        body.extend_from_slice(&server);
        body.extend_from_slice(&new_nonce);
        let mut candidate = [0u8; 256];
        candidate[1..21].copy_from_slice(&hash1(&[&body]));
        candidate[21..21 + body.len()].copy_from_slice(&body);
        assert_eq!(unpack_rsa(&candidate, &nonce, &server).unwrap(), new_nonce);
        assert!(unpack_rsa(&candidate, &[8; 16], &server).is_err());
        candidate[1] ^= 1;
        assert!(unpack_rsa(&candidate, &nonce, &server).is_err());
    }

    #[test]
    fn verifies_modern_fixture_rsa_payload_integrity() {
        let nonce = [7; 16];
        let server = [11; 16];
        let new_nonce = [20; 32];
        let key = [5; 32];
        let mut padded = Vec::new();
        u32s(&mut padded, &[PQ_INNER_DC]);
        for n in [P * Q, P, Q] {
            put_bytes(&mut padded, &n.to_be_bytes());
        }
        padded.extend_from_slice(&nonce);
        padded.extend_from_slice(&server);
        padded.extend_from_slice(&new_nonce);
        u32s(&mut padded, &[2]);
        padded.resize(192, 0x42);
        let mut hasher = Sha256::new();
        hasher.update(key);
        hasher.update(&padded);
        padded.reverse();
        padded.extend_from_slice(&hasher.finalize());
        ige_encrypt(&mut padded, &key, &[0; 32]);
        let mask = Sha256::digest(&padded);
        let mut candidate = [0; 256];
        for i in 0..32 {
            candidate[i] = key[i] ^ mask[i];
        }
        candidate[32..].copy_from_slice(&padded);
        assert_eq!(unpack_rsa(&candidate, &nonce, &server).unwrap(), new_nonce);
        candidate[33] ^= 1;
        assert!(unpack_rsa(&candidate, &nonce, &server).is_err());
    }
}
