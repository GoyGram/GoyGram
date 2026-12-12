use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};
use pyo3::ToPyObject;

use crate::tl_schema::{flag_index, schema_arc, Schema, TlFieldDef};

fn read_array<const N: usize>(data: &[u8], position: &mut usize) -> Result<[u8; N], String> {
    let mut bytes = [0; N];
    bytes.copy_from_slice(read_bytes(data, position, N)?);
    Ok(bytes)
}

fn read_u32(data: &[u8], position: &mut usize) -> Result<u32, String> {
    Ok(u32::from_le_bytes(read_array(data, position)?))
}

fn read_i32(data: &[u8], position: &mut usize) -> Result<i32, String> {
    Ok(read_u32(data, position)? as i32)
}

fn read_i64(data: &[u8], position: &mut usize) -> Result<i64, String> {
    Ok(i64::from_le_bytes(read_array(data, position)?))
}

fn read_f64(data: &[u8], position: &mut usize) -> Result<f64, String> {
    Ok(f64::from_le_bytes(read_array(data, position)?))
}

fn read_bytes<'a>(data: &'a [u8], position: &mut usize, length: usize) -> Result<&'a [u8], String> {
    let end = position
        .checked_add(length)
        .filter(|end| *end <= data.len())
        .ok_or_else(|| "unexpected eof".to_string())?;
    let bytes = &data[*position..end];
    *position = end;
    Ok(bytes)
}

fn read_padded_tl_bytes<'a>(
    data: &'a [u8],
    position: &mut usize,
    invalid_length: &str,
) -> Result<&'a [u8], String> {
    let [marker] = read_array(data, position)?;
    let (header_length, payload_length) = match marker {
        0..=253 => (1, usize::from(marker)),
        254 => {
            let [low, middle, high] = read_array(data, position)?;
            (4, u32::from_le_bytes([low, middle, high, 0]) as usize)
        }
        255 => return Err(invalid_length.to_string()),
    };
    let payload = read_bytes(data, position, payload_length)?;
    let padding = (4 - ((header_length + payload_length) % 4)) % 4;
    if padding != 0 {
        read_bytes(data, position, padding)?;
    }
    Ok(payload)
}

fn read_tl_string<'a>(data: &'a [u8], position: &mut usize) -> Result<&'a str, String> {
    let payload = read_padded_tl_bytes(data, position, "bad string len")?;
    std::str::from_utf8(payload).map_err(|error| format!("utf8: {error}"))
}

fn read_tl_bytes_raw<'a>(data: &'a [u8], position: &mut usize) -> Result<&'a [u8], String> {
    read_padded_tl_bytes(data, position, "bad bytes len")
}

type FieldKey<'schema, 'py> = Option<(&'schema str, Bound<'py, PyString>)>;

struct FieldKeys<'schema, 'py> {
    entries: Option<Box<[FieldKey<'schema, 'py>; 64]>>,
}

impl<'schema, 'py> FieldKeys<'schema, 'py> {
    fn repeated_objects(&mut self, count: usize) {
        if count >= 8 && self.entries.is_none() {
            self.entries = Some(Box::new(std::array::from_fn(|_| None)));
        }
    }

    fn insert<V: IntoPyObject<'py>>(
        &mut self,
        obj: &Bound<'py, PyDict>,
        name: &'schema str,
        value: V,
    ) -> PyResult<()> {
        let Some(entries) = self.entries.as_mut() else {
            return obj.set_item(name, value);
        };
        let hash = name.as_ptr() as usize;
        let entry = &mut entries[((hash >> 4) ^ (hash >> 10)) & 63];
        if let Some((prior, key)) = entry {
            if *prior == name {
                return obj.set_item(&*key, value);
            }
        }
        let key = PyString::new(obj.py(), name);
        obj.set_item(&key, value)?;
        *entry = Some((name, key));
        Ok(())
    }
}

const MAX_TL_DECODE_DEPTH: u8 = 64;

#[cold]
fn tl_depth_error() -> PyErr {
    PyValueError::new_err("TL decode nesting limit exceeded")
}

#[inline]
fn tl_child_budget(remaining: u8) -> PyResult<u8> {
    remaining.checked_sub(1).ok_or_else(tl_depth_error)
}

fn read_field_value<'schema, 'py>(
    py: Python<'py>,
    schema: Option<&'schema Schema>,
    keys: &mut FieldKeys<'schema, 'py>,
    data: &[u8],
    pos: &mut usize,
    f: &TlFieldDef,
    remaining: u8,
) -> PyResult<PyObject> {
    match f.ftype.as_str() {
        "#" => Ok(read_u32(data, pos)
            .map_err(PyValueError::new_err)?
            .to_object(py)),
        "int" | "Int" => Ok(read_i32(data, pos)
            .map_err(PyValueError::new_err)?
            .to_object(py)),
        "long" | "Long" => Ok(read_i64(data, pos)
            .map_err(PyValueError::new_err)?
            .to_object(py)),
        "int128" => {
            let b = read_bytes(data, pos, 16).map_err(PyValueError::new_err)?;
            Ok(PyBytes::new_bound(py, b).to_object(py))
        }
        "int256" => {
            let b = read_bytes(data, pos, 32).map_err(PyValueError::new_err)?;
            Ok(PyBytes::new_bound(py, b).to_object(py))
        }
        "string" | "String" => {
            let s = read_tl_string(data, pos).map_err(PyValueError::new_err)?;
            Ok(s.to_object(py))
        }
        "bytes" | "Bytes" => {
            let b = read_tl_bytes_raw(data, pos).map_err(PyValueError::new_err)?;
            Ok(PyBytes::new_bound(py, b).to_object(py))
        }
        "double" | "Double" => Ok(read_f64(data, pos)
            .map_err(PyValueError::new_err)?
            .to_object(py)),
        "Bool" | "boolTrue" | "boolFalse" => {
            let cid = read_u32(data, pos).map_err(PyValueError::new_err)?;
            match cid {
                0x997275b5 => Ok(true.to_object(py)),
                0xbc799737 => Ok(false.to_object(py)),
                _ => Err(PyValueError::new_err("invalid Bool constructor")),
            }
        }
        "true" | "True" => Ok(true.to_object(py)),
        _ => {
            if f.is_vector {
                read_tl_vector(py, schema, keys, data, pos, f, remaining)
            } else if let Some(ctor) = schema.and_then(|s| s.ctors.get(&f.ftype)) {
                let next = tl_child_budget(remaining)?;
                Ok(deserialize_fields(
                    py,
                    schema,
                    keys,
                    data,
                    pos,
                    &ctor.fields,
                    ctor.has_flags,
                    &f.ftype,
                    next,
                )?
                .into_any()
                .unbind())
            } else {
                deserialize_tl(py, schema, keys, data, pos, remaining)
            }
        }
    }
}

fn read_tl_vector<'schema, 'py>(
    py: Python<'py>,
    schema: Option<&'schema Schema>,
    keys: &mut FieldKeys<'schema, 'py>,
    data: &[u8],
    pos: &mut usize,
    f: &TlFieldDef,
    remaining: u8,
) -> PyResult<PyObject> {
    let next = tl_child_budget(remaining)?;
    if !f.vector_bare {
        let vec_cid = read_u32(data, pos).map_err(PyValueError::new_err)?;
        if vec_cid != 0x1cb5c415 {
            return Err(PyValueError::new_err(format!(
                "not a vector: {:08x}",
                vec_cid
            )));
        }
    }
    let count = read_i32(data, pos).map_err(PyValueError::new_err)?;
    if count < 0 || count > 1_000_000 {
        return Err(PyValueError::new_err("invalid vector count"));
    }
    let count = count as usize;
    let inner_type = f.vector_inner.as_deref().unwrap_or("int");
    if !f.vector_inner_is_vector
        && !matches!(
            inner_type,
            "#" | "int"
                | "Int"
                | "long"
                | "Long"
                | "int128"
                | "int256"
                | "string"
                | "String"
                | "bytes"
                | "Bytes"
                | "double"
                | "Double"
                | "Bool"
                | "boolTrue"
                | "boolFalse"
                | "true"
                | "True"
        )
    {
        keys.repeated_objects(count);
    }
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
    let arr = PyList::empty_bound(py);
    for _ in 0..count {
        arr.append(read_field_value(
            py,
            schema,
            keys,
            data,
            pos,
            &inner_field,
            next,
        )?)?;
    }
    Ok(arr.into_any().unbind())
}

fn deserialize_fields<'schema, 'py>(
    py: Python<'py>,
    schema: Option<&'schema Schema>,
    keys: &mut FieldKeys<'schema, 'py>,
    data: &[u8],
    pos: &mut usize,
    fields: &'schema [TlFieldDef],
    has_flags: bool,
    name: &str,
    remaining: u8,
) -> PyResult<Bound<'py, PyDict>> {
    let obj = PyDict::new_bound(py);
    obj.set_item("_", name)?;
    let mut buckets = [0u32; 8];

    for f in fields {
        if f.ftype == "#" {
            let val = read_u32(data, pos).map_err(PyValueError::new_err)?;
            buckets[flag_index(&f.name)] = val;
            keys.insert(&obj, &f.name, val)?;
            continue;
        }

        if has_flags {
            if let Some(bit) = f.flag_bit {
                let group = f.flags_group.as_deref().unwrap_or("flags");
                let flags_val = buckets[flag_index(group)];
                if flags_val & (1 << bit) == 0 {
                    if f.is_bare {
                        keys.insert(&obj, &f.name, false)?;
                    }
                    continue;
                }
                if f.is_bare {
                    keys.insert(&obj, &f.name, true)?;
                    continue;
                }
            }
        }

        let val = read_field_value(py, schema, keys, data, pos, f, remaining)?;
        keys.insert(&obj, &f.name, val)?;
    }

    Ok(obj)
}

fn deserialize_tl<'schema, 'py>(
    py: Python<'py>,
    schema: Option<&'schema Schema>,
    keys: &mut FieldKeys<'schema, 'py>,
    data: &[u8],
    pos: &mut usize,
    remaining: u8,
) -> PyResult<PyObject> {
    let next = tl_child_budget(remaining)?;
    let cid = read_u32(data, pos).map_err(PyValueError::new_err)?;
    if cid == 0x1cb5c415 {
        let count = read_i32(data, pos).map_err(PyValueError::new_err)?;
        if count < 0 || count > 1_000_000 {
            return Err(PyValueError::new_err("invalid vector count"));
        }
        let count = count as usize;
        keys.repeated_objects(count);
        let arr = PyList::empty_bound(py);
        for _ in 0..count {
            arr.append(deserialize_tl(py, schema, keys, data, pos, next)?)?;
        }
        return Ok(arr.into_any().unbind());
    }
    if let Some((name, ctor)) = schema.and_then(|s| s.by_cid.get(&cid)) {
        let result = deserialize_fields(
            py,
            schema,
            keys,
            data,
            pos,
            &ctor.fields,
            ctor.has_flags,
            name.as_ref(),
            next,
        )?;
        Ok(result.into_any().unbind())
    } else {
        let start = *pos - 4;
        let remaining = &data[start..];
        *pos = data.len();
        let d = PyDict::new_bound(py);
        d.set_item("_", "unknownConstructor")?;
        d.set_item("cid", cid)?;
        d.set_item("raw", hex::encode(remaining))?;
        Ok(d.into_any().unbind())
    }
}

#[pyfunction]
pub(super) fn deserialize_constructor(py: Python<'_>, data: &[u8]) -> PyResult<PyObject> {
    let mut pos = 0;
    let schema = schema_arc();
    let mut keys = FieldKeys { entries: None };
    deserialize_tl(
        py,
        schema.as_deref(),
        &mut keys,
        data,
        &mut pos,
        MAX_TL_DECODE_DEPTH,
    )
}

#[pyfunction]
pub(super) fn loads(py: Python<'_>, data: &[u8]) -> PyResult<PyObject> {
    deserialize_constructor(py, data)
}
