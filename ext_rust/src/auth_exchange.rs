use crate::{aes_ige::aes_ige_impl, handshake};
use crypto_bigint::{
    modular::{FixedMontyForm, FixedMontyParams},
    Odd, U2048,
};
use sha1::{Digest, Sha1};
use sha2::Sha256;
use std::{collections::HashMap, sync::Arc, time::Instant};
use subtle::ConstantTimeEq;
use zeroize::Zeroizing;

type Result<T> = std::result::Result<T, &'static str>;

fn random(bytes: &mut [u8]) -> Result<()> {
    getrandom::fill(bytes).map_err(|_| "MTProto randomness unavailable")
}

fn sha1(parts: &[&[u8]]) -> [u8; 20] {
    let mut hash = Sha1::new();
    for part in parts {
        hash.update(part);
    }
    hash.finalize().into()
}

struct Reader<'a>(&'a [u8]);
impl<'a> Reader<'a> {
    fn take(&mut self, n: usize) -> Result<&'a [u8]> {
        let (field, rest) = self
            .0
            .split_at_checked(n)
            .ok_or("truncated authorization response")?;
        self.0 = rest;
        Ok(field)
    }
    fn expect(&mut self, value: &[u8]) -> Result<()> {
        if !bool::from(self.take(value.len())?.ct_eq(value)) {
            return Err("unexpected authorization field");
        }
        Ok(())
    }
    fn int(&mut self) -> Result<u32> {
        Ok(u32::from_le_bytes(self.take(4)?.try_into().unwrap()))
    }
    fn bytes(&mut self) -> Result<&'a [u8]> {
        let (n, prefix) = match self.take(1)?[0] {
            255 => return Err("invalid TL length"),
            254 => {
                let b = self.take(3)?;
                (u32::from_le_bytes([b[0], b[1], b[2], 0]) as usize, 4)
            }
            n => (n as usize, 1),
        };
        let bytes = self.take(n)?;
        self.take((n + prefix).next_multiple_of(4) - n - prefix)?;
        Ok(bytes)
    }
    fn end(&self) -> Result<()> {
        if self.0.is_empty() {
            Ok(())
        } else {
            Err("trailing authorization data")
        }
    }
}

fn put(out: &mut Vec<u8>, bytes: &[u8]) {
    if bytes.len() < 254 {
        out.push(bytes.len() as u8)
    } else {
        out.push(254);
        out.extend_from_slice(&(bytes.len() as u32).to_le_bytes()[..3]);
    }
    out.extend_from_slice(bytes);
    out.resize(out.len().next_multiple_of(4), 0);
}

fn rsa_pad(inner: &[u8], modulus: &[u8]) -> Result<[u8; 256]> {
    if inner.len() > 144 || modulus.len() != 256 || modulus[0] < 128 {
        return Err("invalid RSA parameters");
    }
    let n = U2048::from_be_slice(modulus);
    let odd: Odd<U2048> = Option::from(Odd::new(n)).ok_or("invalid RSA modulus")?;
    let params = FixedMontyParams::new_vartime(odd);
    for _ in 0..32 {
        let mut clear = Zeroizing::new([0u8; 224]);
        clear[..inner.len()].copy_from_slice(inner);
        random(&mut clear[inner.len()..192])?;
        let mut key = Zeroizing::new([0u8; 32]);
        random(&mut *key)?;
        let digest = Sha256::new()
            .chain_update(*key)
            .chain_update(&clear[..192])
            .finalize();
        clear[192..].copy_from_slice(&digest);
        clear[..192].reverse();
        let encrypted = aes_ige_impl(&*clear, &*key, &[0; 32], 1)?;
        let mask = Sha256::digest(&encrypted);
        let mut block = [0u8; 256];
        for i in 0..32 {
            block[i] = key[i] ^ mask[i];
        }
        block[32..].copy_from_slice(&encrypted);
        let m = U2048::from_be_slice(&block);
        if m < n {
            let c = FixedMontyForm::new(&m, &params)
                .pow_vartime(&U2048::from(65537u32))
                .retrieve();
            return Ok(c.to_be_bytes().into());
        }
    }
    Err("RSA padding attempts exhausted")
}

pub(crate) enum Step {
    Send(Vec<u8>),
    Done(Zeroizing<[u8; 256]>, [u8; 8], u64),
}
enum Stage {
    Pq,
    Dh,
    Confirm,
    Finished,
}
pub(crate) struct Exchange {
    keys: Arc<HashMap<i64, Vec<u8>>>,
    dc: i16,
    stage: Stage,
    nonce: [u8; 16],
    server: [u8; 16],
    new_nonce: Zeroizing<[u8; 32]>,
    key: Zeroizing<[u8; 256]>,
    group: Option<(U2048, U2048, u32)>,
    time: u32,
    received: Instant,
    retried: bool,
}
impl Exchange {
    pub fn new(keys: Arc<HashMap<i64, Vec<u8>>>, dc: i16) -> Result<Self> {
        let mut state = Self {
            keys,
            dc,
            stage: Stage::Pq,
            nonce: [0; 16],
            server: [0; 16],
            new_nonce: Zeroizing::new([0; 32]),
            key: Zeroizing::new([0; 256]),
            group: None,
            time: 0,
            received: Instant::now(),
            retried: false,
        };
        random(&mut state.nonce)?;
        random(&mut *state.new_nonce)?;
        Ok(state)
    }
    pub fn phase(&self) -> &'static str {
        match self.stage {
            Stage::Pq => "req_pq_multi",
            Stage::Dh => "req_DH_params",
            Stage::Confirm => "set_client_DH_params",
            Stage::Finished => "finished",
        }
    }
    pub fn first(&self) -> Vec<u8> {
        [&0xbe7e8ef1u32.to_le_bytes()[..], &self.nonce].concat()
    }
    fn header(&self, cid: u32) -> Vec<u8> {
        [&cid.to_le_bytes()[..], &self.nonce, &self.server].concat()
    }
    pub fn advance(&mut self, packet: &[u8]) -> Result<Step> {
        if packet.len() > 4096 {
            return Err("oversize authorization response");
        }
        let mut r = Reader(packet);
        r.expect(&[0; 8])?;
        let id = i64::from_le_bytes(r.take(8)?.try_into().unwrap());
        let size = r.int()? as usize;
        if id <= 0 || id & 1 == 0 || size != r.0.len() || size % 4 != 0 {
            return Err("invalid authorization envelope");
        }
        let cid = r.int()?;
        r.expect(&self.nonce)?;
        match std::mem::replace(&mut self.stage, Stage::Finished) {
            Stage::Pq if cid == 0x05162463 => self.pq(r),
            Stage::Dh if cid == 0xd0e8075c => self.dh(r),
            Stage::Confirm => self.confirm(cid, r),
            _ => Err("unexpected authorization response"),
        }
    }
    fn pq(&mut self, mut r: Reader) -> Result<Step> {
        self.server.copy_from_slice(r.take(16)?);
        let pq = r.bytes()?;
        if !(1..=8).contains(&pq.len()) || r.int()? != 0x1cb5c415 {
            return Err("invalid resPQ");
        }
        let count = r.int()? as usize;
        if count != r.0.len() / 8 || r.0.len() % 8 != 0 {
            return Err("invalid RSA fingerprint vector");
        }
        let fp =
            r.0.chunks_exact(8)
                .map(|v| i64::from_le_bytes(v.try_into().unwrap()))
                .find(|v| self.keys.contains_key(v))
                .ok_or("no trusted Telegram RSA key")?;
        let mut product = [0; 8];
        product[8 - pq.len()..].copy_from_slice(pq);
        let (p, q) = handshake::factor(u64::from_be_bytes(product)).ok_or("invalid Telegram pq")?;
        let (p, q) = (p.to_be_bytes(), q.to_be_bytes());
        let mut inner = Zeroizing::new(
            if self.dc == 0 {
                0x83c95aecu32
            } else {
                0xa9f55f95u32
            }
            .to_le_bytes()
            .to_vec(),
        );
        put(&mut inner, pq);
        put(&mut inner, &p);
        put(&mut inner, &q);
        inner.extend(self.nonce);
        inner.extend(self.server);
        inner.extend_from_slice(&*self.new_nonce);
        if self.dc != 0 {
            inner.extend(i32::from(self.dc).to_le_bytes());
        }
        let mut body = self.header(0xd712e4be);
        put(&mut body, &p);
        put(&mut body, &q);
        body.extend(fp.to_le_bytes());
        put(&mut body, &rsa_pad(&inner, &self.keys[&fp])?);
        self.stage = Stage::Dh;
        Ok(Step::Send(body))
    }
    fn temporary(&self) -> (Zeroizing<Vec<u8>>, Zeroizing<Vec<u8>>) {
        let n = &*self.new_nonce;
        let a = sha1(&[n, &self.server]);
        let b = sha1(&[&self.server, n]);
        let c = sha1(&[n, n]);
        (
            Zeroizing::new([&a[..], &b[..12]].concat()),
            Zeroizing::new([&b[12..], &c, &n[..4]].concat()),
        )
    }
    fn dh(&mut self, mut r: Reader) -> Result<Step> {
        self.received = Instant::now();
        r.expect(&self.server)?;
        let (key, iv) = self.temporary();
        let plain = Zeroizing::new(aes_ige_impl(r.bytes()?, &key, &iv, 0)?);
        r.end()?;
        let mut inner = Reader(&plain);
        let digest = inner.take(20)?;
        inner.expect(&self.header(0xb5890dba))?;
        let g = inner.int()?;
        let prime = inner.bytes()?;
        let peer = inner.bytes()?;
        self.time = inner.int()?;
        if inner.0.len() > 15
            || !bool::from(digest.ct_eq(&sha1(&[&plain[20..plain.len() - inner.0.len()]])))
        {
            return Err("invalid server DH integrity");
        }
        if prime.len() != 256
            || Sha256::digest(prime)[..] != handshake::TELEGRAM_GROUP_DIGEST
            || !matches!(g, 3 | 4 | 7)
            || !(1..=256).contains(&peer.len())
        {
            return Err("unsupported Telegram DH group");
        }
        let mut padded = [0; 256];
        padded[256 - peer.len()..].copy_from_slice(peer);
        self.group = Some((
            U2048::from_be_slice(prime),
            U2048::from_be_slice(&padded),
            g,
        ));
        self.client([0; 8])
    }
    fn client(&mut self, retry: [u8; 8]) -> Result<Step> {
        let (n, peer, g) = self.group.ok_or("missing DH group")?;
        let (public, key) = handshake::exchange(n, peer, g)?;
        self.key = key;
        let mut inner = self.header(0x6643b654);
        inner.extend(retry);
        put(&mut inner, &public);
        let mut data = sha1(&[&inner]).to_vec();
        data.extend(inner);
        let end = data.len();
        data.resize(end.next_multiple_of(16), 0);
        random(&mut data[end..])?;
        let (key, iv) = self.temporary();
        let mut request = self.header(0xf5045f1f);
        put(&mut request, &aes_ige_impl(&data, &key, &iv, 1)?);
        self.stage = Stage::Confirm;
        Ok(Step::Send(request))
    }
    fn confirm(&mut self, cid: u32, mut r: Reader) -> Result<Step> {
        r.expect(&self.server)?;
        let number = match cid {
            0x3bcbf734 => 1,
            0x46dc1fb9 => 2,
            0xa69dae02 => 3,
            _ => return Err("unknown DH confirmation"),
        };
        let aux = sha1(&[&*self.key]);
        r.expect(&sha1(&[&*self.new_nonce, &[number], &aux[..8]])[4..])?;
        r.end()?;
        if number == 2 && !self.retried {
            self.retried = true;
            return self.client(aux[..8].try_into().unwrap());
        }
        if number != 1 {
            return Err("DH exchange rejected");
        }
        let salt = std::array::from_fn(|i| self.server[i] ^ self.new_nonce[i]);
        let stamp = if self.time == 0 {
            0
        } else {
            ((self.time as u64) << 32)
                .saturating_add(((self.received.elapsed().as_nanos() << 32) / 1_000_000_000) as u64)
        };
        Ok(Step::Done(self.key.clone(), salt, stamp))
    }
}
