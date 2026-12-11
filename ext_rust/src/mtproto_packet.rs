use crate::{aes_ige::AesIge, allocate_ige_output};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};
use sha2::{Digest, Sha256};
use std::mem::MaybeUninit;
use subtle::ConstantTimeEq;

fn derive(auth: &[u8], message_key: &[u8], offset: usize) -> ([u8; 32], [u8; 32]) {
    let a = Sha256::new()
        .chain_update(message_key)
        .chain_update(&auth[offset..offset + 36])
        .finalize();
    let b = Sha256::new()
        .chain_update(&auth[offset + 40..offset + 76])
        .chain_update(message_key)
        .finalize();
    let mut key = [0; 32];
    let mut iv = [0; 32];
    key[..8].copy_from_slice(&a[..8]);
    key[8..24].copy_from_slice(&b[8..24]);
    key[24..].copy_from_slice(&a[24..]);
    iv[..8].copy_from_slice(&b[..8]);
    iv[8..24].copy_from_slice(&a[8..24]);
    iv[24..].copy_from_slice(&b[24..]);
    (key, iv)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(crate) fn mtproto_seal(
    py: Python<'_>,
    auth: &[u8],
    auth_key_id: &[u8],
    salt: &[u8],
    session_id: &[u8],
    msg_id: i64,
    seq: i32,
    body: &[u8],
    padding: &[u8],
) -> PyResult<Py<PyBytes>> {
    if auth.len() != 256 || auth_key_id.len() != 8 || salt.len() != 8 || session_id.len() != 8 {
        return Err(PyValueError::new_err("invalid MTProto session"));
    }
    let body_len = i32::try_from(body.len())
        .map_err(|_| PyValueError::new_err("MTProto body is too large"))?;
    let size = 32 + body.len() + padding.len();
    if !(12..=1024).contains(&padding.len()) || size % 16 != 0 {
        return Err(PyValueError::new_err("invalid MTProto padding"));
    }
    let mut plaintext = Vec::with_capacity(size);
    plaintext.extend_from_slice(salt);
    plaintext.extend_from_slice(session_id);
    plaintext.extend_from_slice(&msg_id.to_le_bytes());
    plaintext.extend_from_slice(&seq.to_le_bytes());
    plaintext.extend_from_slice(&body_len.to_le_bytes());
    plaintext.extend_from_slice(body);
    plaintext.extend_from_slice(padding);
    let digest = Sha256::new()
        .chain_update(&auth[88..120])
        .chain_update(&plaintext)
        .finalize();
    let message_key = &digest[8..24];
    let (key, iv) = derive(auth, message_key, 0);
    let cipher = AesIge::new(&plaintext, &key, &iv, 1).map_err(PyValueError::new_err)?;
    let mut prefix = [0; 28];
    prefix[..4].copy_from_slice(&((24 + size) as u32).to_le_bytes());
    prefix[4..12].copy_from_slice(auth_key_id);
    prefix[12..].copy_from_slice(message_key);
    allocate_ige_output(py, size, &prefix, |out| cipher.write(out))
}

#[pyfunction]
pub(crate) fn mtproto_open(
    py: Python<'_>,
    packet: &[u8],
    auth: &[u8],
    auth_key_id: &[u8],
    session_id: &[u8],
) -> PyResult<(i64, i32, Py<PyBytes>)> {
    if auth.len() != 256 || auth_key_id.len() != 8 || session_id.len() != 8 {
        return Err(PyValueError::new_err("invalid MTProto session"));
    }
    if packet.len() < 56 || (packet.len() - 24) % 16 != 0 {
        return Err(PyValueError::new_err("invalid MTProto packet length"));
    }
    if packet[..8] != *auth_key_id {
        return Err(PyValueError::new_err("auth key id mismatch"));
    }
    let message_key = &packet[8..24];
    let ciphertext = &packet[24..];
    let (key, iv) = derive(auth, message_key, 8);
    let cipher = AesIge::new(ciphertext, &key, &iv, 0).map_err(PyValueError::new_err)?;
    let mut output = vec![MaybeUninit::<u8>::uninit(); ciphertext.len()];
    cipher.write(&mut output);
    let plaintext = unsafe { std::slice::from_raw_parts(output.as_ptr().cast::<u8>(), output.len()) };
    let digest = Sha256::new()
        .chain_update(&auth[96..128])
        .chain_update(plaintext)
        .finalize();
    if !bool::from(digest[8..24].ct_eq(message_key)) {
        return Err(PyValueError::new_err("msg_key mismatch"));
    }
    if plaintext[8..16] != *session_id {
        return Err(PyValueError::new_err("session id mismatch"));
    }
    let msg_id = i64::from_le_bytes(plaintext[16..24].try_into().unwrap());
    let seq = i32::from_le_bytes(plaintext[24..28].try_into().unwrap());
    let size = i32::from_le_bytes(plaintext[28..32].try_into().unwrap());
    let size = usize::try_from(size).map_err(|_| PyValueError::new_err("invalid MTProto body length"))?;
    if size > plaintext.len() - 32 {
        return Err(PyValueError::new_err("invalid MTProto body length"));
    }
    Ok((msg_id, seq, PyBytes::new(py, &plaintext[32..32 + size]).unbind()))
}
