use crate::calls::srtp::SrtpProfile;
use crate::secret::crypto::sha256_one;
use aes_gcm::{aead::inout::InOutBuf, AeadInOut, Aes128Gcm, KeyInit, Nonce, Tag};
use sha2::{Digest as _, Sha256};
use subtle::ConstantTimeEq;
use zeroize::{Zeroize, Zeroizing};

const DTLS_V12: [u8; 2] = [0xFE, 0xFD];
const CT_CHANGE_CIPHER_SPEC: u8 = 20;
const CT_ALERT: u8 = 21;
const CT_HANDSHAKE: u8 = 22;

const HS_CLIENT_HELLO: u8 = 1;
const HS_SERVER_HELLO: u8 = 2;
const HS_HELLO_VERIFY_REQUEST: u8 = 3;
const HS_CERTIFICATE: u8 = 11;
const HS_SERVER_KEY_EXCHANGE: u8 = 12;
const HS_CERTIFICATE_REQUEST: u8 = 13;
const HS_SERVER_HELLO_DONE: u8 = 14;
const HS_CERTIFICATE_VERIFY: u8 = 15;
const HS_CLIENT_KEY_EXCHANGE: u8 = 16;
const HS_FINISHED: u8 = 20;

const CS_ECDHE_ECDSA_AES_128_GCM_SHA256: u16 = 0xC02B;
const EXT_SUPPORTED_GROUPS: u16 = 0x000A;
const EXT_EC_POINT_FORMATS: u16 = 0x000B;
const EXT_SIGNATURE_ALGORITHMS: u16 = 0x000D;
const EXT_USE_SRTP: u16 = 0x000E;
const EXT_RENEGOTIATION_INFO: u16 = 0xFF01;

const SRTP_PROFILE_AES128_CM_SHA1_80: u16 = 0x0001;
const SRTP_PROFILE_AEAD_AES_128_GCM: u16 = 0x0007;
const MAX_DATAGRAM_BYTES: usize = 1200;

pub(crate) fn is_dtls(packet: &[u8]) -> bool {
    !packet.is_empty() && (20..=63).contains(&packet[0])
}

#[derive(Debug, Clone)]
pub(crate) struct SrtpKeyMaterial {
    pub profile: SrtpProfile,
    pub client_key: Vec<u8>,
    pub server_key: Vec<u8>,
    pub client_salt: Vec<u8>,
    pub server_salt: Vec<u8>,
}

impl Drop for SrtpKeyMaterial {
    fn drop(&mut self) {
        self.client_key.zeroize();
        self.server_key.zeroize();
        self.client_salt.zeroize();
        self.server_salt.zeroize();
    }
}

#[cfg(all(
    feature = "gcm-asm",
    target_arch = "x86_64",
    target_os = "linux",
    target_env = "gnu"
))]
mod p256_impl {
    use crate::secret::crypto::sha256_one;
    use aws_lc_sys::{
        point_conversion_form_t, ECDH_compute_key, ECDSA_sign, ECDSA_size, ECDSA_verify,
        EC_KEY_free, EC_KEY_generate_key, EC_KEY_get0_group, EC_KEY_get0_public_key,
        EC_KEY_new_by_curve_name, EC_KEY_set_public_key, EC_POINT_free, EC_POINT_new,
        EC_POINT_oct2point, EC_POINT_point2oct, NID_X9_62_prime256v1, EC_KEY,
    };
    use std::ptr;
    use zeroize::Zeroizing;

    pub(super) struct P256KeyPair {
        key: *mut EC_KEY,
        pub_key: [u8; 65],
    }

    unsafe impl Send for P256KeyPair {}
    unsafe impl Sync for P256KeyPair {}

    impl Drop for P256KeyPair {
        fn drop(&mut self) {
            if !self.key.is_null() {
                unsafe { EC_KEY_free(self.key) };
                self.key = ptr::null_mut();
            }
        }
    }

    impl P256KeyPair {
        pub(super) fn generate() -> Result<Self, &'static str> {
            unsafe {
                let key = EC_KEY_new_by_curve_name(NID_X9_62_prime256v1);
                if key.is_null() {
                    return Err("EC_KEY_new_by_curve_name failed");
                }
                if EC_KEY_generate_key(key) != 1 {
                    EC_KEY_free(key);
                    return Err("EC_KEY_generate_key failed");
                }
                let group = EC_KEY_get0_group(key);
                let pt = EC_KEY_get0_public_key(key);
                let mut pub_key = [0u8; 65];
                let n = EC_POINT_point2oct(
                    group,
                    pt,
                    point_conversion_form_t::POINT_CONVERSION_UNCOMPRESSED,
                    pub_key.as_mut_ptr(),
                    pub_key.len(),
                    ptr::null_mut(),
                );
                if n != 65 {
                    EC_KEY_free(key);
                    return Err("EC_POINT_point2oct failed");
                }
                Ok(Self { key, pub_key })
            }
        }

        pub(super) fn public_key_uncompressed(&self) -> [u8; 65] {
            self.pub_key
        }

        pub(super) fn ecdh(&self, peer_pub: &[u8]) -> Result<Zeroizing<[u8; 32]>, &'static str> {
            if peer_pub.len() != 65 || peer_pub[0] != 0x04 {
                return Err("invalid P-256 peer public key");
            }
            unsafe {
                let group = EC_KEY_get0_group(self.key);
                let pt = EC_POINT_new(group);
                if pt.is_null() {
                    return Err("EC_POINT_new failed");
                }
                if EC_POINT_oct2point(
                    group,
                    pt,
                    peer_pub.as_ptr(),
                    peer_pub.len(),
                    ptr::null_mut(),
                ) != 1
                {
                    EC_POINT_free(pt);
                    return Err("invalid peer EC point");
                }
                let mut shared = Zeroizing::new([0u8; 32]);
                let n =
                    ECDH_compute_key(shared.as_mut_ptr().cast(), shared.len(), pt, self.key, None);
                EC_POINT_free(pt);
                if n != 32 {
                    return Err("ECDH_compute_key failed");
                }
                Ok(shared)
            }
        }

        pub(super) fn sign_sha256(&self, msg: &[u8]) -> Result<Vec<u8>, &'static str> {
            let digest = sha256_one(msg);
            unsafe {
                let max_len = ECDSA_size(self.key);
                if max_len == 0 {
                    return Err("ECDSA_size failed");
                }
                let mut sig = vec![0u8; max_len];
                let mut sig_len = max_len as std::os::raw::c_uint;
                if ECDSA_sign(
                    0,
                    digest.as_ptr(),
                    digest.len(),
                    sig.as_mut_ptr(),
                    &mut sig_len,
                    self.key,
                ) != 1
                {
                    return Err("ECDSA_sign failed");
                }
                sig.truncate(sig_len as usize);
                Ok(sig)
            }
        }
    }

    pub(super) fn p256_verify_sha256(pub_uncompressed: &[u8], msg: &[u8], der_sig: &[u8]) -> bool {
        if pub_uncompressed.len() != 65 || pub_uncompressed[0] != 0x04 || der_sig.is_empty() {
            return false;
        }
        let digest = sha256_one(msg);
        unsafe {
            let key = EC_KEY_new_by_curve_name(NID_X9_62_prime256v1);
            if key.is_null() {
                return false;
            }
            let group = EC_KEY_get0_group(key);
            let pt = EC_POINT_new(group);
            if pt.is_null() {
                EC_KEY_free(key);
                return false;
            }
            let ok_pt = EC_POINT_oct2point(
                group,
                pt,
                pub_uncompressed.as_ptr(),
                pub_uncompressed.len(),
                ptr::null_mut(),
            ) == 1
                && EC_KEY_set_public_key(key, pt) == 1;
            EC_POINT_free(pt);
            if !ok_pt {
                EC_KEY_free(key);
                return false;
            }
            let ok = ECDSA_verify(
                0,
                digest.as_ptr(),
                digest.len(),
                der_sig.as_ptr(),
                der_sig.len(),
                key,
            ) == 1;
            EC_KEY_free(key);
            ok
        }
    }
}

#[cfg(not(all(
    feature = "gcm-asm",
    target_arch = "x86_64",
    target_os = "linux",
    target_env = "gnu"
)))]
mod p256_impl {
    use crate::secret::crypto::sha256_one;
    use crypto_bigint::modular::{FixedMontyForm, FixedMontyParams};
    use crypto_bigint::{Odd, U256};
    use zeroize::{Zeroize, Zeroizing};

    type Params = FixedMontyParams<{ U256::LIMBS }>;
    type Fe = FixedMontyForm<{ U256::LIMBS }>;

    const P_HEX: &str = "FFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF";
    const N_HEX: &str = "FFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551";
    const B_HEX: &str = "5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B";
    const GX_HEX: &str = "6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296";
    const GY_HEX: &str = "4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5";

    fn p_params() -> Params {
        let p = U256::from_be_hex(P_HEX);
        Params::new_vartime(Odd::new(p).unwrap())
    }

    fn n_params() -> Params {
        let n = U256::from_be_hex(N_HEX);
        Params::new_vartime(Odd::new(n).unwrap())
    }

    #[derive(Clone, Copy)]
    struct JacPoint {
        x: Fe,
        y: Fe,
        z: Fe,
        inf: bool,
    }

    impl JacPoint {
        fn infinity(params: &Params) -> Self {
            Self {
                x: Fe::one(params),
                y: Fe::one(params),
                z: Fe::zero(params),
                inf: true,
            }
        }

        fn from_affine(x: &U256, y: &U256, params: &Params) -> Self {
            Self {
                x: Fe::new(x, params),
                y: Fe::new(y, params),
                z: Fe::one(params),
                inf: false,
            }
        }

        fn generator(params: &Params) -> Self {
            Self::from_affine(
                &U256::from_be_hex(GX_HEX),
                &U256::from_be_hex(GY_HEX),
                params,
            )
        }

        fn double(&self) -> Self {
            if self.inf || bool::from(self.y.retrieve().is_zero()) {
                return Self::infinity(self.x.params());
            }
            let delta = self.z.square();
            let gamma = self.y.square();
            let beta = self.x.mul(&gamma);
            let t1 = self.x.sub(&delta);
            let t2 = self.x.add(&delta);
            let t3 = t1.mul(&t2);
            let alpha = t3.double().add(&t3);
            let beta4 = beta.double().double();
            let beta8 = beta4.double();
            let x3 = alpha.square().sub(&beta8);
            let y_plus_z = self.y.add(&self.z);
            let z3 = y_plus_z.square().sub(&gamma).sub(&delta);
            let gamma_sq = gamma.square();
            let gamma_sq8 = gamma_sq.double().double().double();
            let y3 = alpha.mul(&beta4.sub(&x3)).sub(&gamma_sq8);
            Self {
                x: x3,
                y: y3,
                z: z3,
                inf: false,
            }
        }

        fn add(&self, other: &Self) -> Self {
            if self.inf {
                return *other;
            }
            if other.inf {
                return *self;
            }
            let z1z1 = self.z.square();
            let z2z2 = other.z.square();
            let u1 = self.x.mul(&z2z2);
            let u2 = other.x.mul(&z1z1);
            let s1 = self.y.mul(&other.z).mul(&z2z2);
            let s2 = other.y.mul(&self.z).mul(&z1z1);
            let h = u2.sub(&u1);
            let r = s2.sub(&s1);
            if bool::from(h.retrieve().is_zero()) {
                if bool::from(r.retrieve().is_zero()) {
                    return self.double();
                }
                return Self::infinity(self.x.params());
            }
            let hh = h.square();
            let hhh = hh.mul(&h);
            let v = u1.mul(&hh);
            let x3 = r.square().sub(&hhh).sub(&v.double());
            let y3 = r.mul(&v.sub(&x3)).sub(&s1.mul(&hhh));
            let z3 = self.z.mul(&other.z).mul(&h);
            Self {
                x: x3,
                y: y3,
                z: z3,
                inf: false,
            }
        }

        fn mul_scalar(&self, scalar: &U256) -> Self {
            let params = self.x.params();
            let mut acc = Self::infinity(params);
            let bytes = scalar.to_be_bytes();
            for &byte in bytes.as_ref() {
                for bit in (0..8).rev() {
                    acc = acc.double();
                    if ((byte >> bit) & 1) != 0 {
                        acc = acc.add(self);
                    }
                }
            }
            acc
        }

        fn to_affine(&self) -> Option<(U256, U256)> {
            if self.inf {
                return None;
            }
            let z_inv: Fe = Option::from(self.z.invert())?;
            let z_inv2 = z_inv.square();
            let z_inv3 = z_inv2.mul(&z_inv);
            Some((
                self.x.mul(&z_inv2).retrieve(),
                self.y.mul(&z_inv3).retrieve(),
            ))
        }
    }

    fn parse_public_point(pub_bytes: &[u8], params: &Params) -> Result<JacPoint, &'static str> {
        if pub_bytes.len() != 65 || pub_bytes[0] != 0x04 {
            return Err("invalid P-256 public key");
        }
        let p = U256::from_be_hex(P_HEX);
        let x = U256::from_be_slice(&pub_bytes[1..33]);
        let y = U256::from_be_slice(&pub_bytes[33..65]);
        if x >= p || y >= p {
            return Err("P-256 coordinates out of field");
        }
        let fx = Fe::new(&x, params);
        let fy = Fe::new(&y, params);
        let fb = Fe::new(&U256::from_be_hex(B_HEX), params);
        let lhs = fy.square();
        let x3 = fx.square().mul(&fx);
        let three_x = fx.double().add(&fx);
        let rhs = x3.sub(&three_x).add(&fb);
        if lhs.retrieve() != rhs.retrieve() {
            return Err("P-256 point not on curve");
        }
        Ok(JacPoint::from_affine(&x, &y, params))
    }

    fn random_scalar() -> Result<U256, &'static str> {
        let n = U256::from_be_hex(N_HEX);
        let mut raw = Zeroizing::new([0u8; 32]);
        for _ in 0..64 {
            getrandom::fill(&mut *raw).map_err(|_| "random generator failed")?;
            let k = U256::from_be_slice(&*raw);
            if !bool::from(k.is_zero()) && k < n {
                return Ok(k);
            }
        }
        Err("failed to sample P-256 scalar")
    }

    fn encode_der_int(val: &U256, out: &mut Vec<u8>) {
        let bytes = val.to_be_bytes();
        let slice = bytes.as_ref();
        let mut start = 0usize;
        while start + 1 < slice.len() && slice[start] == 0 {
            start += 1;
        }
        let needs_pad = (slice[start] & 0x80) != 0;
        let len = slice.len() - start + usize::from(needs_pad);
        out.push(0x02);
        out.push(len as u8);
        if needs_pad {
            out.push(0x00);
        }
        out.extend_from_slice(&slice[start..]);
    }

    fn decode_der_sig(sig: &[u8]) -> Option<(U256, U256)> {
        if sig.len() < 8 || sig[0] != 0x30 {
            return None;
        }
        let seq_len = sig[1] as usize;
        if seq_len + 2 != sig.len() {
            return None;
        }
        let mut pos = 2usize;
        let mut vals = [U256::ZERO; 2];
        for slot in &mut vals {
            if pos + 2 > sig.len() || sig[pos] != 0x02 {
                return None;
            }
            let len = sig[pos + 1] as usize;
            pos += 2;
            if len == 0 || pos + len > sig.len() {
                return None;
            }
            let mut slice = &sig[pos..pos + len];
            pos += len;
            if (slice[0] & 0x80) != 0 {
                return None;
            }
            while slice.len() > 1 && slice[0] == 0 {
                slice = &slice[1..];
            }
            if slice.len() > 32 {
                return None;
            }
            let mut buf = [0u8; 32];
            buf[32 - slice.len()..].copy_from_slice(slice);
            *slot = U256::from_be_slice(&buf);
        }
        if pos != sig.len() {
            return None;
        }
        Some((vals[0], vals[1]))
    }

    pub(super) struct P256KeyPair {
        priv_scalar: U256,
        pub_key: [u8; 65],
    }

    impl Drop for P256KeyPair {
        fn drop(&mut self) {
            self.priv_scalar.zeroize();
        }
    }

    impl P256KeyPair {
        pub(super) fn generate() -> Result<Self, &'static str> {
            let params = p_params();
            let d = random_scalar()?;
            let g = JacPoint::generator(&params);
            let q = g.mul_scalar(&d);
            let (qx, qy) = q.to_affine().ok_or("invalid generated P-256 point")?;
            let mut pub_key = [0u8; 65];
            pub_key[0] = 0x04;
            pub_key[1..33].copy_from_slice(qx.to_be_bytes().as_ref());
            pub_key[33..65].copy_from_slice(qy.to_be_bytes().as_ref());
            Ok(Self {
                priv_scalar: d,
                pub_key,
            })
        }

        pub(super) fn public_key_uncompressed(&self) -> [u8; 65] {
            self.pub_key
        }

        pub(super) fn ecdh(&self, peer_pub: &[u8]) -> Result<Zeroizing<[u8; 32]>, &'static str> {
            let params = p_params();
            let pt = parse_public_point(peer_pub, &params)?;
            let shared = pt.mul_scalar(&self.priv_scalar);
            let (sx, _) = shared.to_affine().ok_or("ECDH point at infinity")?;
            let mut out = Zeroizing::new([0u8; 32]);
            out.copy_from_slice(sx.to_be_bytes().as_ref());
            Ok(out)
        }

        pub(super) fn sign_sha256(&self, msg: &[u8]) -> Result<Vec<u8>, &'static str> {
            let digest = sha256_one(msg);
            let pp = p_params();
            let np = n_params();
            let z = Fe::new(&U256::from_be_slice(&digest), &np);
            let d = Fe::new(&self.priv_scalar, &np);
            let g = JacPoint::generator(&pp);
            for _ in 0..64 {
                let k = random_scalar()?;
                let r_pt = g.mul_scalar(&k);
                let Some((rx, _)) = r_pt.to_affine() else {
                    continue;
                };
                let r = Fe::new(&rx, &np);
                if bool::from(r.retrieve().is_zero()) {
                    continue;
                }
                let k_fe = Fe::new(&k, &np);
                let Some(k_inv) = Option::<Fe>::from(k_fe.invert()) else {
                    continue;
                };
                let s = k_inv.mul(&z.add(&r.mul(&d)));
                if bool::from(s.retrieve().is_zero()) {
                    continue;
                }
                let mut body = Vec::with_capacity(72);
                encode_der_int(&r.retrieve(), &mut body);
                encode_der_int(&s.retrieve(), &mut body);
                let mut der = Vec::with_capacity(body.len() + 2);
                der.push(0x30);
                der.push(body.len() as u8);
                der.extend_from_slice(&body);
                return Ok(der);
            }
            Err("ECDSA signing failed")
        }
    }

    pub(super) fn p256_verify_sha256(pub_uncompressed: &[u8], msg: &[u8], der_sig: &[u8]) -> bool {
        let Some((r_u, s_u)) = decode_der_sig(der_sig) else {
            return false;
        };
        let n = U256::from_be_hex(N_HEX);
        if bool::from(r_u.is_zero()) || r_u >= n || bool::from(s_u.is_zero()) || s_u >= n {
            return false;
        }
        let pp = p_params();
        let Ok(q) = parse_public_point(pub_uncompressed, &pp) else {
            return false;
        };
        let np = n_params();
        let digest = sha256_one(msg);
        let z = Fe::new(&U256::from_be_slice(&digest), &np);
        let r = Fe::new(&r_u, &np);
        let s = Fe::new(&s_u, &np);
        let Some(w) = Option::<Fe>::from(s.invert()) else {
            return false;
        };
        let u1 = z.mul(&w).retrieve();
        let u2 = r.mul(&w).retrieve();
        let g = JacPoint::generator(&pp);
        let pt = g.mul_scalar(&u1).add(&q.mul_scalar(&u2));
        let Some((px, _)) = pt.to_affine() else {
            return false;
        };
        let v = Fe::new(&px, &np).retrieve();
        v == r_u
    }
}

use p256_impl::{p256_verify_sha256, P256KeyPair};

fn hmac_sha256_parts(key: &[u8], parts: &[&[u8]]) -> [u8; 32] {
    let mut block = [0u8; 64];
    if key.len() > 64 {
        let d = sha256_one(key);
        block[..32].copy_from_slice(&d);
    } else {
        block[..key.len()].copy_from_slice(key);
    }
    let mut ipad = [0x36u8; 64];
    let mut opad = [0x5Cu8; 64];
    for i in 0..64 {
        ipad[i] ^= block[i];
        opad[i] ^= block[i];
    }
    let mut inner = Sha256::new();
    inner.update(ipad);
    for p in parts {
        inner.update(p);
    }
    let ih = inner.finalize();
    let mut outer = Sha256::new();
    outer.update(opad);
    outer.update(ih);
    outer.finalize().into()
}

fn prf_sha256(secret: &[u8], label: &[u8], seed: &[u8], out_len: usize) -> Zeroizing<Vec<u8>> {
    let mut out = Zeroizing::new(Vec::with_capacity(out_len));
    let mut a = hmac_sha256_parts(secret, &[label, seed]);
    while out.len() < out_len {
        let block = hmac_sha256_parts(secret, &[&a, label, seed]);
        let need = (out_len - out.len()).min(32);
        out.extend_from_slice(&block[..need]);
        a = hmac_sha256_parts(secret, &[&a]);
    }
    out
}

fn der_wrap(tag: u8, content: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(content.len() + 5);
    out.push(tag);
    let len = content.len();
    if len < 0x80 {
        out.push(len as u8);
    } else if len <= 0xFF {
        out.push(0x81);
        out.push(len as u8);
    } else {
        out.push(0x82);
        out.push((len >> 8) as u8);
        out.push((len & 0xFF) as u8);
    }
    out.extend_from_slice(content);
    out
}

fn build_self_signed_cert(key: &P256KeyPair) -> Result<Vec<u8>, &'static str> {
    let mut serial = [0u8; 8];
    getrandom::fill(&mut serial).map_err(|_| "random generator failed")?;
    serial[0] &= 0x7F;
    if serial[0] == 0 {
        serial[0] = 1;
    }

    let version = der_wrap(0xA0, &[0x02, 0x01, 0x02]);
    let serial_der = der_wrap(0x02, &serial);
    let sig_alg = der_wrap(
        0x30,
        &[0x06, 0x08, 0x2A, 0x86, 0x48, 0xCE, 0x3D, 0x04, 0x03, 0x02],
    );
    let cn_oid = [0x06, 0x03, 0x55, 0x04, 0x03];
    let cn_val = der_wrap(0x0C, b"GoyGram");
    let mut atv = Vec::with_capacity(cn_oid.len() + cn_val.len());
    atv.extend_from_slice(&cn_oid);
    atv.extend_from_slice(&cn_val);
    let name = der_wrap(0x30, &der_wrap(0x31, &der_wrap(0x30, &atv)));

    let mut validity_inner = Vec::new();
    validity_inner.extend_from_slice(&der_wrap(0x17, b"250101000000Z"));
    validity_inner.extend_from_slice(&der_wrap(0x17, b"350101000000Z"));
    let validity = der_wrap(0x30, &validity_inner);

    let ec_alg = der_wrap(
        0x30,
        &[
            0x06, 0x07, 0x2A, 0x86, 0x48, 0xCE, 0x3D, 0x02, 0x01, 0x06, 0x08, 0x2A, 0x86, 0x48,
            0xCE, 0x3D, 0x03, 0x01, 0x07,
        ],
    );
    let pub_raw = key.public_key_uncompressed();
    let mut pub_bits = Vec::with_capacity(66);
    pub_bits.push(0x00);
    pub_bits.extend_from_slice(&pub_raw);
    let spki_bits = der_wrap(0x03, &pub_bits);
    let mut spki_inner = Vec::with_capacity(ec_alg.len() + spki_bits.len());
    spki_inner.extend_from_slice(&ec_alg);
    spki_inner.extend_from_slice(&spki_bits);
    let spki = der_wrap(0x30, &spki_inner);

    let mut tbs_inner = Vec::with_capacity(256);
    tbs_inner.extend_from_slice(&version);
    tbs_inner.extend_from_slice(&serial_der);
    tbs_inner.extend_from_slice(&sig_alg);
    tbs_inner.extend_from_slice(&name);
    tbs_inner.extend_from_slice(&validity);
    tbs_inner.extend_from_slice(&name);
    tbs_inner.extend_from_slice(&spki);
    let tbs = der_wrap(0x30, &tbs_inner);

    let sig = key.sign_sha256(&tbs)?;
    let mut sig_bits = Vec::with_capacity(sig.len() + 1);
    sig_bits.push(0x00);
    sig_bits.extend_from_slice(&sig);
    let sig_bitstring = der_wrap(0x03, &sig_bits);

    let mut cert_inner = Vec::with_capacity(tbs.len() + sig_alg.len() + sig_bitstring.len());
    cert_inner.extend_from_slice(&tbs);
    cert_inner.extend_from_slice(&sig_alg);
    cert_inner.extend_from_slice(&sig_bitstring);
    Ok(der_wrap(0x30, &cert_inner))
}

fn read_der_tlv(data: &[u8]) -> Result<(u8, &[u8], &[u8]), &'static str> {
    if data.len() < 2 {
        return Err("truncated DER TLV");
    }
    let tag = data[0];
    let first = data[1];
    let (len, hdr) = if first < 0x80 {
        (first as usize, 2usize)
    } else {
        let count = (first & 0x7F) as usize;
        if count == 0 || count > 4 || 2 + count > data.len() {
            return Err("invalid DER length");
        }
        let mut l = 0usize;
        for i in 0..count {
            l = (l << 8) | (data[2 + i] as usize);
        }
        (l, 2 + count)
    };
    if hdr + len > data.len() {
        return Err("DER value out of bounds");
    }
    Ok((tag, &data[hdr..hdr + len], &data[hdr + len..]))
}

fn extract_p256_pubkey_from_cert(cert_der: &[u8]) -> Result<[u8; 65], &'static str> {
    let (t0, cert_seq, _) = read_der_tlv(cert_der)?;
    if t0 != 0x30 {
        return Err("certificate is not SEQUENCE");
    }
    let (t1, mut tbs, _) = read_der_tlv(cert_seq)?;
    if t1 != 0x30 {
        return Err("TBSCertificate is not SEQUENCE");
    }
    if !tbs.is_empty() && tbs[0] == 0xA0 {
        let (_, _, rest) = read_der_tlv(tbs)?;
        tbs = rest;
    }
    for _ in 0..5 {
        let (_, _, rest) = read_der_tlv(tbs)?;
        tbs = rest;
    }
    let (tspki, spki, _) = read_der_tlv(tbs)?;
    if tspki != 0x30 {
        return Err("SubjectPublicKeyInfo is not SEQUENCE");
    }
    let (_, _, rest) = read_der_tlv(spki)?;
    let (tbit, bits, _) = read_der_tlv(rest)?;
    if tbit != 0x03 || bits.len() != 66 || bits[0] != 0x00 || bits[1] != 0x04 {
        return Err("unsupported certificate public key");
    }
    let mut out = [0u8; 65];
    out.copy_from_slice(&bits[1..66]);
    Ok(out)
}

pub(crate) fn fingerprint_sha256(cert_der: &[u8]) -> String {
    let digest = sha256_one(cert_der);
    let mut out = String::with_capacity(95);
    const HEX: &[u8; 16] = b"0123456789ABCDEF";
    for (i, &b) in digest.iter().enumerate() {
        if i > 0 {
            out.push(':');
        }
        out.push(HEX[(b >> 4) as usize] as char);
        out.push(HEX[(b & 0x0F) as usize] as char);
    }
    out
}

fn normalize_fp(fp: &str) -> String {
    fp.bytes()
        .filter(|b| b.is_ascii_hexdigit())
        .map(|b| (b as char).to_ascii_uppercase())
        .collect()
}

fn put_u24(out: &mut Vec<u8>, v: usize) {
    out.push(((v >> 16) & 0xFF) as u8);
    out.push(((v >> 8) & 0xFF) as u8);
    out.push((v & 0xFF) as u8);
}

fn read_u24(b: &[u8]) -> usize {
    ((b[0] as usize) << 16) | ((b[1] as usize) << 8) | (b[2] as usize)
}

struct FragBuffer {
    msg_type: u8,
    msg_seq: u16,
    total_len: usize,
    data: Vec<u8>,
    present: Vec<u8>,
    received: usize,
}

impl FragBuffer {
    fn new(msg_type: u8, msg_seq: u16, total_len: usize) -> Self {
        Self {
            msg_type,
            msg_seq,
            total_len,
            data: vec![0u8; total_len],
            present: vec![0u8; total_len],
            received: 0,
        }
    }

    fn insert(&mut self, offset: usize, chunk: &[u8]) -> Result<bool, &'static str> {
        if offset + chunk.len() > self.total_len {
            return Err("DTLS fragment out of bounds");
        }
        for (i, &b) in chunk.iter().enumerate() {
            let idx = offset + i;
            if self.present[idx] == 0 {
                self.present[idx] = 1;
                self.received += 1;
            }
            self.data[idx] = b;
        }
        Ok(self.received == self.total_len)
    }
}

struct RecordCipher {
    gcm: Aes128Gcm,
    implicit_iv: [u8; 4],
}

impl Drop for RecordCipher {
    fn drop(&mut self) {
        self.implicit_iv.zeroize();
    }
}

impl RecordCipher {
    fn new(key: &[u8], iv: &[u8]) -> Result<Self, &'static str> {
        let gcm = Aes128Gcm::new_from_slice(key).map_err(|_| "DTLS GCM init failed")?;
        let mut implicit_iv = [0u8; 4];
        implicit_iv.copy_from_slice(&iv[..4]);
        Ok(Self { gcm, implicit_iv })
    }

    fn encrypt(
        &self,
        epoch: u16,
        seq: u64,
        content_type: u8,
        plaintext: &[u8],
    ) -> Result<Vec<u8>, &'static str> {
        let mut explicit = [0u8; 8];
        explicit[0..2].copy_from_slice(&epoch.to_be_bytes());
        let seq_b = seq.to_be_bytes();
        explicit[2..8].copy_from_slice(&seq_b[2..8]);

        let mut nonce = [0u8; 12];
        nonce[0..4].copy_from_slice(&self.implicit_iv);
        nonce[4..12].copy_from_slice(&explicit);

        let mut aad = [0u8; 13];
        aad[0..8].copy_from_slice(&explicit);
        aad[8] = content_type;
        aad[9..11].copy_from_slice(&DTLS_V12);
        aad[11..13].copy_from_slice(&(plaintext.len() as u16).to_be_bytes());

        let mut out = Vec::with_capacity(8 + plaintext.len() + 16);
        out.extend_from_slice(&explicit);
        out.extend_from_slice(plaintext);
        let tag = self
            .gcm
            .encrypt_inout_detached(&Nonce::from(nonce), &aad, InOutBuf::from(&mut out[8..]))
            .map_err(|_| "DTLS record encrypt failed")?;
        out.extend_from_slice(&tag);
        Ok(out)
    }

    fn decrypt(
        &self,
        epoch: u16,
        seq: u64,
        content_type: u8,
        fragment: &[u8],
    ) -> Result<Vec<u8>, &'static str> {
        if fragment.len() < 24 {
            return Err("DTLS encrypted record too short");
        }
        let explicit = &fragment[0..8];
        let ct_len = fragment.len() - 24;
        let tag_bytes: [u8; 16] = fragment[8 + ct_len..].try_into().unwrap();

        let mut nonce = [0u8; 12];
        nonce[0..4].copy_from_slice(&self.implicit_iv);
        nonce[4..12].copy_from_slice(explicit);

        let mut aad = [0u8; 13];
        aad[0..2].copy_from_slice(&epoch.to_be_bytes());
        let seq_b = seq.to_be_bytes();
        aad[2..8].copy_from_slice(&seq_b[2..8]);
        aad[8] = content_type;
        aad[9..11].copy_from_slice(&DTLS_V12);
        aad[11..13].copy_from_slice(&(ct_len as u16).to_be_bytes());

        let mut plain = fragment[8..8 + ct_len].to_vec();
        self.gcm
            .decrypt_inout_detached(
                &Nonce::from(nonce),
                &aad,
                InOutBuf::from(plain.as_mut_slice()),
                &Tag::from(tag_bytes),
            )
            .map_err(|_| "DTLS record decrypt failed")?;
        Ok(plain)
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Role {
    Client,
    Server,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum HandshakeState {
    Init,
    ClientHelloSent,
    ServerHelloReceived,
    ClientFlight2Sent,
    ServerFlight1Sent,
    Established,
}

pub(crate) struct DtlsPeer {
    role: Role,
    state: HandshakeState,
    identity: P256KeyPair,
    local_cert_der: Vec<u8>,
    local_fp: String,
    expected_peer_fp: Option<String>,
    peer_fp: Option<String>,
    peer_cert_pubkey: Option<[u8; 65]>,
    peer_ecdh_pubkey: Option<[u8; 65]>,
    ephemeral: P256KeyPair,
    client_random: [u8; 32],
    server_random: [u8; 32],
    cookie: Vec<u8>,
    negotiated_srtp: Option<SrtpProfile>,
    client_cert_requested: bool,
    master_secret: Zeroizing<[u8; 48]>,
    has_master: bool,
    write_cipher: Option<RecordCipher>,
    read_cipher: Option<RecordCipher>,
    write_epoch: u16,
    write_seq: u64,
    read_epoch: u16,
    tx_msg_seq: u16,
    rx_msg_seq: u16,
    transcript: Vec<u8>,
    frags: Vec<FragBuffer>,
    srtp_keys: Option<SrtpKeyMaterial>,
    client_key_exchange_done: bool,
    client_cert_verify_done: bool,
    peer_ccs_received: bool,
}

impl DtlsPeer {
    fn new_with_role(role: Role, expected_peer_fp: Option<&str>) -> Result<Self, &'static str> {
        let identity = P256KeyPair::generate()?;
        let local_cert_der = build_self_signed_cert(&identity)?;
        let local_fp = fingerprint_sha256(&local_cert_der);
        let ephemeral = P256KeyPair::generate()?;
        let mut client_random = [0u8; 32];
        let mut server_random = [0u8; 32];
        match role {
            Role::Client => {
                getrandom::fill(&mut client_random).map_err(|_| "random generator failed")?;
            }
            Role::Server => {
                getrandom::fill(&mut server_random).map_err(|_| "random generator failed")?;
            }
        }
        Ok(Self {
            role,
            state: HandshakeState::Init,
            identity,
            local_cert_der,
            local_fp,
            expected_peer_fp: expected_peer_fp.map(normalize_fp),
            peer_fp: None,
            peer_cert_pubkey: None,
            peer_ecdh_pubkey: None,
            ephemeral,
            client_random,
            server_random,
            cookie: Vec::new(),
            negotiated_srtp: None,
            client_cert_requested: false,
            master_secret: Zeroizing::new([0u8; 48]),
            has_master: false,
            write_cipher: None,
            read_cipher: None,
            write_epoch: 0,
            write_seq: 0,
            read_epoch: 0,
            tx_msg_seq: 0,
            rx_msg_seq: 0,
            transcript: Vec::with_capacity(2048),
            frags: Vec::new(),
            srtp_keys: None,
            client_key_exchange_done: false,
            client_cert_verify_done: false,
            peer_ccs_received: false,
        })
    }

    pub(crate) fn new_client(expected_peer_fp: Option<&str>) -> Result<Self, &'static str> {
        Self::new_with_role(Role::Client, expected_peer_fp)
    }

    pub(crate) fn new_server(expected_peer_fp: Option<&str>) -> Result<Self, &'static str> {
        Self::new_with_role(Role::Server, expected_peer_fp)
    }

    pub(crate) fn local_fingerprint(&self) -> &str {
        &self.local_fp
    }

    pub(crate) fn is_established(&self) -> bool {
        self.state == HandshakeState::Established
    }

    pub(crate) fn peer_fingerprint(&self) -> Option<&str> {
        self.peer_fp.as_deref()
    }

    pub(crate) fn take_srtp_keys(&mut self) -> Option<SrtpKeyMaterial> {
        self.srtp_keys.take()
    }

    pub(crate) fn start(&mut self) -> Result<Vec<Vec<u8>>, &'static str> {
        if self.role != Role::Client {
            return Ok(Vec::new());
        }
        let body = self.encode_client_hello();
        let rec = self.wrap_handshake_record(HS_CLIENT_HELLO, &body, true)?;
        self.state = HandshakeState::ClientHelloSent;
        Ok(vec![rec])
    }

    fn encode_handshake_message(msg_type: u8, msg_seq: u16, body: &[u8]) -> Vec<u8> {
        let mut hs = Vec::with_capacity(12 + body.len());
        hs.push(msg_type);
        put_u24(&mut hs, body.len());
        hs.extend_from_slice(&msg_seq.to_be_bytes());
        put_u24(&mut hs, 0);
        put_u24(&mut hs, body.len());
        hs.extend_from_slice(body);
        hs
    }

    fn wrap_record(&mut self, content_type: u8, payload: &[u8]) -> Result<Vec<u8>, &'static str> {
        let epoch = self.write_epoch;
        let seq = self.write_seq;
        self.write_seq += 1;
        let body = if epoch > 0 {
            let cipher = self
                .write_cipher
                .as_ref()
                .ok_or("missing DTLS write cipher")?;
            cipher.encrypt(epoch, seq, content_type, payload)?
        } else {
            payload.to_vec()
        };
        let mut rec = Vec::with_capacity(13 + body.len());
        rec.push(content_type);
        rec.extend_from_slice(&DTLS_V12);
        rec.extend_from_slice(&epoch.to_be_bytes());
        let seq_b = seq.to_be_bytes();
        rec.extend_from_slice(&seq_b[2..8]);
        rec.extend_from_slice(&(body.len() as u16).to_be_bytes());
        rec.extend_from_slice(&body);
        Ok(rec)
    }

    fn wrap_handshake_record(
        &mut self,
        msg_type: u8,
        body: &[u8],
        record_in_transcript: bool,
    ) -> Result<Vec<u8>, &'static str> {
        let seq = self.tx_msg_seq;
        self.tx_msg_seq += 1;
        let hs = Self::encode_handshake_message(msg_type, seq, body);
        if record_in_transcript {
            self.transcript.extend_from_slice(&hs);
        }
        self.wrap_record(CT_HANDSHAKE, &hs)
    }

    fn pack_datagrams(records: Vec<Vec<u8>>) -> Vec<Vec<u8>> {
        let mut out = Vec::new();
        let mut cur = Vec::new();
        for rec in records {
            if !cur.is_empty() && cur.len() + rec.len() > MAX_DATAGRAM_BYTES {
                out.push(std::mem::take(&mut cur));
            }
            cur.extend_from_slice(&rec);
        }
        if !cur.is_empty() {
            out.push(cur);
        }
        out
    }

    fn encode_client_hello(&self) -> Vec<u8> {
        let mut body = Vec::with_capacity(160);
        body.extend_from_slice(&DTLS_V12);
        body.extend_from_slice(&self.client_random);
        body.push(0);
        body.push(self.cookie.len() as u8);
        body.extend_from_slice(&self.cookie);
        body.extend_from_slice(&2u16.to_be_bytes());
        body.extend_from_slice(&CS_ECDHE_ECDSA_AES_128_GCM_SHA256.to_be_bytes());
        body.push(1);
        body.push(0);

        let mut exts = Vec::with_capacity(64);
        exts.extend_from_slice(&EXT_SUPPORTED_GROUPS.to_be_bytes());
        exts.extend_from_slice(&4u16.to_be_bytes());
        exts.extend_from_slice(&2u16.to_be_bytes());
        exts.extend_from_slice(&0x0017u16.to_be_bytes());

        exts.extend_from_slice(&EXT_EC_POINT_FORMATS.to_be_bytes());
        exts.extend_from_slice(&2u16.to_be_bytes());
        exts.push(1);
        exts.push(0);

        exts.extend_from_slice(&EXT_SIGNATURE_ALGORITHMS.to_be_bytes());
        exts.extend_from_slice(&4u16.to_be_bytes());
        exts.extend_from_slice(&2u16.to_be_bytes());
        exts.extend_from_slice(&0x0403u16.to_be_bytes());

        exts.extend_from_slice(&EXT_USE_SRTP.to_be_bytes());
        exts.extend_from_slice(&7u16.to_be_bytes());
        exts.extend_from_slice(&4u16.to_be_bytes());
        exts.extend_from_slice(&SRTP_PROFILE_AEAD_AES_128_GCM.to_be_bytes());
        exts.extend_from_slice(&SRTP_PROFILE_AES128_CM_SHA1_80.to_be_bytes());
        exts.push(0);

        exts.extend_from_slice(&EXT_RENEGOTIATION_INFO.to_be_bytes());
        exts.extend_from_slice(&1u16.to_be_bytes());
        exts.push(0);

        body.extend_from_slice(&(exts.len() as u16).to_be_bytes());
        body.extend_from_slice(&exts);
        body
    }

    fn encode_server_hello(&self, srtp_profile: SrtpProfile) -> Vec<u8> {
        let mut body = Vec::with_capacity(128);
        body.extend_from_slice(&DTLS_V12);
        body.extend_from_slice(&self.server_random);
        body.push(0);
        body.extend_from_slice(&CS_ECDHE_ECDSA_AES_128_GCM_SHA256.to_be_bytes());
        body.push(0);

        let mut exts = Vec::with_capacity(32);
        exts.extend_from_slice(&EXT_EC_POINT_FORMATS.to_be_bytes());
        exts.extend_from_slice(&2u16.to_be_bytes());
        exts.push(1);
        exts.push(0);

        let prof_id = match srtp_profile {
            SrtpProfile::AeadAes128Gcm => SRTP_PROFILE_AEAD_AES_128_GCM,
            SrtpProfile::Aes128CmHmacSha1_80 => SRTP_PROFILE_AES128_CM_SHA1_80,
        };
        exts.extend_from_slice(&EXT_USE_SRTP.to_be_bytes());
        exts.extend_from_slice(&5u16.to_be_bytes());
        exts.extend_from_slice(&2u16.to_be_bytes());
        exts.extend_from_slice(&prof_id.to_be_bytes());
        exts.push(0);

        exts.extend_from_slice(&EXT_RENEGOTIATION_INFO.to_be_bytes());
        exts.extend_from_slice(&1u16.to_be_bytes());
        exts.push(0);

        body.extend_from_slice(&(exts.len() as u16).to_be_bytes());
        body.extend_from_slice(&exts);
        body
    }

    fn encode_certificate(&self) -> Vec<u8> {
        let cert_len = self.local_cert_der.len();
        let list_len = cert_len + 3;
        let mut body = Vec::with_capacity(list_len + 3);
        put_u24(&mut body, list_len);
        put_u24(&mut body, cert_len);
        body.extend_from_slice(&self.local_cert_der);
        body
    }

    fn encode_server_key_exchange(&self) -> Result<Vec<u8>, &'static str> {
        let eph_pub = self.ephemeral.public_key_uncompressed();
        let mut params = Vec::with_capacity(69);
        params.push(3);
        params.extend_from_slice(&0x0017u16.to_be_bytes());
        params.push(65);
        params.extend_from_slice(&eph_pub);

        let mut signed = Vec::with_capacity(64 + params.len());
        signed.extend_from_slice(&self.client_random);
        signed.extend_from_slice(&self.server_random);
        signed.extend_from_slice(&params);
        let sig = self.identity.sign_sha256(&signed)?;

        let mut body = Vec::with_capacity(params.len() + 4 + sig.len());
        body.extend_from_slice(&params);
        body.extend_from_slice(&0x0403u16.to_be_bytes());
        body.extend_from_slice(&(sig.len() as u16).to_be_bytes());
        body.extend_from_slice(&sig);
        Ok(body)
    }

    fn encode_certificate_request() -> Vec<u8> {
        vec![1, 64, 0, 2, 0x04, 0x03, 0, 0]
    }

    fn encode_client_key_exchange(&self) -> Vec<u8> {
        let eph_pub = self.ephemeral.public_key_uncompressed();
        let mut body = Vec::with_capacity(66);
        body.push(65);
        body.extend_from_slice(&eph_pub);
        body
    }

    fn encode_certificate_verify(&self) -> Result<Vec<u8>, &'static str> {
        let sig = self.identity.sign_sha256(&self.transcript)?;
        let mut body = Vec::with_capacity(4 + sig.len());
        body.extend_from_slice(&0x0403u16.to_be_bytes());
        body.extend_from_slice(&(sig.len() as u16).to_be_bytes());
        body.extend_from_slice(&sig);
        Ok(body)
    }

    fn derive_keys(&mut self, peer_ecdh_pub: &[u8]) -> Result<(), &'static str> {
        let pms = self.ephemeral.ecdh(peer_ecdh_pub)?;
        let mut seed_cs = [0u8; 64];
        seed_cs[0..32].copy_from_slice(&self.client_random);
        seed_cs[32..64].copy_from_slice(&self.server_random);
        let ms = prf_sha256(&*pms, b"master secret", &seed_cs, 48);
        self.master_secret.copy_from_slice(&ms);
        self.has_master = true;

        let mut seed_sc = [0u8; 64];
        seed_sc[0..32].copy_from_slice(&self.server_random);
        seed_sc[32..64].copy_from_slice(&self.client_random);
        let kb = prf_sha256(&*self.master_secret, b"key expansion", &seed_sc, 40);
        let client_write_key = &kb[0..16];
        let server_write_key = &kb[16..32];
        let client_write_iv = &kb[32..36];
        let server_write_iv = &kb[36..40];

        match self.role {
            Role::Client => {
                self.write_cipher = Some(RecordCipher::new(client_write_key, client_write_iv)?);
                self.read_cipher = Some(RecordCipher::new(server_write_key, server_write_iv)?);
            }
            Role::Server => {
                self.write_cipher = Some(RecordCipher::new(server_write_key, server_write_iv)?);
                self.read_cipher = Some(RecordCipher::new(client_write_key, client_write_iv)?);
            }
        }
        Ok(())
    }

    fn export_srtp_keys(&mut self) -> Result<(), &'static str> {
        let profile = self.negotiated_srtp.unwrap_or(SrtpProfile::AeadAes128Gcm);
        let (key_len, salt_len) = match profile {
            SrtpProfile::AeadAes128Gcm => (16usize, 12usize),
            SrtpProfile::Aes128CmHmacSha1_80 => (16usize, 14usize),
        };
        let mut seed = [0u8; 64];
        seed[0..32].copy_from_slice(&self.client_random);
        seed[32..64].copy_from_slice(&self.server_random);
        let total = 2 * (key_len + salt_len);
        let raw = prf_sha256(&*self.master_secret, b"EXTRACTOR-dtls_srtp", &seed, total);
        let client_key = raw[0..key_len].to_vec();
        let server_key = raw[key_len..2 * key_len].to_vec();
        let client_salt = raw[2 * key_len..2 * key_len + salt_len].to_vec();
        let server_salt = raw[2 * key_len + salt_len..total].to_vec();
        self.srtp_keys = Some(SrtpKeyMaterial {
            profile,
            client_key,
            server_key,
            client_salt,
            server_salt,
        });
        Ok(())
    }

    fn compute_verify_data(&self, label: &[u8]) -> [u8; 12] {
        let hash = sha256_one(&self.transcript);
        let vd = prf_sha256(&*self.master_secret, label, &hash, 12);
        let mut out = [0u8; 12];
        out.copy_from_slice(&vd);
        out
    }

    pub(crate) fn handle_packet(&mut self, datagram: &[u8]) -> Result<Vec<Vec<u8>>, &'static str> {
        let mut out_records: Vec<Vec<u8>> = Vec::new();
        let mut pos = 0usize;
        while pos < datagram.len() {
            if pos + 13 > datagram.len() {
                return Err("truncated DTLS record header");
            }
            let content_type = datagram[pos];
            let epoch = u16::from_be_bytes([datagram[pos + 3], datagram[pos + 4]]);
            let mut seq_b = [0u8; 8];
            seq_b[2..8].copy_from_slice(&datagram[pos + 5..pos + 11]);
            let seq = u64::from_be_bytes(seq_b);
            let frag_len = u16::from_be_bytes([datagram[pos + 11], datagram[pos + 12]]) as usize;
            pos += 13;
            if pos + frag_len > datagram.len() {
                return Err("truncated DTLS record body");
            }
            let raw_frag = &datagram[pos..pos + frag_len];
            pos += frag_len;

            if epoch < self.read_epoch {
                continue;
            }
            if epoch > self.read_epoch {
                return Err("unexpected DTLS epoch");
            }

            let decrypted;
            let payload: &[u8] = if epoch > 0 {
                let cipher = self
                    .read_cipher
                    .as_ref()
                    .ok_or("missing DTLS read cipher")?;
                decrypted = cipher.decrypt(epoch, seq, content_type, raw_frag)?;
                &decrypted
            } else {
                raw_frag
            };

            match content_type {
                CT_CHANGE_CIPHER_SPEC => {
                    if payload.len() != 1 || payload[0] != 1 {
                        return Err("invalid ChangeCipherSpec");
                    }
                    if !self.has_master {
                        return Err("ChangeCipherSpec before key derivation");
                    }
                    self.read_epoch += 1;
                    self.peer_ccs_received = true;
                }
                CT_ALERT => {
                    if payload.len() >= 2 && payload[0] == 2 {
                        return Err("received fatal DTLS alert");
                    }
                }
                CT_HANDSHAKE => {
                    self.handle_handshake_fragment(payload, &mut out_records)?;
                }
                _ => {}
            }
        }
        Ok(Self::pack_datagrams(out_records))
    }

    fn handle_handshake_fragment(
        &mut self,
        payload: &[u8],
        out_records: &mut Vec<Vec<u8>>,
    ) -> Result<(), &'static str> {
        let mut pos = 0usize;
        while pos < payload.len() {
            if pos + 12 > payload.len() {
                return Err("truncated DTLS handshake header");
            }
            let msg_type = payload[pos];
            let total_len = read_u24(&payload[pos + 1..pos + 4]);
            let msg_seq = u16::from_be_bytes([payload[pos + 4], payload[pos + 5]]);
            let frag_off = read_u24(&payload[pos + 6..pos + 9]);
            let frag_len = read_u24(&payload[pos + 9..pos + 12]);
            pos += 12;
            if pos + frag_len > payload.len() {
                return Err("truncated DTLS handshake fragment");
            }
            let chunk = &payload[pos..pos + frag_len];
            pos += frag_len;

            if msg_seq < self.rx_msg_seq {
                continue;
            }
            if frag_off == 0 && frag_len == total_len && msg_seq == self.rx_msg_seq {
                self.rx_msg_seq += 1;
                self.dispatch_handshake(msg_type, msg_seq, chunk, out_records)?;
                self.drain_ready_frags(out_records)?;
                continue;
            }
            let idx = if let Some(i) = self.frags.iter().position(|f| f.msg_seq == msg_seq) {
                i
            } else {
                if total_len > 65536 {
                    return Err("DTLS handshake message too large");
                }
                self.frags
                    .push(FragBuffer::new(msg_type, msg_seq, total_len));
                self.frags.len() - 1
            };
            self.frags[idx].insert(frag_off, chunk)?;
            self.drain_ready_frags(out_records)?;
        }
        Ok(())
    }

    fn drain_ready_frags(&mut self, out_records: &mut Vec<Vec<u8>>) -> Result<(), &'static str> {
        loop {
            let Some(pos) = self
                .frags
                .iter()
                .position(|f| f.msg_seq == self.rx_msg_seq && f.received == f.total_len)
            else {
                break;
            };
            let fb = self.frags.swap_remove(pos);
            self.rx_msg_seq += 1;
            self.dispatch_handshake(fb.msg_type, fb.msg_seq, &fb.data, out_records)?;
        }
        Ok(())
    }

    fn dispatch_handshake(
        &mut self,
        msg_type: u8,
        msg_seq: u16,
        body: &[u8],
        out_records: &mut Vec<Vec<u8>>,
    ) -> Result<(), &'static str> {
        match self.role {
            Role::Client => self.dispatch_client(msg_type, msg_seq, body, out_records),
            Role::Server => self.dispatch_server(msg_type, msg_seq, body, out_records),
        }
    }

    fn parse_certificate_msg(&mut self, body: &[u8]) -> Result<(), &'static str> {
        if body.len() < 6 {
            return Err("Certificate message too short");
        }
        let list_len = read_u24(&body[0..3]);
        if 3 + list_len > body.len() || list_len < 3 {
            return Err("invalid Certificate list length");
        }
        let cert_len = read_u24(&body[3..6]);
        if 6 + cert_len > 3 + list_len {
            return Err("invalid Certificate entry length");
        }
        let cert_der = &body[6..6 + cert_len];
        let fp = fingerprint_sha256(cert_der);
        if let Some(expected) = &self.expected_peer_fp {
            if normalize_fp(&fp) != *expected {
                return Err("peer DTLS certificate fingerprint mismatch");
            }
        }
        let pubkey = extract_p256_pubkey_from_cert(cert_der)?;
        self.peer_fp = Some(fp);
        self.peer_cert_pubkey = Some(pubkey);
        Ok(())
    }

    fn dispatch_client(
        &mut self,
        msg_type: u8,
        msg_seq: u16,
        body: &[u8],
        out_records: &mut Vec<Vec<u8>>,
    ) -> Result<(), &'static str> {
        if msg_type == HS_HELLO_VERIFY_REQUEST {
            if body.len() < 3 {
                return Err("HelloVerifyRequest too short");
            }
            let cookie_len = body[2] as usize;
            if 3 + cookie_len > body.len() {
                return Err("HelloVerifyRequest cookie truncated");
            }
            self.cookie = body[3..3 + cookie_len].to_vec();
            self.transcript.clear();
            let ch = self.encode_client_hello();
            let rec = self.wrap_handshake_record(HS_CLIENT_HELLO, &ch, true)?;
            out_records.push(rec);
            return Ok(());
        }

        if msg_type == HS_FINISHED {
            if !self.peer_ccs_received || body.len() != 12 {
                return Err("invalid Server Finished");
            }
            let expected = self.compute_verify_data(b"server finished");
            if !bool::from(expected.ct_eq(body)) {
                return Err("Server Finished verify_data mismatch");
            }
            let hs = Self::encode_handshake_message(msg_type, msg_seq, body);
            self.transcript.extend_from_slice(&hs);
            self.export_srtp_keys()?;
            self.state = HandshakeState::Established;
            return Ok(());
        }

        let hs = Self::encode_handshake_message(msg_type, msg_seq, body);
        self.transcript.extend_from_slice(&hs);

        match msg_type {
            HS_SERVER_HELLO => {
                if body.len() < 38 {
                    return Err("ServerHello too short");
                }
                self.server_random.copy_from_slice(&body[2..34]);
                let sid_len = body[34] as usize;
                let mut p = 35 + sid_len;
                if p + 3 > body.len() {
                    return Err("ServerHello truncated");
                }
                let cs = u16::from_be_bytes([body[p], body[p + 1]]);
                if cs != CS_ECDHE_ECDSA_AES_128_GCM_SHA256 {
                    return Err("unsupported ServerHello cipher suite");
                }
                p += 3;
                if p + 2 <= body.len() {
                    let ext_total = u16::from_be_bytes([body[p], body[p + 1]]) as usize;
                    p += 2;
                    let ext_end = (p + ext_total).min(body.len());
                    while p + 4 <= ext_end {
                        let etype = u16::from_be_bytes([body[p], body[p + 1]]);
                        let elen = u16::from_be_bytes([body[p + 2], body[p + 3]]) as usize;
                        p += 4;
                        if p + elen > ext_end {
                            break;
                        }
                        if etype == EXT_USE_SRTP && elen >= 4 {
                            let prof = u16::from_be_bytes([body[p + 2], body[p + 3]]);
                            self.negotiated_srtp = match prof {
                                SRTP_PROFILE_AEAD_AES_128_GCM => Some(SrtpProfile::AeadAes128Gcm),
                                SRTP_PROFILE_AES128_CM_SHA1_80 => {
                                    Some(SrtpProfile::Aes128CmHmacSha1_80)
                                }
                                _ => return Err("unsupported use_srtp profile"),
                            };
                        }
                        p += elen;
                    }
                }
                self.state = HandshakeState::ServerHelloReceived;
            }
            HS_CERTIFICATE => {
                self.parse_certificate_msg(body)?;
            }
            HS_SERVER_KEY_EXCHANGE => {
                if body.len() < 73 {
                    return Err("ServerKeyExchange too short");
                }
                if body[0] != 3 || body[1] != 0x00 || body[2] != 0x17 || body[3] != 65 {
                    return Err("unsupported ServerKeyExchange curve");
                }
                let mut eph_pub = [0u8; 65];
                eph_pub.copy_from_slice(&body[4..69]);
                let sig_len = u16::from_be_bytes([body[71], body[72]]) as usize;
                if 73 + sig_len > body.len() {
                    return Err("truncated ServerKeyExchange signature");
                }
                let sig = &body[73..73 + sig_len];
                let cert_pub = self
                    .peer_cert_pubkey
                    .ok_or("ServerKeyExchange before Certificate")?;
                let mut signed = Vec::with_capacity(64 + 69);
                signed.extend_from_slice(&self.client_random);
                signed.extend_from_slice(&self.server_random);
                signed.extend_from_slice(&body[0..69]);
                if !p256_verify_sha256(&cert_pub, &signed, sig) {
                    return Err("ServerKeyExchange signature invalid");
                }
                self.peer_ecdh_pubkey = Some(eph_pub);
            }
            HS_CERTIFICATE_REQUEST => {
                self.client_cert_requested = true;
            }
            HS_SERVER_HELLO_DONE => {
                let peer_ecdh = self
                    .peer_ecdh_pubkey
                    .ok_or("ServerHelloDone without ServerKeyExchange")?;
                if self.client_cert_requested {
                    let cert = self.encode_certificate();
                    out_records.push(self.wrap_handshake_record(HS_CERTIFICATE, &cert, true)?);
                }
                let cke = self.encode_client_key_exchange();
                out_records.push(self.wrap_handshake_record(HS_CLIENT_KEY_EXCHANGE, &cke, true)?);
                if self.client_cert_requested {
                    let cv = self.encode_certificate_verify()?;
                    out_records.push(self.wrap_handshake_record(
                        HS_CERTIFICATE_VERIFY,
                        &cv,
                        true,
                    )?);
                }
                self.derive_keys(&peer_ecdh)?;
                out_records.push(self.wrap_record(CT_CHANGE_CIPHER_SPEC, &[1])?);
                self.write_epoch += 1;
                self.write_seq = 0;
                let vd = self.compute_verify_data(b"client finished");
                out_records.push(self.wrap_handshake_record(HS_FINISHED, &vd, true)?);
                self.state = HandshakeState::ClientFlight2Sent;
            }
            _ => {}
        }
        Ok(())
    }

    fn dispatch_server(
        &mut self,
        msg_type: u8,
        msg_seq: u16,
        body: &[u8],
        out_records: &mut Vec<Vec<u8>>,
    ) -> Result<(), &'static str> {
        if msg_type == HS_CERTIFICATE_VERIFY {
            if body.len() < 4 {
                return Err("CertificateVerify too short");
            }
            let sig_len = u16::from_be_bytes([body[2], body[3]]) as usize;
            if 4 + sig_len > body.len() {
                return Err("CertificateVerify signature truncated");
            }
            let sig = &body[4..4 + sig_len];
            let cert_pub = self
                .peer_cert_pubkey
                .ok_or("CertificateVerify before client Certificate")?;
            if !p256_verify_sha256(&cert_pub, &self.transcript, sig) {
                return Err("CertificateVerify signature invalid");
            }
            let hs = Self::encode_handshake_message(msg_type, msg_seq, body);
            self.transcript.extend_from_slice(&hs);
            self.client_cert_verify_done = true;
            return Ok(());
        }

        if msg_type == HS_FINISHED {
            if !self.peer_ccs_received || !self.client_key_exchange_done || body.len() != 12 {
                return Err("invalid Client Finished");
            }
            if self.peer_cert_pubkey.is_some() && !self.client_cert_verify_done {
                return Err("missing client CertificateVerify");
            }
            let expected = self.compute_verify_data(b"client finished");
            if !bool::from(expected.ct_eq(body)) {
                return Err("Client Finished verify_data mismatch");
            }
            let hs = Self::encode_handshake_message(msg_type, msg_seq, body);
            self.transcript.extend_from_slice(&hs);

            out_records.push(self.wrap_record(CT_CHANGE_CIPHER_SPEC, &[1])?);
            self.write_epoch += 1;
            self.write_seq = 0;
            let svd = self.compute_verify_data(b"server finished");
            out_records.push(self.wrap_handshake_record(HS_FINISHED, &svd, true)?);
            self.export_srtp_keys()?;
            self.state = HandshakeState::Established;
            return Ok(());
        }

        let hs = Self::encode_handshake_message(msg_type, msg_seq, body);
        self.transcript.extend_from_slice(&hs);

        match msg_type {
            HS_CLIENT_HELLO => {
                if self.state != HandshakeState::Init {
                    return Ok(());
                }
                if body.len() < 38 {
                    return Err("ClientHello too short");
                }
                self.client_random.copy_from_slice(&body[2..34]);
                let mut p = 34usize;
                let sid_len = body[p] as usize;
                p += 1 + sid_len;
                if p >= body.len() {
                    return Err("ClientHello truncated at cookie");
                }
                let cookie_len = body[p] as usize;
                p += 1 + cookie_len;
                if p + 2 > body.len() {
                    return Err("ClientHello truncated at cipher suites");
                }
                let cs_len = u16::from_be_bytes([body[p], body[p + 1]]) as usize;
                p += 2;
                if p + cs_len > body.len() || (cs_len & 1) != 0 {
                    return Err("invalid ClientHello cipher suites");
                }
                let mut has_cs = false;
                for chunk in body[p..p + cs_len].chunks_exact(2) {
                    if u16::from_be_bytes([chunk[0], chunk[1]]) == CS_ECDHE_ECDSA_AES_128_GCM_SHA256
                    {
                        has_cs = true;
                        break;
                    }
                }
                if !has_cs {
                    return Err("ClientHello does not offer ECDHE_ECDSA_AES_128_GCM_SHA256");
                }
                p += cs_len;
                if p >= body.len() {
                    return Err("ClientHello truncated at compression");
                }
                let comp_len = body[p] as usize;
                p += 1 + comp_len;
                let mut offered_gcm = false;
                let mut offered_sha1 = false;
                if p + 2 <= body.len() {
                    let ext_total = u16::from_be_bytes([body[p], body[p + 1]]) as usize;
                    p += 2;
                    let ext_end = (p + ext_total).min(body.len());
                    while p + 4 <= ext_end {
                        let etype = u16::from_be_bytes([body[p], body[p + 1]]);
                        let elen = u16::from_be_bytes([body[p + 2], body[p + 3]]) as usize;
                        p += 4;
                        if p + elen > ext_end {
                            break;
                        }
                        if etype == EXT_USE_SRTP && elen >= 4 {
                            let plist_len = u16::from_be_bytes([body[p], body[p + 1]]) as usize;
                            let mut q = p + 2;
                            let q_end = (q + plist_len).min(p + elen);
                            while q + 2 <= q_end {
                                match u16::from_be_bytes([body[q], body[q + 1]]) {
                                    SRTP_PROFILE_AEAD_AES_128_GCM => offered_gcm = true,
                                    SRTP_PROFILE_AES128_CM_SHA1_80 => offered_sha1 = true,
                                    _ => {}
                                }
                                q += 2;
                            }
                        }
                        p += elen;
                    }
                }
                let chosen = if offered_gcm {
                    SrtpProfile::AeadAes128Gcm
                } else if offered_sha1 {
                    SrtpProfile::Aes128CmHmacSha1_80
                } else {
                    SrtpProfile::AeadAes128Gcm
                };
                self.negotiated_srtp = Some(chosen);

                let sh = self.encode_server_hello(chosen);
                out_records.push(self.wrap_handshake_record(HS_SERVER_HELLO, &sh, true)?);
                let cert = self.encode_certificate();
                out_records.push(self.wrap_handshake_record(HS_CERTIFICATE, &cert, true)?);
                let ske = self.encode_server_key_exchange()?;
                out_records.push(self.wrap_handshake_record(HS_SERVER_KEY_EXCHANGE, &ske, true)?);
                let cr = Self::encode_certificate_request();
                out_records.push(self.wrap_handshake_record(HS_CERTIFICATE_REQUEST, &cr, true)?);
                out_records.push(self.wrap_handshake_record(HS_SERVER_HELLO_DONE, &[], true)?);
                self.state = HandshakeState::ServerFlight1Sent;
            }
            HS_CERTIFICATE => {
                self.parse_certificate_msg(body)?;
            }
            HS_CLIENT_KEY_EXCHANGE => {
                if body.len() < 66 || body[0] != 65 {
                    return Err("invalid ClientKeyExchange");
                }
                let mut peer_pub = [0u8; 65];
                peer_pub.copy_from_slice(&body[1..66]);
                self.peer_ecdh_pubkey = Some(peer_pub);
                self.derive_keys(&peer_pub)?;
                self.client_key_exchange_done = true;
            }
            _ => {}
        }
        Ok(())
    }
}
