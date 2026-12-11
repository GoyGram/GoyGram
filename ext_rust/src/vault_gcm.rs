use crate::bulk_crypto;
use aes_gcm::{aead::inout::InOutBuf, AeadInOut, Aes256Gcm, KeyInit, Nonce, Tag};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyModule};
use zeroize::{Zeroize, ZeroizeOnDrop};

const NONCE_LEN: usize = 12;
const TAG_LEN: usize = 16;

#[cfg(all(
    feature = "gcm-asm",
    target_arch = "x86_64",
    target_os = "linux",
    target_env = "gnu"
))]
#[path = "vault_gcm_asm.rs"]
mod gcm_asm;

enum CipherRef<'a> {
    Rust(&'a Aes256Gcm),
    #[cfg(all(
        feature = "gcm-asm",
        target_arch = "x86_64",
        target_os = "linux",
        target_env = "gnu"
    ))]
    Asm(&'a gcm_asm::AsmCipher),
}

enum OwnedCipher {
    Rust(Box<Aes256Gcm>),
    #[cfg(all(
        feature = "gcm-asm",
        target_arch = "x86_64",
        target_os = "linux",
        target_env = "gnu"
    ))]
    Asm(gcm_asm::AsmCipher),
}

impl OwnedCipher {
    fn as_ref(&self) -> CipherRef<'_> {
        match self {
            Self::Rust(cipher) => CipherRef::Rust(cipher),
            #[cfg(all(
                feature = "gcm-asm",
                target_arch = "x86_64",
                target_os = "linux",
                target_env = "gnu"
            ))]
            Self::Asm(cipher) => CipherRef::Asm(cipher),
        }
    }
}

#[cfg(all(
    feature = "gcm-asm",
    target_arch = "x86_64",
    target_os = "linux",
    target_env = "gnu"
))]
fn optional_asm(key: &[u8], requested: bool) -> PyResult<Option<gcm_asm::AsmCipher>> {
    if !requested || !gcm_asm::available() {
        return Ok(None);
    }
    let key = <&[u8; 32]>::try_from(key)
        .map_err(|_| PyRuntimeError::new_err("AES-GCM key error: Invalid Length"))?;
    gcm_asm::AsmCipher::new(key)
        .map(Some)
        .map_err(|_| PyRuntimeError::new_err("AES-GCM key error: Invalid Length"))
}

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
    cipher: CipherRef<'_>,
    py: Python<'_>,
    nonce: &[u8],
    plaintext: &[u8],
    aad: &[u8],
) -> PyResult<Py<PyBytes>> {
    let nonce = nonce_bytes(nonce)?;
    let size = plaintext
        .len()
        .checked_add(TAG_LEN)
        .filter(|&n| n <= isize::MAX as usize)
        .ok_or_else(|| PyValueError::new_err("AES-GCM output is too large"))?;
    let output = PyBytes::new_with(py, size, |output| {
        let (body, tag) = output.split_at_mut(plaintext.len());
        let result = bulk_crypto(py, plaintext.len(), || match cipher {
            CipherRef::Rust(cipher) => {
                let buffer = InOutBuf::new(plaintext, body).expect("same length");
                cipher
                    .encrypt_inout_detached(&Nonce::from(nonce), aad, buffer)
                    .map(|auth| tag.copy_from_slice(&auth))
                    .map_err(|_| ())
            }
            #[cfg(all(
                feature = "gcm-asm",
                target_arch = "x86_64",
                target_os = "linux",
                target_env = "gnu"
            ))]
            CipherRef::Asm(cipher) => cipher.encrypt(&nonce, aad, plaintext, body, tag),
        });
        result.map_err(|_| {
            output.zeroize();
            PyRuntimeError::new_err("AES-GCM encrypt error: aead::Error")
        })
    })?;
    Ok(output.unbind())
}

fn decrypt(
    cipher: CipherRef<'_>,
    py: Python<'_>,
    nonce: &[u8],
    ciphertext: &[u8],
    aad: &[u8],
) -> PyResult<Py<PyBytes>> {
    let nonce = nonce_bytes(nonce)?;
    let size = ciphertext
        .len()
        .checked_sub(TAG_LEN)
        .ok_or_else(|| PyRuntimeError::new_err("AES-GCM decrypt error: aead::Error"))?;
    let (body, tag) = ciphertext.split_at(size);
    let output = PyBytes::new_with(py, size, |output| {
        let result = bulk_crypto(py, size, || match cipher {
            CipherRef::Rust(cipher) => {
                let tag = Tag::from(<[u8; TAG_LEN]>::try_from(tag).expect("fixed tag length"));
                let buffer = InOutBuf::new(body, &mut *output).expect("same length");
                cipher
                    .decrypt_inout_detached(&Nonce::from(nonce), aad, buffer, &tag)
                    .map_err(|_| ())
            }
            #[cfg(all(
                feature = "gcm-asm",
                target_arch = "x86_64",
                target_os = "linux",
                target_env = "gnu"
            ))]
            CipherRef::Asm(cipher) => cipher.decrypt(&nonce, aad, body, tag, &mut *output),
        });
        result.map_err(|_| {
            output.zeroize();
            PyRuntimeError::new_err("AES-GCM decrypt error: aead::Error")
        })
    })?;
    Ok(output.unbind())
}

#[pyclass(module = "goygram.ext")]
struct AesGcmContext {
    cipher: Option<OwnedCipher>,
}

impl AesGcmContext {
    fn cipher(&self) -> PyResult<CipherRef<'_>> {
        self.cipher
            .as_ref()
            .map(OwnedCipher::as_ref)
            .ok_or_else(|| PyRuntimeError::new_err("AES-GCM context is closed"))
    }
}

#[pymethods]
impl AesGcmContext {
    #[new]
    #[pyo3(signature = (key, *, bulk=None))]
    fn new(key: &[u8], bulk: Option<bool>) -> PyResult<Self> {
        #[cfg(all(
            feature = "gcm-asm",
            target_arch = "x86_64",
            target_os = "linux",
            target_env = "gnu"
        ))]
        if let Some(cipher) = optional_asm(key, bulk.unwrap_or(true))? {
            return Ok(Self {
                cipher: Some(OwnedCipher::Asm(cipher)),
            });
        }
        let _ = bulk;
        Ok(Self {
            cipher: Some(OwnedCipher::Rust(Box::new(new_cipher(key)?))),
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
    #[cfg(all(
        feature = "gcm-asm",
        target_arch = "x86_64",
        target_os = "linux",
        target_env = "gnu"
    ))]
    if let Some(cipher) = optional_asm(key, gcm_asm::bulk(plaintext.len()))? {
        return encrypt(CipherRef::Asm(&cipher), py, nonce, plaintext, aad);
    }
    encrypt(
        CipherRef::Rust(&new_cipher(key)?),
        py,
        nonce,
        plaintext,
        aad,
    )
}

#[pyfunction]
fn aes_gcm_decrypt(
    py: Python<'_>,
    key: &[u8],
    nonce: &[u8],
    ciphertext: &[u8],
    aad: &[u8],
) -> PyResult<Py<PyBytes>> {
    #[cfg(all(
        feature = "gcm-asm",
        target_arch = "x86_64",
        target_os = "linux",
        target_env = "gnu"
    ))]
    if let Some(cipher) =
        optional_asm(key, gcm_asm::bulk(ciphertext.len().saturating_sub(TAG_LEN)))?
    {
        return decrypt(CipherRef::Asm(&cipher), py, nonce, ciphertext, aad);
    }
    decrypt(
        CipherRef::Rust(&new_cipher(key)?),
        py,
        nonce,
        ciphertext,
        aad,
    )
}

#[pyfunction]
fn _aes_gcm_asm_status() -> (bool, bool) {
    #[cfg(all(
        feature = "gcm-asm",
        target_arch = "x86_64",
        target_os = "linux",
        target_env = "gnu"
    ))]
    {
        (true, gcm_asm::available())
    }
    #[cfg(not(all(
        feature = "gcm-asm",
        target_arch = "x86_64",
        target_os = "linux",
        target_env = "gnu"
    )))]
    {
        (false, false)
    }
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<AesGcmContext>()?;
    m.add_function(wrap_pyfunction!(_aes_gcm_asm_status, m)?)?;
    m.add_function(wrap_pyfunction!(aes_gcm_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(aes_gcm_decrypt, m)?)?;
    Ok(())
}
