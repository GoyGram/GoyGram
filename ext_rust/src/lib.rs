// CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyModule};
use std::cell::RefCell;
use std::mem::MaybeUninit;

mod aes_ige;
mod botjson;
mod html_entities;
mod html_lexer;
mod mtproto_packet;
mod schema_tl;
mod tl_decode;
mod tl_encode;
mod tl_schema;
mod utf16;
mod vault_gcm;
use aes_ige::{AesIge, Schedule};
use mtproto_packet::{mtproto_open, mtproto_open_frames, mtproto_seal, mtproto_seal_rpc};

#[pyfunction]
fn aes_ige_fast_path() -> bool {
    aes_ige::has_hardware_aes()
}

fn bulk_crypto<T: Send>(py: Python<'_>, len: usize, work: impl FnOnce() -> T + Send) -> T {
    if len >= 64 * 1024 {
        py.allow_threads(work)
    } else {
        work()
    }
}

fn allocate_ige_output(
    py: Python<'_>,
    data_len: usize,
    prefix: &[u8],
    write: impl FnOnce(&mut [MaybeUninit<u8>]),
) -> PyResult<Py<PyBytes>> {
    let length = data_len
        .checked_add(prefix.len())
        .and_then(|length| isize::try_from(length).ok())
        .ok_or_else(|| PyValueError::new_err("AES-IGE output is too large"))?;
    unsafe {
        let pointer = pyo3::ffi::PyBytes_FromStringAndSize(std::ptr::null(), length);
        let result =
            Bound::from_owned_ptr_or_err(py, pointer)?.downcast_into_unchecked::<PyBytes>();
        let buffer = pyo3::ffi::PyBytes_AsString(result.as_ptr()).cast::<MaybeUninit<u8>>();
        if !prefix.is_empty() {
            std::ptr::copy_nonoverlapping(prefix.as_ptr(), buffer.cast(), prefix.len());
        }
        write(std::slice::from_raw_parts_mut(
            buffer.add(prefix.len()),
            data_len,
        ));
        Ok(result.unbind())
    }
}

fn aes_ige_bytes(
    py: Python<'_>,
    data: &[u8],
    key: &[u8],
    iv: &[u8],
    direction: u8,
    prefix: &[u8],
) -> PyResult<Py<PyBytes>> {
    let cipher = AesIge::new(data, key, iv, direction).map_err(PyValueError::new_err)?;
    allocate_ige_output(py, data.len(), prefix, |out| {
        bulk_crypto(py, data.len(), || cipher.write(out));
    })
}

struct CachedIgeKey {
    key: Py<PyBytes>,
    schedule: Schedule,
}

thread_local! {
    static IGE_KEY: RefCell<Option<CachedIgeKey>> = const { RefCell::new(None) };
}

fn aes_ige_cached(
    py: Python<'_>,
    data: &[u8],
    key: &Bound<'_, PyBytes>,
    iv: &[u8],
    direction: u8,
) -> PyResult<Py<PyBytes>> {
    let cipher = AesIge::new(data, key.as_bytes(), iv, direction).map_err(PyValueError::new_err)?;
    if data.is_empty() {
        return allocate_ige_output(py, data.len(), &[], |out| cipher.write(out));
    }
    allocate_ige_output(py, data.len(), &[], |out| {
        let written = IGE_KEY
            .try_with(|cache| {
                let Ok(mut cache) = cache.try_borrow_mut() else {
                    return false;
                };
                if let Some(entry) = cache
                    .as_ref()
                    .filter(|entry| entry.key.as_ptr() == key.as_ptr())
                {
                    bulk_crypto(py, data.len(), || {
                        cipher.write_prepared(&entry.schedule, out)
                    });
                    return true;
                }
                if unsafe { pyo3::ffi::PyBytes_CheckExact(key.as_ptr()) } == 0 {
                    return false;
                }
                let schedule = cipher.prepare();
                bulk_crypto(py, data.len(), || cipher.write_prepared(&schedule, out));
                *cache = Some(CachedIgeKey {
                    key: key.clone().unbind(),
                    schedule,
                });
                true
            })
            .unwrap_or(false);
        if !written {
            bulk_crypto(py, data.len(), || cipher.write(out));
        }
    })
}

#[pyfunction]
fn aes_ige_enc(
    py: Python<'_>,
    data: &[u8],
    key: &Bound<'_, PyBytes>,
    iv: &[u8],
) -> PyResult<Py<PyBytes>> {
    aes_ige_cached(py, data, key, iv, 1)
}

#[pyfunction]
fn aes_ige_dec(
    py: Python<'_>,
    data: &[u8],
    key: &Bound<'_, PyBytes>,
    iv: &[u8],
) -> PyResult<Py<PyBytes>> {
    aes_ige_cached(py, data, key, iv, 0)
}

#[pyfunction]
fn aes_ige_enc_prefixed(
    py: Python<'_>,
    data: &[u8],
    key: &[u8],
    iv: &[u8],
    prefix: &[u8],
) -> PyResult<Py<PyBytes>> {
    aes_ige_bytes(py, data, key, iv, 1, prefix)
}

#[pyfunction]
fn aes_ige_dec_from(
    py: Python<'_>,
    data: &[u8],
    key: &[u8],
    iv: &[u8],
    offset: usize,
) -> PyResult<Py<PyBytes>> {
    let data = data
        .get(offset..)
        .ok_or_else(|| PyValueError::new_err("AES-IGE offset is out of range"))?;
    aes_ige_bytes(py, data, key, iv, 0, &[])
}

#[pyfunction]
fn aes_ige_enc_raw(
    py: Python<'_>,
    data: &[u8],
    key: &Bound<'_, PyBytes>,
    iv: &[u8],
) -> PyResult<Py<PyBytes>> {
    aes_ige_cached(py, data, key, iv, 1)
}

#[pyfunction]
fn aes_ige_dec_raw(
    py: Python<'_>,
    data: &[u8],
    key: &Bound<'_, PyBytes>,
    iv: &[u8],
) -> PyResult<Py<PyBytes>> {
    aes_ige_cached(py, data, key, iv, 0)
}

#[pyfunction]
fn cut(py: Python<'_>, data: &[u8], offset: usize, length: usize) -> PyResult<Py<PyBytes>> {
    if offset > data.len() {
        return Err(PyValueError::new_err("offset out of range"));
    }
    let end = offset + length.min(data.len() - offset);
    Ok(PyBytes::new_bound(py, &data[offset..end]).unbind())
}

#[pyfunction]
fn pack(py: Python<'_>, parts: Vec<Vec<u8>>) -> PyResult<Py<PyBytes>> {
    let mut out = Vec::new();
    for p in parts {
        out.extend_from_slice(&p);
    }
    Ok(PyBytes::new_bound(py, &out).unbind())
}

mod handshake;
#[cfg(all(
    feature = "gcm-asm",
    target_arch = "x86_64",
    target_os = "linux",
    target_env = "gnu"
))]
mod handshake_asm;

#[pymodule]
fn ext(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(tl_schema::load_schema, m)?)?;
    m.add_function(wrap_pyfunction!(tl_schema::load_schema_tl, m)?)?;
    m.add_function(wrap_pyfunction!(botjson::_botapi_decode_json, m)?)?;
    m.add_function(wrap_pyfunction!(handshake::mtproto_factor_pq, m)?)?;
    m.add_function(wrap_pyfunction!(handshake::mtproto_dh_exchange, m)?)?;
    m.add_function(wrap_pyfunction!(tl_schema::schema_info, m)?)?;
    m.add_function(wrap_pyfunction!(tl_encode::serialize_method, m)?)?;
    m.add_function(wrap_pyfunction!(tl_encode::serialize_constructor, m)?)?;
    m.add_function(wrap_pyfunction!(tl_decode::deserialize_constructor, m)?)?;
    m.add_function(wrap_pyfunction!(tl_encode::dumps, m)?)?;
    m.add_function(wrap_pyfunction!(tl_decode::loads, m)?)?;
    m.add_function(wrap_pyfunction!(aes_ige_enc, m)?)?;
    m.add_function(wrap_pyfunction!(mtproto_seal, m)?)?;
    m.add_function(wrap_pyfunction!(mtproto_seal_rpc, m)?)?;
    m.add_function(wrap_pyfunction!(mtproto_open, m)?)?;
    m.add_function(wrap_pyfunction!(mtproto_open_frames, m)?)?;
    m.add_function(wrap_pyfunction!(aes_ige_fast_path, m)?)?;
    m.add_function(wrap_pyfunction!(aes_ige_dec, m)?)?;
    m.add_function(wrap_pyfunction!(aes_ige_enc_prefixed, m)?)?;
    m.add_function(wrap_pyfunction!(aes_ige_dec_from, m)?)?;
    m.add_function(wrap_pyfunction!(aes_ige_enc_raw, m)?)?;
    m.add_function(wrap_pyfunction!(aes_ige_dec_raw, m)?)?;
    vault_gcm::register(m)?;
    m.add_function(wrap_pyfunction!(html_lexer::html_lex, m)?)?;
    m.add_function(wrap_pyfunction!(html_entities::html_parse_entities, m)?)?;
    m.add_function(wrap_pyfunction!(utf16::utf16_fix_entities, m)?)?;
    m.add_function(wrap_pyfunction!(cut, m)?)?;
    m.add_function(wrap_pyfunction!(pack, m)?)?;
    Ok(())
}
