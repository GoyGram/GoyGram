use crate::aes_ige::{aes_ige_in_place_prepared, prepare_schedule, Schedule};
use crate::secret::crypto::file_key_fingerprint;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::path::PathBuf;
use zeroize::Zeroizing;

#[pyclass(module = "goygram.ext")]
pub(crate) struct _SecretDiskFile {
    file: Option<File>,
    schedule: Schedule,
    key: Zeroizing<[u8; 32]>,
    initial_iv: Zeroizing<[u8; 32]>,
    iv: Zeroizing<[u8; 32]>,
    fingerprint: i32,
    encrypt: bool,
    remaining_plain: u64,
    buf: Vec<u8>,
}

#[pymethods]
impl _SecretDiskFile {
    #[staticmethod]
    fn open_upload(py: Python<'_>, path: PathBuf) -> PyResult<Self> {
        let (file, size) = py.allow_threads(move || {
            let f = File::open(path)?;
            let sz = f.metadata()?.len();
            Ok::<_, std::io::Error>((f, sz))
        })?;
        let mut key = Zeroizing::new([0u8; 32]);
        let mut iv = Zeroizing::new([0u8; 32]);
        getrandom::fill(&mut *key).map_err(|_| PyValueError::new_err("random generator failed"))?;
        getrandom::fill(&mut *iv).map_err(|_| PyValueError::new_err("random generator failed"))?;
        let fingerprint = file_key_fingerprint(&key, &iv);
        let schedule = prepare_schedule(&key);
        Ok(Self {
            file: Some(file),
            schedule,
            key,
            initial_iv: iv.clone(),
            iv,
            fingerprint,
            encrypt: true,
            remaining_plain: size,
            buf: Vec::new(),
        })
    }

    #[staticmethod]
    fn open_download(
        py: Python<'_>,
        path: PathBuf,
        key: &[u8],
        iv: &[u8],
        expected_size: u64,
    ) -> PyResult<Self> {
        let key_arr: [u8; 32] = key
            .try_into()
            .map_err(|_| PyValueError::new_err("secret file key must be 32 bytes"))?;
        let iv_arr: [u8; 32] = iv
            .try_into()
            .map_err(|_| PyValueError::new_err("secret file iv must be 32 bytes"))?;
        let file = py.allow_threads(move || {
            let mut opts = OpenOptions::new();
            opts.create(true).write(true).truncate(true);
            #[cfg(unix)]
            {
                use std::os::unix::fs::OpenOptionsExt;
                opts.mode(0o600);
            }
            opts.open(path)
        })?;
        let key_z = Zeroizing::new(key_arr);
        let iv_z = Zeroizing::new(iv_arr);
        let fingerprint = file_key_fingerprint(&key_z, &iv_z);
        let schedule = prepare_schedule(&key_z);
        Ok(Self {
            file: Some(file),
            schedule,
            key: key_z,
            initial_iv: iv_z.clone(),
            iv: iv_z,
            fingerprint,
            encrypt: false,
            remaining_plain: expected_size,
            buf: Vec::new(),
        })
    }

    fn size(&self) -> u64 {
        self.remaining_plain
    }

    fn key(&self, py: Python<'_>) -> Py<PyBytes> {
        PyBytes::new(py, &*self.key).unbind()
    }

    fn iv(&self, py: Python<'_>) -> Py<PyBytes> {
        PyBytes::new(py, &*self.initial_iv).unbind()
    }

    fn fingerprint(&self) -> i32 {
        self.fingerprint
    }

    fn read_encrypted_chunk(&mut self, py: Python<'_>, part_size: usize) -> PyResult<Py<PyBytes>> {
        if !self.encrypt {
            return Err(PyValueError::new_err("file opened for download"));
        }
        if !(16..=524288).contains(&part_size) || !part_size.is_multiple_of(16) {
            return Err(PyValueError::new_err("part_size must be a 16-byte multiple up to 524288"));
        }
        let file = self
            .file
            .as_mut()
            .ok_or_else(|| PyValueError::new_err("closed file"))?;
        self.buf.resize(part_size, 0);
        let mut total = 0usize;
        py.allow_threads(|| -> std::io::Result<()> {
            while total < part_size {
                let n = file.read(&mut self.buf[total..part_size])?;
                if n == 0 {
                    break;
                }
                total += n;
            }
            Ok(())
        })?;
        if total == 0 {
            return Ok(PyBytes::new(py, &[]).unbind());
        }
        let padded = (total + 15) & !15;
        if padded > total {
            self.buf[total..padded].fill(0);
        }
        let slice = &mut self.buf[..padded];
        let schedule = &self.schedule;
        let iv = &mut *self.iv;
        py.allow_threads(|| aes_ige_in_place_prepared(slice, schedule, iv, true))
            .map_err(PyValueError::new_err)?;
        Ok(PyBytes::new(py, &self.buf[..padded]).unbind())
    }

    fn write_encrypted_chunk(&mut self, py: Python<'_>, data: &[u8]) -> PyResult<usize> {
        if self.encrypt {
            return Err(PyValueError::new_err("file opened for upload"));
        }
        if data.is_empty() {
            return Ok(0);
        }
        if !data.len().is_multiple_of(16) {
            return Err(PyValueError::new_err("encrypted chunk must be a 16-byte multiple"));
        }
        let file = self
            .file
            .as_mut()
            .ok_or_else(|| PyValueError::new_err("closed file"))?;
        self.buf.clear();
        self.buf.extend_from_slice(data);
        let schedule = &self.schedule;
        let iv = &mut *self.iv;
        let write_len = (self.buf.len() as u64).min(self.remaining_plain) as usize;
        let slice = &mut self.buf[..];
        py.allow_threads(|| -> Result<(), String> {
            aes_ige_in_place_prepared(slice, schedule, iv, false).map_err(|e| e.to_owned())?;
            if write_len > 0 {
                file.write_all(&slice[..write_len]).map_err(|e| e.to_string())?;
            }
            Ok(())
        })
        .map_err(PyValueError::new_err)?;
        self.remaining_plain -= write_len as u64;
        Ok(write_len)
    }

    fn close(&mut self, py: Python<'_>) {
        let file = self.file.take();
        self.buf.clear();
        py.allow_threads(move || drop(file));
    }
}

#[pyfunction]
pub(crate) fn secret_file_encrypt_bytes(
    py: Python<'_>,
    data: &[u8],
) -> PyResult<(Py<PyBytes>, Py<PyBytes>, Py<PyBytes>, i32)> {
    let mut key = Zeroizing::new([0u8; 32]);
    let mut iv = Zeroizing::new([0u8; 32]);
    getrandom::fill(&mut *key).map_err(|_| PyValueError::new_err("random generator failed"))?;
    getrandom::fill(&mut *iv).map_err(|_| PyValueError::new_err("random generator failed"))?;
    let fp = file_key_fingerprint(&key, &iv);
    let padded = (data.len() + 15) & !15;
    let mut out = vec![0u8; padded];
    out[..data.len()].copy_from_slice(data);
    let mut cur_iv = iv.clone();
    py.allow_threads(|| {
        let sched = prepare_schedule(&key);
        aes_ige_in_place_prepared(&mut out, &sched, &mut cur_iv, true)
    })
    .map_err(PyValueError::new_err)?;
    Ok((
        PyBytes::new(py, &out).unbind(),
        PyBytes::new(py, &*key).unbind(),
        PyBytes::new(py, &*iv).unbind(),
        fp,
    ))
}

#[pyfunction]
pub(crate) fn secret_file_decrypt_bytes(
    py: Python<'_>,
    data: &[u8],
    key: &[u8],
    iv: &[u8],
    expected_size: usize,
) -> PyResult<Py<PyBytes>> {
    let key_arr: [u8; 32] = key
        .try_into()
        .map_err(|_| PyValueError::new_err("secret file key must be 32 bytes"))?;
    let iv_arr: [u8; 32] = iv
        .try_into()
        .map_err(|_| PyValueError::new_err("secret file iv must be 32 bytes"))?;
    if !data.len().is_multiple_of(16) || expected_size > data.len() {
        return Err(PyValueError::new_err("invalid encrypted file bytes"));
    }
    let mut out = data.to_vec();
    let key_z = Zeroizing::new(key_arr);
    let mut iv_z = Zeroizing::new(iv_arr);
    py.allow_threads(|| {
        let sched = prepare_schedule(&key_z);
        aes_ige_in_place_prepared(&mut out, &sched, &mut iv_z, false)
    })
    .map_err(PyValueError::new_err)?;
    Ok(PyBytes::new(py, &out[..expected_size]).unbind())
}
