use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyList};

use crate::tl_schema::{flag_index, schema_arc, TlFieldDef};

fn as_dict<'py>(_py: Python<'py>, args: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyDict>> {
    if let Ok(d) = args.downcast::<PyDict>() {
        return Ok(d.clone());
    }
    Err(PyValueError::new_err("TL args must be a dict"))
}

fn flag_set(val: Option<&Bound<'_, PyAny>>, is_bare: bool) -> bool {
    let Some(v) = val else { return false };
    if v.is_none() {
        return false;
    }
    if is_bare {
        return v.extract::<bool>().ok() == Some(true);
    }
    true
}

fn py_i64(val: &Bound<'_, PyAny>) -> Result<i64, String> {
    if let Ok(n) = val.extract::<i64>() {
        return Ok(n);
    }
    if let Ok(n) = val.extract::<u64>() {
        return Ok(n as i64);
    }
    Err("int expected".to_string())
}

fn py_raw_bytes(val: &Bound<'_, PyAny>) -> Result<Vec<u8>, String> {
    if let Ok(b) = val.downcast::<PyBytes>() {
        return Ok(b.as_bytes().to_vec());
    }
    if let Ok(s) = val.extract::<String>() {
        if s.is_empty() {
            return Ok(vec![]);
        }
        if s.len() % 2 == 0 && s.bytes().all(|c| c.is_ascii_hexdigit()) {
            if let Ok(b) = hex::decode(&s) {
                return Ok(b);
            }
        }
        return Ok(s.into_bytes());
    }
    if let Ok(l) = val.downcast::<PyList>() {
        let mut b = Vec::with_capacity(l.len());
        for item in l.iter() {
            b.push(u8::try_from(py_i64(&item)?).map_err(|_| "byte out of range".to_string())?);
        }
        return Ok(b);
    }
    Err("bytes expected".to_string())
}

const MAX_TL_ENCODE_DEPTH: u8 = 64;

#[inline]
fn encode_child_budget(remaining: u8) -> Result<u8, String> {
    remaining
        .checked_sub(1)
        .ok_or_else(|| "TL encode nesting limit exceeded".to_string())
}

fn serialize_named(name: &str, args: &Bound<'_, PyDict>, remaining: u8) -> Result<Vec<u8>, String> {
    let schema = schema_arc().ok_or_else(|| "schema not loaded".to_string())?;
    if let Some(tl) = schema.ctors.get(name) {
        return serialize_tl_py(name, args, tl.cid, &tl.fields, tl.has_flags, remaining)
            .map_err(|e| e.to_string());
    }
    if let Some(tl) = schema.methods.get(name) {
        return serialize_tl_py(name, args, tl.cid, &tl.fields, tl.has_flags, remaining)
            .map_err(|e| e.to_string());
    }
    Err(format!("unknown constructor {}", name))
}

fn serialize_tl_py(
    name: &str,
    args: &Bound<'_, PyDict>,
    cid: u32,
    fields: &[TlFieldDef],
    has_flags: bool,
    remaining: u8,
) -> PyResult<Vec<u8>> {
    let mut buf: Vec<u8> = Vec::new();
    buf.extend_from_slice(&cid.to_le_bytes());
    if has_flags {
        let mut buckets = [0u32; 8];
        for f in fields {
            if let Some(bit) = f.flag_bit {
                let val = args.get_item(&f.name).ok().flatten();
                if flag_set(val.as_ref(), f.is_bare) {
                    let group = f.flags_group.as_deref().unwrap_or("flags");
                    buckets[flag_index(group)] |= 1 << bit;
                }
            }
        }
        for f in fields {
            if f.ftype == "#" {
                let fv = buckets[flag_index(&f.name)];
                buf.extend_from_slice(&fv.to_le_bytes());
                continue;
            }
            if let Some(bit) = f.flag_bit {
                let group = f.flags_group.as_deref().unwrap_or("flags");
                if buckets[flag_index(group)] & (1 << bit) == 0 || f.is_bare {
                    continue;
                }
                let v = args
                    .get_item(&f.name)
                    .ok()
                    .flatten()
                    .filter(|v| !v.is_none())
                    .ok_or_else(|| {
                        PyValueError::new_err(format!(
                            "{}: missing field {} for {}.{}",
                            name, f.name, group, bit
                        ))
                    })?;
                let fb = encode_field_py(f, &v, remaining)
                    .map_err(|e| PyValueError::new_err(format!("{}:{}: {}", name, f.name, e)))?;
                buf.extend_from_slice(&fb);
            } else {
                let v = args.get_item(&f.name).ok().flatten().ok_or_else(|| {
                    PyValueError::new_err(format!("{}: missing required field {}", name, f.name))
                })?;
                let fb = encode_field_py(f, &v, remaining)
                    .map_err(|e| PyValueError::new_err(format!("{}:{}: {}", name, f.name, e)))?;
                buf.extend_from_slice(&fb);
            }
        }
    } else {
        for f in fields {
            let v = args.get_item(&f.name).ok().flatten().ok_or_else(|| {
                PyValueError::new_err(format!("{}: missing required field {}", name, f.name))
            })?;
            let fb = encode_field_py(f, &v, remaining)
                .map_err(|e| PyValueError::new_err(format!("{}:{}: {}", name, f.name, e)))?;
            buf.extend_from_slice(&fb);
        }
    }
    Ok(buf)
}

fn encode_field_py(
    f: &TlFieldDef,
    val: &Bound<'_, PyAny>,
    remaining: u8,
) -> Result<Vec<u8>, String> {
    match f.ftype.as_str() {
        "#" | "int" | "Int" => {
            let n = py_i64(val)? as i32;
            Ok(n.to_le_bytes().to_vec())
        }
        "long" | "Long" => {
            if val.downcast::<PyInt>().is_ok() {
                return Ok(py_i64(val)?.to_le_bytes().to_vec());
            }
            if val.downcast::<PyBytes>().is_ok()
                || (val
                    .extract::<String>()
                    .map(|s| s.len() == 16 && s.bytes().all(|c| c.is_ascii_hexdigit()))
                    .unwrap_or(false))
            {
                let b = py_raw_bytes(val)?;
                if b.len() == 8 {
                    return Ok(b);
                }
            }
            let n = py_i64(val)?;
            Ok(n.to_le_bytes().to_vec())
        }
        "int128" => {
            let b = py_raw_bytes(val)?;
            if b.len() == 16 {
                return Ok(b);
            }
            Err("int128 must be 16 bytes".to_string())
        }
        "int256" => {
            let b = py_raw_bytes(val)?;
            if b.len() == 32 {
                return Ok(b);
            }
            Err(format!("int256 must be 32 bytes"))
        }
        "string" | "String" => {
            if let Ok(s) = val.extract::<String>() {
                encode_tl_string(&s)
            } else if let Ok(b) = val.downcast::<PyBytes>() {
                encode_tl_bytes(b.as_bytes())
            } else {
                Err("string expected".to_string())
            }
        }
        "bytes" | "Bytes" => encode_tl_bytes(&py_raw_bytes(val)?),
        "double" | "Double" => {
            let n = val
                .extract::<f64>()
                .map_err(|_| "double expected".to_string())?;
            Ok(n.to_le_bytes().to_vec())
        }
        "Bool" | "boolTrue" | "boolFalse" => {
            let b = val
                .extract::<bool>()
                .map_err(|_| "bool expected".to_string())?;
            if b {
                Ok(0x997275b5u32.to_le_bytes().to_vec())
            } else {
                Ok(0xbc799737u32.to_le_bytes().to_vec())
            }
        }
        "true" | "True" => Ok(vec![]),
        _ => {
            if f.is_vector {
                encode_tl_vector_py(f, val, encode_child_budget(remaining)?)
            } else if let Some(ctor) = schema_arc().and_then(|s| s.ctors.get(&f.ftype).cloned()) {
                let args = val
                    .downcast::<PyDict>()
                    .map_err(|_| "bare constructor expected dict".to_string())?;
                let encoded = serialize_tl_py(
                    &f.ftype,
                    args,
                    ctor.cid,
                    &ctor.fields,
                    ctor.has_flags,
                    encode_child_budget(remaining)?,
                )
                .map_err(|e| e.to_string())?;
                Ok(encoded[4..].to_vec())
            } else {
                encode_nested(val, remaining)
            }
        }
    }
}

fn encode_nested(val: &Bound<'_, PyAny>, remaining: u8) -> Result<Vec<u8>, String> {
    if let Ok(d) = val.downcast::<PyDict>() {
        let ctor = d
            .get_item("_")
            .ok()
            .flatten()
            .and_then(|x| x.extract::<String>().ok())
            .ok_or_else(|| "nested object missing _".to_string())?;
        return serialize_named(&ctor, d, encode_child_budget(remaining)?);
    }
    if let Ok(b) = val.downcast::<PyBytes>() {
        return Ok(b.as_bytes().to_vec());
    }
    if let Ok(s) = val.extract::<String>() {
        if s.is_empty() {
            return Ok(vec![]);
        }
        if s.len() % 2 == 0 && s.bytes().all(|c| c.is_ascii_hexdigit()) {
            if let Ok(b) = hex::decode(&s) {
                return Ok(b);
            }
        }
        return Err("nested field expected dict or bytes, got string".to_string());
    }
    Err("nested field expected dict or bytes".to_string())
}

fn encode_tl_string(s: &str) -> Result<Vec<u8>, String> {
    encode_tl_bytes(s.as_bytes())
}

fn encode_tl_bytes(b: &[u8]) -> Result<Vec<u8>, String> {
    if b.len() > 0x00ff_ffff {
        return Err("TL bytes length exceeds 24 bits".to_string());
    }
    let mut buf = Vec::new();
    if b.len() <= 253 {
        buf.push(b.len() as u8);
    } else {
        buf.push(254);
        buf.extend_from_slice(&(b.len() as u32).to_le_bytes()[..3]);
    }
    buf.extend_from_slice(b);
    while buf.len() % 4 != 0 {
        buf.push(0);
    }
    Ok(buf)
}

fn encode_tl_vector_py(
    f: &TlFieldDef,
    val: &Bound<'_, PyAny>,
    remaining: u8,
) -> Result<Vec<u8>, String> {
    let iter: Vec<Bound<'_, PyAny>> = if let Ok(l) = val.downcast::<PyList>() {
        l.iter().collect()
    } else if let Ok(t) = val.downcast::<pyo3::types::PyTuple>() {
        t.iter().collect()
    } else {
        return Err("vector expected array".to_string());
    };
    let inner_type = f.vector_inner.as_deref().unwrap_or("int");
    let mut buf: Vec<u8> = Vec::new();
    if !f.vector_bare {
        buf.extend_from_slice(&0x1cb5c415u32.to_le_bytes());
    }
    buf.extend_from_slice(&(iter.len() as u32).to_le_bytes());
    for item in iter {
        let inner_field = TlFieldDef {
            name: "item".to_string(),
            ftype: inner_type.to_string(),
            flag_bit: None,
            flags_group: None,
            is_bare: false,
            is_vector: f.vector_inner_is_vector,
            vector_bare: false,
            vector_inner: if f.vector_inner_is_vector {
                Some("int".to_string())
            } else {
                None
            },
            vector_inner_is_vector: false,
        };
        let eb = encode_field_py(&inner_field, &item, remaining)?;
        buf.extend_from_slice(&eb);
    }
    Ok(buf)
}

pub(super) fn encode_rpc_method(method: &str, args: &Bound<'_, PyDict>) -> PyResult<Vec<u8>> {
    let schema = schema_arc().ok_or_else(|| PyRuntimeError::new_err("schema not loaded"))?;
    let tl = schema
        .methods
        .get(method)
        .ok_or_else(|| PyValueError::new_err(format!("unknown method: {}", method)))?;
    serialize_tl_py(
        method,
        args,
        tl.cid,
        &tl.fields,
        tl.has_flags,
        MAX_TL_ENCODE_DEPTH - 1,
    )
}

#[pyfunction]
pub(super) fn serialize_method(
    py: Python<'_>,
    method: &str,
    args: Bound<'_, PyAny>,
) -> PyResult<Py<PyBytes>> {
    let data = encode_rpc_method(method, &as_dict(py, &args)?)?;
    Ok(PyBytes::new_bound(py, &data).unbind())
}

#[pyfunction]
pub(super) fn serialize_constructor(
    py: Python<'_>,
    name: &str,
    args: Bound<'_, PyAny>,
) -> PyResult<Py<PyBytes>> {
    let schema = schema_arc().ok_or_else(|| PyRuntimeError::new_err("schema not loaded"))?;
    let tl = schema
        .ctors
        .get(name)
        .ok_or_else(|| PyValueError::new_err(format!("unknown constructor: {}", name)))?;
    let dict = as_dict(py, &args)?;
    let data = serialize_tl_py(
        name,
        &dict,
        tl.cid,
        &tl.fields,
        tl.has_flags,
        MAX_TL_ENCODE_DEPTH - 1,
    )?;
    Ok(PyBytes::new_bound(py, &data).unbind())
}

#[pyfunction]
pub(super) fn dumps(py: Python<'_>, obj: Bound<'_, PyAny>) -> PyResult<Py<PyBytes>> {
    if let Ok(b) = obj.downcast::<PyBytes>() {
        return Ok(PyBytes::new_bound(py, b.as_bytes()).unbind());
    }
    let dict = as_dict(py, &obj)?;
    let name = dict
        .get_item("_")?
        .and_then(|x| x.extract::<String>().ok())
        .ok_or_else(|| PyValueError::new_err("dumps requires _ constructor name"))?;
    let data =
        serialize_named(&name, &dict, MAX_TL_ENCODE_DEPTH - 1).map_err(PyValueError::new_err)?;
    Ok(PyBytes::new_bound(py, &data).unbind())
}
