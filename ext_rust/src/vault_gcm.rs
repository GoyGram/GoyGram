use crate::bulk_crypto;
use aes_gcm::{aead::inout::InOutBuf, AeadInOut, Aes256Gcm, KeyInit, Nonce, Tag};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyModule};
use zeroize::{Zeroize, ZeroizeOnDrop};

const NONCE_LEN: usize = 12;
const TAG_LEN: usize = 16;

fn new_cipher(key: &[u8]) -> PyResult<Aes256Gcm> {
    fn assert_zeroize_on_drop<T: ZeroizeOnDrop>() {}
    assert_zeroize_on_drop::<Aes256Gcm>();
    Aes256Gcm::new_from_slice(key)
        .map_err(|e| PyRuntimeError::new_err(format!("AES-GCM key error: {e}")))
}

fn nonce_bytes(nonce: &[u8]) -> PyResult<[u8; NONCE_LEN]> {
    nonce
        .try_into()
        .map_err(|_| PyValueError::new_err("AES-GCM nonce must be 12 bytes"))
}

fn encrypt(
    cipher: &Aes256Gcm,
    py: Python<'_>,
    nonce: &[u8],
    plaintext: &[u8],
    aad: &[u8],
) -> PyResult<Py<PyBytes>> {
    let nonce = Nonce::from(nonce_bytes(nonce)?);
    let size = plaintext
        .len()
        .checked_add(TAG_LEN)
        .filter(|&n| n <= isize::MAX as usize)
        .ok_or_else(|| PyValueError::new_err("AES-GCM output is too large"))?;
    let output = PyBytes::new_with(py, size, |output| {
        let (body, tag) = output.split_at_mut(plaintext.len());
        match bulk_crypto(py, plaintext.len(), || {
            let buffer = InOutBuf::new(plaintext, body).expect("same length");
            cipher.encrypt_inout_detached(&nonce, aad, buffer)
        }) {
            Ok(auth) => {
                tag.copy_from_slice(&auth);
                Ok(())
            }
            Err(e) => {
                output.zeroize();
                Err(PyRuntimeError::new_err(format!(
                    "AES-GCM encrypt error: {e}"
                )))
            }
        }
    })?;
    Ok(output.unbind())
}

fn decrypt(
    cipher: &Aes256Gcm,
    py: Python<'_>,
    nonce: &[u8],
    ciphertext: &[u8],
    aad: &[u8],
) -> PyResult<Py<PyBytes>> {
    let nonce = Nonce::from(nonce_bytes(nonce)?);
    let size = ciphertext
        .len()
        .checked_sub(TAG_LEN)
        .ok_or_else(|| PyRuntimeError::new_err("AES-GCM decrypt error: aead::Error"))?;
    let (body, tag) = ciphertext.split_at(size);
    let tag = Tag::from(<[u8; TAG_LEN]>::try_from(tag).expect("fixed tag length"));
    let output = PyBytes::new_with(py, size, |output| {
        bulk_crypto(py, size, || {
            let buffer = InOutBuf::new(body, &mut *output).expect("same length");
            cipher.decrypt_inout_detached(&nonce, aad, buffer, &tag)
        })
            .map_err(|e| {
                output.zeroize();
                PyRuntimeError::new_err(format!("AES-GCM decrypt error: {e}"))
            })
    })?;
    Ok(output.unbind())
}

#[pyclass(module = "goygram.ext")]
struct AesGcmContext {
    cipher: Option<Box<Aes256Gcm>>,
}

impl AesGcmContext {
    fn cipher(&self) -> PyResult<&Aes256Gcm> {
        self.cipher
            .as_deref()
            .ok_or_else(|| PyRuntimeError::new_err("AES-GCM context is closed"))
    }
}

#[pymethods]
impl AesGcmContext {
    #[new]
    fn new(key: &[u8]) -> PyResult<Self> {
        Ok(Self {
            cipher: Some(Box::new(new_cipher(key)?)),
        })
    }

    fn encrypt(
        &self,
        py: Python<'_>,
        nonce: &[u8],
        plaintext: &[u8],
        aad: &[u8],
    ) -> PyResult<Py<PyBytes>> {
        encrypt(self.cipher()?, py, nonce, plaintext, aad)
    }

    fn decrypt(
        &self,
        py: Python<'_>,
        nonce: &[u8],
        ciphertext: &[u8],
        aad: &[u8],
    ) -> PyResult<Py<PyBytes>> {
        decrypt(self.cipher()?, py, nonce, ciphertext, aad)
    }

    fn close(&mut self) {
        drop(self.cipher.take());
    }

    fn __enter__(slf: PyRef<'_, Self>) -> PyResult<PyRef<'_, Self>> {
        slf.cipher()?;
        Ok(slf)
    }

    fn __exit__(
        &mut self,
        _exc_type: &Bound<'_, PyAny>,
        _exc: &Bound<'_, PyAny>,
        _traceback: &Bound<'_, PyAny>,
    ) {
        self.close();
    }
}

#[pyfunction]
fn aes_gcm_encrypt(
    py: Python<'_>,
    key: &[u8],
    nonce: &[u8],
    plaintext: &[u8],
    aad: &[u8],
) -> PyResult<Py<PyBytes>> {
    encrypt(&new_cipher(key)?, py, nonce, plaintext, aad)
}

#[pyfunction]
fn aes_gcm_decrypt(
    py: Python<'_>,
    key: &[u8],
    nonce: &[u8],
    ciphertext: &[u8],
    aad: &[u8],
) -> PyResult<Py<PyBytes>> {
    decrypt(&new_cipher(key)?, py, nonce, ciphertext, aad)
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<AesGcmContext>()?;
    m.add_function(wrap_pyfunction!(aes_gcm_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(aes_gcm_decrypt, m)?)?;
    Ok(())
}
