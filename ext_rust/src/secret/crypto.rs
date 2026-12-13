use crate::aes_ige::aes_ige_in_place;
use md5::{Digest as _, Md5};
use subtle::ConstantTimeEq;
use zeroize::Zeroizing;

#[cfg(all(
    feature = "gcm-asm",
    target_arch = "x86_64",
    target_os = "linux",
    target_env = "gnu"
))]
pub(crate) fn sha256_two(a: &[u8], b: &[u8]) -> [u8; 32] {
    use aws_lc_sys::{SHA256_Final, SHA256_Init, SHA256_Update, SHA256_CTX};
    use std::mem::MaybeUninit;
    let mut out = [0u8; 32];
    unsafe {
        let mut ctx = MaybeUninit::<SHA256_CTX>::uninit();
        SHA256_Init(ctx.as_mut_ptr());
        SHA256_Update(ctx.as_mut_ptr(), a.as_ptr().cast(), a.len());
        SHA256_Update(ctx.as_mut_ptr(), b.as_ptr().cast(), b.len());
        SHA256_Final(out.as_mut_ptr(), ctx.as_mut_ptr());
    }
    out
}

#[cfg(not(all(
    feature = "gcm-asm",
    target_arch = "x86_64",
    target_os = "linux",
    target_env = "gnu"
)))]
pub(crate) fn sha256_two(a: &[u8], b: &[u8]) -> [u8; 32] {
    use sha2::{Digest, Sha256};
    let mut h = Sha256::new();
    h.update(a);
    h.update(b);
    h.finalize().into()
}

#[cfg(all(
    feature = "gcm-asm",
    target_arch = "x86_64",
    target_os = "linux",
    target_env = "gnu"
))]
pub(crate) fn sha256_one(a: &[u8]) -> [u8; 32] {
    let mut out = [0u8; 32];
    unsafe {
        aws_lc_sys::SHA256(a.as_ptr(), a.len(), out.as_mut_ptr());
    }
    out
}

#[cfg(not(all(
    feature = "gcm-asm",
    target_arch = "x86_64",
    target_os = "linux",
    target_env = "gnu"
)))]
pub(crate) fn sha256_one(a: &[u8]) -> [u8; 32] {
    use sha2::{Digest, Sha256};
    Sha256::digest(a).into()
}

#[cfg(all(
    feature = "gcm-asm",
    target_arch = "x86_64",
    target_os = "linux",
    target_env = "gnu"
))]
pub(crate) fn sha1_one(a: &[u8]) -> [u8; 20] {
    let mut out = [0u8; 20];
    unsafe {
        aws_lc_sys::SHA1(a.as_ptr(), a.len(), out.as_mut_ptr());
    }
    out
}

#[cfg(not(all(
    feature = "gcm-asm",
    target_arch = "x86_64",
    target_os = "linux",
    target_env = "gnu"
)))]
pub(crate) fn sha1_one(a: &[u8]) -> [u8; 20] {
    use sha1::{Digest, Sha1};
    Sha1::digest(a).into()
}

pub(crate) fn key_fingerprint(key: &[u8; 256]) -> i64 {
    let h = sha1_one(key);
    i64::from_le_bytes(h[12..20].try_into().unwrap())
}

pub(crate) fn visual_fingerprint(key: &[u8; 256]) -> [u8; 52] {
    let h1 = sha1_one(key);
    let h2 = sha256_one(key);
    let mut out = [0u8; 52];
    out[..20].copy_from_slice(&h1);
    out[20..].copy_from_slice(&h2);
    out
}

pub(crate) fn file_key_fingerprint(key: &[u8; 32], iv: &[u8; 32]) -> i32 {
    let mut h = Md5::new();
    h.update(key);
    h.update(iv);
    let d: [u8; 16] = h.finalize().into();
    let a = i32::from_le_bytes(d[0..4].try_into().unwrap());
    let b = i32::from_le_bytes(d[4..8].try_into().unwrap());
    a ^ b
}

pub(crate) fn e2e_kdf_v2(
    key: &[u8; 256],
    msg_key: &[u8; 16],
    x: usize,
) -> (Zeroizing<[u8; 32]>, Zeroizing<[u8; 32]>) {
    let sha_a = Zeroizing::new(sha256_two(msg_key, &key[x..x + 36]));
    let sha_b = Zeroizing::new(sha256_two(&key[40 + x..76 + x], msg_key));
    let mut aes_key = Zeroizing::new([0u8; 32]);
    let mut aes_iv = Zeroizing::new([0u8; 32]);
    aes_key[0..8].copy_from_slice(&sha_a[0..8]);
    aes_key[8..24].copy_from_slice(&sha_b[8..24]);
    aes_key[24..32].copy_from_slice(&sha_a[24..32]);
    aes_iv[0..8].copy_from_slice(&sha_b[0..8]);
    aes_iv[8..24].copy_from_slice(&sha_a[8..24]);
    aes_iv[24..32].copy_from_slice(&sha_b[24..32]);
    (aes_key, aes_iv)
}

pub(crate) fn seal_e2e_into(
    scratch: &mut Vec<u8>,
    key: &[u8; 256],
    fp: i64,
    is_creator: bool,
    payload: &[u8],
) -> Result<(), &'static str> {
    let body_len = 4usize
        .checked_add(payload.len())
        .ok_or("secret payload overflow")?;
    let mut pad = 12 + ((16 - ((body_len + 12) % 16)) % 16);
    let mut extra = [0u8; 1];
    getrandom::fill(&mut extra).map_err(|_| "random generator failed")?;
    pad += ((extra[0] as usize) & 0x03) * 16;
    let plain_len = body_len + pad;
    let total_len = 24 + plain_len;
    scratch.clear();
    scratch.reserve(total_len);
    scratch.extend_from_slice(&fp.to_le_bytes());
    scratch.extend_from_slice(&[0u8; 16]);
    scratch.extend_from_slice(&(payload.len() as u32).to_le_bytes());
    scratch.extend_from_slice(payload);
    let pad_start = scratch.len();
    scratch.resize(total_len, 0);
    getrandom::fill(&mut scratch[pad_start..total_len]).map_err(|_| "random generator failed")?;
    let x = if is_creator { 0 } else { 8 };
    let msg_key_large = sha256_two(&key[88 + x..120 + x], &scratch[24..total_len]);
    let msg_key: [u8; 16] = msg_key_large[8..24].try_into().unwrap();
    scratch[8..24].copy_from_slice(&msg_key);
    let (aes_key, mut aes_iv) = e2e_kdf_v2(key, &msg_key, x);
    aes_ige_in_place(&mut scratch[24..total_len], &aes_key, &mut aes_iv, true)
}

pub(crate) fn open_e2e_into<'a>(
    scratch: &'a mut Vec<u8>,
    key: &[u8; 256],
    is_creator: bool,
    packet: &[u8],
) -> Result<&'a [u8], &'static str> {
    if packet.len() < 40 || !(packet.len() - 24).is_multiple_of(16) {
        return Err("invalid encrypted secret packet length");
    }
    let msg_key: [u8; 16] = packet[8..24].try_into().unwrap();
    let enc_len = packet.len() - 24;
    scratch.clear();
    scratch.extend_from_slice(&packet[24..]);
    let x = if is_creator { 8 } else { 0 };
    let (aes_key, mut aes_iv) = e2e_kdf_v2(key, &msg_key, x);
    aes_ige_in_place(&mut scratch[..enc_len], &aes_key, &mut aes_iv, false)?;
    let expected = sha256_two(&key[88 + x..120 + x], &scratch[..enc_len]);
    if !bool::from(expected[8..24].ct_eq(&msg_key)) {
        return Err("secret message key mismatch");
    }
    let payload_len = u32::from_le_bytes(scratch[0..4].try_into().unwrap()) as usize;
    if payload_len > enc_len - 4 {
        return Err("secret payload length exceeds packet");
    }
    let pad = enc_len - 4 - payload_len;
    if !(12..=1024).contains(&pad) {
        return Err("secret padding out of range");
    }
    Ok(&scratch[4..4 + payload_len])
}
