use crate::{aes_ige::AesIge, allocate_ige_output, bulk_crypto};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyBytes, PyDict},
};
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
    allocate_ige_output(py, size, &prefix, |out| {
        bulk_crypto(py, size, || cipher.write(out));
    })
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(crate) fn mtproto_seal_rpc(
    py: Python<'_>,
    auth: &[u8],
    auth_key_id: &[u8],
    salt: &[u8],
    session_id: &[u8],
    msg_id: i64,
    seq: i32,
    method: &str,
    args: Bound<'_, PyDict>,
    random_padding: &[u8],
) -> PyResult<Py<PyBytes>> {
    let body = crate::tl_encode::encode_rpc_method(method, &args)?;
    let padding_len = 12 + ((16 - ((44 + body.len()) % 16)) % 16);
    let padding = random_padding
        .get(..padding_len)
        .ok_or_else(|| PyValueError::new_err("invalid MTProto padding"))?;
    mtproto_seal(
        py,
        auth,
        auth_key_id,
        salt,
        session_id,
        msg_id,
        seq,
        &body,
        padding,
    )
}

#[inline]
fn body_size(plaintext_len: usize, declared: i32, msg_id: i64) -> Result<usize, &'static str> {
    if msg_id & 1 == 0 {
        return Err("invalid MTProto server message id");
    }
    let size = usize::try_from(declared).map_err(|_| "invalid MTProto body length")?;
    if size < 4 || size % 4 != 0 {
        return Err("invalid MTProto body length");
    }
    let padding_len = plaintext_len
        .checked_sub(32 + size)
        .ok_or("invalid MTProto body length")?;
    if !(12..=1024).contains(&padding_len) {
        return Err("invalid MTProto padding");
    }
    Ok(size)
}

fn open_packet(
    py: Python<'_>,
    packet: &[u8],
    auth: &[u8],
    auth_key_id: &[u8],
    session_id: &[u8],
    split_rpc: bool,
) -> PyResult<ReceivedFrame> {
    if auth.len() != 256 || auth_key_id.len() != 8 || session_id.len() != 8 {
        return Err(PyValueError::new_err("invalid MTProto session"));
    }
    if packet.len() < 72 || (packet.len() - 24) % 16 != 0 {
        return Err(PyValueError::new_err("invalid MTProto packet length"));
    }
    if packet[..8] != *auth_key_id {
        return Err(PyValueError::new_err("auth key id mismatch"));
    }
    let message_key = &packet[8..24];
    let ciphertext = &packet[24..];
    let (key, iv) = derive(auth, message_key, 8);
    let cipher = AesIge::new(ciphertext, &key, &iv, 0).map_err(PyValueError::new_err)?;
    let mut stack = [MaybeUninit::<u8>::uninit(); 512];
    let mut heap;
    let output = if ciphertext.len() <= stack.len() {
        &mut stack[..ciphertext.len()]
    } else {
        heap = vec![MaybeUninit::<u8>::uninit(); ciphertext.len()];
        heap.as_mut_slice()
    };
    let digest = bulk_crypto(py, ciphertext.len(), || {
        cipher.write(output);
        let plaintext =
            unsafe { std::slice::from_raw_parts(output.as_ptr().cast::<u8>(), output.len()) };
        Sha256::new()
            .chain_update(&auth[96..128])
            .chain_update(plaintext)
            .finalize()
    });
    let plaintext =
        unsafe { std::slice::from_raw_parts(output.as_ptr().cast::<u8>(), output.len()) };
    if !bool::from(digest[8..24].ct_eq(message_key)) {
        return Err(PyValueError::new_err("msg_key mismatch"));
    }
    if plaintext[8..16] != *session_id {
        return Err(PyValueError::new_err("session id mismatch"));
    }
    let msg_id = i64::from_le_bytes(plaintext[16..24].try_into().unwrap());
    let seq = i32::from_le_bytes(plaintext[24..28].try_into().unwrap());
    let declared = i32::from_le_bytes(plaintext[28..32].try_into().unwrap());
    let size = body_size(plaintext.len(), declared, msg_id).map_err(PyValueError::new_err)?;
    let body = &plaintext[32..32 + size];
    let is_rpc = body[..4] == 0xf35c6d01u32.to_le_bytes();
    if is_rpc && body.len() < 16 {
        return Err(PyValueError::new_err("invalid MTProto RPC result length"));
    }
    if split_rpc && is_rpc {
        let request = i64::from_le_bytes(body[4..12].try_into().unwrap());
        let qr_prefix = body[..body.len().min(15)]
            .windows(4)
            .any(|w| w == [0x91, 0xe6, 0x4f, 0x56]);
        return Ok((
            msg_id,
            seq,
            Some(request),
            qr_prefix,
            PyBytes::new(py, &body[12..]).unbind(),
        ));
    }
    Ok((msg_id, seq, None, false, PyBytes::new(py, body).unbind()))
}

type ReceivedFrame = (i64, i32, Option<i64>, bool, Py<PyBytes>);

#[pyfunction]
pub(crate) fn mtproto_open(
    py: Python<'_>,
    packet: &[u8],
    auth: &[u8],
    auth_key_id: &[u8],
    session_id: &[u8],
) -> PyResult<(i64, i32, Py<PyBytes>)> {
    let (id, seq, _, _, body) = open_packet(py, packet, auth, auth_key_id, session_id, false)?;
    Ok((id, seq, body))
}

#[pyfunction]
pub(crate) fn mtproto_open_frames(
    py: Python<'_>,
    data: &[u8],
    auth: &[u8],
    auth_key_id: &[u8],
    session_id: &[u8],
) -> PyResult<(usize, Vec<ReceivedFrame>, usize)> {
    if auth.len() != 256 || auth_key_id.len() != 8 || session_id.len() != 8 {
        return Err(PyValueError::new_err("invalid MTProto session"));
    }
    let mut pos = 0;
    let mut frames = Vec::new();
    let mut rejected = 0;
    for _ in 0..64 {
        let rest = &data[pos..];
        let Some(header) = rest.get(..4) else {
            break;
        };
        let length = u32::from_le_bytes(header.try_into().unwrap()) as usize;
        if length > rest.len() - 4 {
            break;
        }
        match open_packet(
            py,
            &rest[4..4 + length],
            auth,
            auth_key_id,
            session_id,
            true,
        ) {
            Ok(frame) => frames.push(frame),
            Err(_) => rejected += 1,
        }
        pos += 4 + length;
    }
    Ok((pos, frames, rejected))
}

#[cfg(test)]
mod tests {
    use super::body_size;

    #[test]
    fn receive_metadata_uses_aligned_body_and_inclusive_padding_bounds() {
        assert_eq!(body_size(48, 4, 17), Ok(4));
        assert_eq!(body_size(1072, 16, 21), Ok(16));
        assert_eq!(body_size(47, 4, 17), Err("invalid MTProto padding"));
        assert_eq!(body_size(1073, 16, 21), Err("invalid MTProto padding"));
        assert_eq!(body_size(48, 5, 17), Err("invalid MTProto body length"));
        assert_eq!(body_size(48, 0, 17), Err("invalid MTProto body length"));
        assert_eq!(body_size(48, 20, 17), Err("invalid MTProto body length"));
        assert_eq!(
            body_size(48, 4, 16),
            Err("invalid MTProto server message id")
        );
    }
}
