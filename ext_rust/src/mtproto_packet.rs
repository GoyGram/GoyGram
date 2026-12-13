use crate::{aes_ige::AesIge, allocate_ige_output, bulk_crypto};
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
    seal_into(
        auth,
        auth_key_id,
        salt,
        session_id,
        msg_id,
        seq,
        &[body],
        padding,
        |size, prefix, cipher| {
            allocate_ige_output(py, size, prefix, |out| {
                bulk_crypto(py, size, || cipher.write(out));
            })
        },
    )
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn seal_into<T>(
    auth: &[u8],
    auth_key_id: &[u8],
    salt: &[u8],
    session_id: &[u8],
    msg_id: i64,
    seq: i32,
    parts: &[&[u8]],
    padding: &[u8],
    output: impl FnOnce(usize, &[u8], AesIge<'_>) -> PyResult<T>,
) -> PyResult<T> {
    if auth.len() != 256 || auth_key_id.len() != 8 || salt.len() != 8 || session_id.len() != 8 {
        return Err(PyValueError::new_err("invalid MTProto session"));
    }
    let length: usize = parts.iter().map(|part| part.len()).sum();
    let body_len = i32::try_from(length)
        .map_err(|_| PyValueError::new_err("MTProto body is too large"))?;
    let size = 32 + length + padding.len();
    if !(12..=1024).contains(&padding.len()) || size % 16 != 0 {
        return Err(PyValueError::new_err("invalid MTProto padding"));
    }
    let mut stack = [0u8; 512];
    let mut heap = Vec::new();
    let plaintext: &[u8] = if size <= stack.len() {
        stack[..8].copy_from_slice(salt);
        stack[8..16].copy_from_slice(session_id);
        stack[16..24].copy_from_slice(&msg_id.to_le_bytes());
        stack[24..28].copy_from_slice(&seq.to_le_bytes());
        stack[28..32].copy_from_slice(&body_len.to_le_bytes());
        let mut pos = 32;
        for part in parts {
            let end = pos + part.len();
            stack[pos..end].copy_from_slice(part);
            pos = end;
        }
        stack[pos..size].copy_from_slice(padding);
        &stack[..size]
    } else {
        heap.reserve_exact(size);
        heap.extend_from_slice(salt);
        heap.extend_from_slice(session_id);
        heap.extend_from_slice(&msg_id.to_le_bytes());
        heap.extend_from_slice(&seq.to_le_bytes());
        heap.extend_from_slice(&body_len.to_le_bytes());
        for part in parts {
            heap.extend_from_slice(part);
        }
        heap.extend_from_slice(padding);
        &heap
    };
    let digest = Sha256::new()
        .chain_update(&auth[88..120])
        .chain_update(plaintext)
        .finalize();
    let message_key = &digest[8..24];
    let (key, iv) = derive(auth, message_key, 0);
    let cipher = AesIge::new(plaintext, &key, &iv, 1).map_err(PyValueError::new_err)?;
    let mut prefix = [0; 28];
    prefix[..4].copy_from_slice(&((24 + size) as u32).to_le_bytes());
    prefix[4..12].copy_from_slice(auth_key_id);
    prefix[12..].copy_from_slice(message_key);
    output(size, &prefix, cipher)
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

#[pyfunction]
pub(crate) fn mtproto_open(
    py: Python<'_>,
    packet: &[u8],
    auth: &[u8],
    auth_key_id: &[u8],
    session_id: &[u8],
) -> PyResult<(i64, i32, Py<PyBytes>)> {
    let (msg_id, seq, plaintext) = decrypt(py, packet, auth, auth_key_id, session_id)?;
    Ok((msg_id, seq, PyBytes::new(py, plaintext.bytes()).unbind()))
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

pub(crate) fn decrypt(
    py: Python<'_>,
    packet: &[u8],
    auth: &[u8],
    auth_key_id: &[u8],
    session_id: &[u8],
) -> PyResult<(i64, i32, Plain)> {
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
    let mut heap = Vec::<u8>::new();
    let output = if ciphertext.len() <= stack.len() {
        &mut stack[..ciphertext.len()]
    } else {
        heap.reserve_exact(ciphertext.len());
        &mut heap.spare_capacity_mut()[..ciphertext.len()]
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
    if heap.capacity() > 0 {
        unsafe {
            heap.set_len(32 + size);
        }
        Ok((msg_id, seq, Plain::Heap(heap)))
    } else {
        Ok((msg_id, seq, Plain::Stack(stack, size)))
    }
}

pub(crate) enum Plain {
    Heap(Vec<u8>),
    Stack([MaybeUninit<u8>; 512], usize),
}

impl Plain {
    pub(crate) fn bytes(&self) -> &[u8] {
        match self {
            Self::Heap(buf) => &buf[32..],
            Self::Stack(buf, size) => unsafe {
                std::slice::from_raw_parts(buf[32..].as_ptr().cast::<u8>(), *size)
            },
        }
    }
    pub(crate) fn payload(self) -> goygram_net::envelope::Payload {
        use goygram_net::envelope::Payload;
        match self {
            Self::Heap(buf) => {
                let len = buf.len();
                Payload::new(buf).slice(32..len).unwrap()
            }
            _ => Payload::new(self.bytes().to_vec()),
        }
    }
}
