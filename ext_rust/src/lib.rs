// CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyList, PyModule, PyString};
use pyo3::exceptions::PyRuntimeError;
use pyo3::exceptions::PyValueError;
use pyo3::ToPyObject;
use serde::{Deserialize, Serialize};
use serde_json;
use std::cell::RefCell;
use std::collections::HashMap;
use std::mem::MaybeUninit;
use std::sync::{Arc, RwLock};

mod aes_ige;
mod schema_tl;
mod botjson;
mod utf16;
mod html_lexer;
mod html_entities;
mod vault_gcm;
mod mtproto_packet;
use mtproto_packet::{mtproto_open, mtproto_open_frames, mtproto_seal, mtproto_seal_rpc};
use aes_ige::{AesIge, Schedule};

struct Schema {
    methods: HashMap<String, Arc<TlMethod>>,
    ctors: HashMap<String, Arc<TlConstructor>>,
    by_cid: HashMap<u32, (Arc<str>, Arc<TlConstructor>)>,
    layer: u32,
}

static SCHEMA: RwLock<Option<Arc<Schema>>> = RwLock::new(None);

fn read_guard<T>(lock: &RwLock<T>) -> std::sync::RwLockReadGuard<'_, T> {
    lock.read().unwrap_or_else(|e| e.into_inner())
}

fn write_guard<T>(lock: &RwLock<T>) -> std::sync::RwLockWriteGuard<'_, T> {
    lock.write().unwrap_or_else(|e| e.into_inner())
}

fn schema_arc() -> Option<Arc<Schema>> {
    if let Some(schema) = read_guard(&SCHEMA).clone() {
        return Some(schema);
    }
    let mut schema = write_guard(&SCHEMA);
    if schema.is_none() {
        if let Ok(raw) = serde_json::from_str::<SchemaInput>(BOOTSTRAP_SCHEMA_JSON) {
            *schema = Some(build_schema(raw.layer, raw.methods, raw.constructors));
        }
    }
    schema.clone()
}

fn build_schema(layer: u32, methods: HashMap<String, TlMethod>, ctors: HashMap<String, TlConstructor>) -> Arc<Schema> {
    let methods: HashMap<String, Arc<TlMethod>> = methods.into_iter().map(|(k, v)| (k, Arc::new(v))).collect();
    let mut by_cid = HashMap::with_capacity(ctors.len());
    let ctors: HashMap<String, Arc<TlConstructor>> = ctors.into_iter().map(|(k, v)| {
        let a = Arc::new(v);
        by_cid.insert(a.cid, (Arc::<str>::from(k.as_str()), a.clone()));
        (k, a)
    }).collect();
    Arc::new(Schema { methods, ctors, by_cid, layer })
}

fn install_schema(layer: u32, methods: HashMap<String, TlMethod>, ctors: HashMap<String, TlConstructor>) {
    let schema = build_schema(layer, methods, ctors);
    *write_guard(&SCHEMA) = Some(schema);
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct TlFieldDef {
    name: String,
    #[serde(rename = "type")]
    ftype: String,
    #[serde(default)]
    flag_bit: Option<u32>,
    #[serde(default)]
    flags_group: Option<String>,
    #[serde(default)]
    is_bare: bool,
    #[serde(default)]
    is_vector: bool,
    #[serde(default)]
    vector_bare: bool,
    #[serde(default)]
    vector_inner: Option<String>,
    #[serde(default)]
    vector_inner_is_vector: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct TlMethod {
    cid: u32,
    fields: Vec<TlFieldDef>,
    #[serde(default)]
    has_flags: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct TlConstructor {
    cid: u32,
    fields: Vec<TlFieldDef>,
    #[serde(default)]
    has_flags: bool,
}

#[derive(Debug, Deserialize)]
struct SchemaInput {
    #[serde(default)]
    layer: u32,
    methods: HashMap<String, TlMethod>,
    #[serde(default)]
    constructors: HashMap<String, TlConstructor>,
}

static BOOTSTRAP_SCHEMA_JSON: &str = include_str!("bootstrap.json");

fn info_dict(py: Python<'_>, layer: u32, methods: usize, constructors: usize) -> PyResult<PyObject> {
    let d = PyDict::new_bound(py);
    d.set_item("layer", layer)?;
    d.set_item("methods", methods as u32)?;
    d.set_item("constructors", constructors as u32)?;
    Ok(d.into_any().unbind())
}

#[pyfunction]
fn load_schema(py: Python<'_>, schema_json: &str) -> PyResult<PyObject> {
    let raw: SchemaInput = match serde_json::from_str::<SchemaInput>(schema_json) {
        Ok(s) => s,
        Err(_) => {
            let methods_map: HashMap<String, TlMethod> = serde_json::from_str(schema_json)
                .map_err(|e| PyValueError::new_err(format!("schema parsing failed: {}", e)))?;
            SchemaInput {
                layer: 0,
                methods: methods_map,
                constructors: HashMap::new(),
            }
        }
    };
    let methods_n = raw.methods.len();
    let ctors_n = raw.constructors.len();
    let layer = raw.layer;
    install_schema(layer, raw.methods, raw.constructors);
    info_dict(py, layer, methods_n, ctors_n)
}

#[pyfunction]
#[pyo3(signature = (api_text, layer, mtproto_text=None))]
fn load_schema_tl(py: Python<'_>, api_text: &str, layer: u32, mtproto_text: Option<&str>) -> PyResult<PyObject> {
    let raw = schema_tl::parse(api_text, layer, mtproto_text).map_err(PyValueError::new_err)?;
    let methods = raw.methods.len();
    let constructors = raw.constructors.len();
    install_schema(layer, raw.methods, raw.constructors);
    info_dict(py, layer, methods, constructors)
}

#[pyfunction]
fn schema_info(py: Python<'_>) -> PyResult<PyObject> {
    match schema_arc() {
        Some(s) => info_dict(py, s.layer, s.methods.len(), s.ctors.len()),
        None => info_dict(py, 0, 0, 0),
    }
}

fn read_u32(data: &[u8], pos: &mut usize) -> Result<u32, String> {
    let end = match pos.checked_add(4) {
        Some(e) => e,
        None => return Err("unexpected eof".to_string()),
    };
    if end > data.len() {
        return Err("unexpected eof".to_string());
    }
    let mut buf = [0u8; 4];
    buf.copy_from_slice(&data[*pos..end]);
    *pos = end;
    Ok(u32::from_le_bytes(buf))
}

fn read_i32(data: &[u8], pos: &mut usize) -> Result<i32, String> {
    Ok(read_u32(data, pos)? as i32)
}

fn read_i64(data: &[u8], pos: &mut usize) -> Result<i64, String> {
    let end = match pos.checked_add(8) {
        Some(e) => e,
        None => return Err("unexpected eof".to_string()),
    };
    if end > data.len() {
        return Err("unexpected eof".to_string());
    }
    let mut buf = [0u8; 8];
    buf.copy_from_slice(&data[*pos..end]);
    *pos = end;
    Ok(i64::from_le_bytes(buf))
}

fn read_f64(data: &[u8], pos: &mut usize) -> Result<f64, String> {
    let end = match pos.checked_add(8) {
        Some(e) => e,
        None => return Err("unexpected eof".to_string()),
    };
    if end > data.len() {
        return Err("unexpected eof".to_string());
    }
    let mut buf = [0u8; 8];
    buf.copy_from_slice(&data[*pos..end]);
    *pos = end;
    Ok(f64::from_le_bytes(buf))
}

fn read_bytes<'a>(data: &'a [u8], pos: &mut usize, len: usize) -> Result<&'a [u8], String> {
    let end = match pos.checked_add(len) {
        Some(e) => e,
        None => return Err("unexpected eof".to_string()),
    };
    if end > data.len() {
        return Err("unexpected eof".to_string());
    }
    let v = &data[*pos..end];
    *pos = end;
    Ok(v)
}

fn skip_padding(data: &[u8], pos: &mut usize, padding: usize) -> Result<(), String> {
    if padding == 0 {
        return Ok(());
    }
    let end = match pos.checked_add(padding) {
        Some(e) => e,
        None => return Err("unexpected eof".to_string()),
    };
    if end > data.len() {
        return Err("unexpected eof".to_string());
    }
    *pos = end;
    Ok(())
}

fn read_tl_string<'a>(data: &'a [u8], pos: &mut usize) -> Result<&'a str, String> {
    if *pos >= data.len() {
        return Err("unexpected eof".to_string());
    }
    let len = data[*pos] as usize;
    *pos += 1;
    let str_len = if len <= 253 {
        len
    } else if len == 254 {
        if *pos + 3 > data.len() {
            return Err("unexpected eof".to_string());
        }
        let l = u32::from_le_bytes([data[*pos], data[*pos + 1], data[*pos + 2], 0]) as usize;
        *pos += 3;
        l
    } else {
        return Err("bad string len".to_string());
    };
    let raw = read_bytes(data, pos, str_len)?;
    let header = 1 + if len <= 253 { 0 } else { 3 };
    let padding = (4 - ((header + str_len) % 4)) % 4;
    skip_padding(data, pos, padding)?;
    std::str::from_utf8(raw).map_err(|e| format!("utf8: {}", e))
}

fn read_tl_bytes_raw<'a>(data: &'a [u8], pos: &mut usize) -> Result<&'a [u8], String> {
    if *pos >= data.len() {
        return Err("unexpected eof".to_string());
    }
    let len = data[*pos] as usize;
    *pos += 1;
    let byte_len = if len <= 253 {
        len
    } else if len == 254 {
        if *pos + 3 > data.len() {
            return Err("unexpected eof".to_string());
        }
        let l = u32::from_le_bytes([data[*pos], data[*pos + 1], data[*pos + 2], 0]) as usize;
        *pos += 3;
        l
    } else {
        return Err("bad bytes len".to_string());
    };
    let raw = read_bytes(data, pos, byte_len)?;
    let header = 1 + if len <= 253 { 0 } else { 3 };
    let padding = (4 - ((header + byte_len) % 4)) % 4;
    skip_padding(data, pos, padding)?;
    Ok(raw)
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

    fn insert<V: IntoPyObject<'py>>(&mut self, obj: &Bound<'py, PyDict>, name: &'schema str, value: V) -> PyResult<()> {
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

fn read_field_value<'schema, 'py>(py: Python<'py>, schema: Option<&'schema Schema>, keys: &mut FieldKeys<'schema, 'py>, data: &[u8], pos: &mut usize, f: &TlFieldDef, remaining: u8) -> PyResult<PyObject> {
    match f.ftype.as_str() {
        "#" => Ok(read_u32(data, pos).map_err(PyValueError::new_err)?.to_object(py)),
        "int" | "Int" => Ok(read_i32(data, pos).map_err(PyValueError::new_err)?.to_object(py)),
        "long" | "Long" => Ok(read_i64(data, pos).map_err(PyValueError::new_err)?.to_object(py)),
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
        "double" | "Double" => Ok(read_f64(data, pos).map_err(PyValueError::new_err)?.to_object(py)),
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
                Ok(deserialize_fields(py, schema, keys, data, pos, &ctor.fields, ctor.has_flags, &f.ftype, next)?.into_any().unbind())
            } else {
                deserialize_tl(py, schema, keys, data, pos, remaining)
            }
        }
    }
}

fn read_tl_vector<'schema, 'py>(py: Python<'py>, schema: Option<&'schema Schema>, keys: &mut FieldKeys<'schema, 'py>, data: &[u8], pos: &mut usize, f: &TlFieldDef, remaining: u8) -> PyResult<PyObject> {
    let next = tl_child_budget(remaining)?;
    if !f.vector_bare {
        let vec_cid = read_u32(data, pos).map_err(PyValueError::new_err)?;
        if vec_cid != 0x1cb5c415 {
            return Err(PyValueError::new_err(format!("not a vector: {:08x}", vec_cid)));
        }
    }
    let count = read_i32(data, pos).map_err(PyValueError::new_err)?;
    if count < 0 || count > 1_000_000 {
        return Err(PyValueError::new_err("invalid vector count"));
    }
    let count = count as usize;
    let inner_type = f.vector_inner.as_deref().unwrap_or("int");
    if !f.vector_inner_is_vector && !matches!(inner_type,
        "#" | "int" | "Int" | "long" | "Long" | "int128" | "int256" |
        "string" | "String" | "bytes" | "Bytes" | "double" | "Double" |
        "Bool" | "boolTrue" | "boolFalse" | "true" | "True"
    ) {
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
        vector_inner: if f.vector_inner_is_vector { Some("int".to_string()) } else { None },
        vector_inner_is_vector: false,
    };
    let arr = PyList::empty_bound(py);
    for _ in 0..count {
        arr.append(read_field_value(py, schema, keys, data, pos, &inner_field, next)?)?;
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

fn deserialize_tl<'schema, 'py>(py: Python<'py>, schema: Option<&'schema Schema>, keys: &mut FieldKeys<'schema, 'py>, data: &[u8], pos: &mut usize, remaining: u8) -> PyResult<PyObject> {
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
        let result = deserialize_fields(py, schema, keys, data, pos, &ctor.fields, ctor.has_flags, name.as_ref(), next)?;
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
fn deserialize_constructor(py: Python<'_>, data: &[u8]) -> PyResult<PyObject> {
    let mut pos = 0;
    let schema = schema_arc();
    let mut keys = FieldKeys { entries: None };
    deserialize_tl(py, schema.as_deref(), &mut keys, data, &mut pos, MAX_TL_DECODE_DEPTH)
}


fn flag_index(name: &str) -> usize {
    if let Some(rest) = name.strip_prefix("flags") {
        if rest.is_empty() {
            return 0;
        }
        if let Ok(n) = rest.parse::<usize>() {
            if n >= 2 {
                return (n - 1).min(7);
            }
        }
    }
    0
}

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
    remaining.checked_sub(1).ok_or_else(|| "TL encode nesting limit exceeded".to_string())
}

fn serialize_named(name: &str, args: &Bound<'_, PyDict>, remaining: u8) -> Result<Vec<u8>, String> {
    let schema = schema_arc().ok_or_else(|| "schema not loaded".to_string())?;
    if let Some(tl) = schema.ctors.get(name) {
        return serialize_tl_py(name, args, tl.cid, &tl.fields, tl.has_flags, remaining).map_err(|e| e.to_string());
    }
    if let Some(tl) = schema.methods.get(name) {
        return serialize_tl_py(name, args, tl.cid, &tl.fields, tl.has_flags, remaining).map_err(|e| e.to_string());
    }
    Err(format!("unknown constructor {}", name))
}

fn serialize_tl_py(name: &str, args: &Bound<'_, PyDict>, cid: u32, fields: &[TlFieldDef], has_flags: bool, remaining: u8) -> PyResult<Vec<u8>> {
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
                let v = args.get_item(&f.name).ok().flatten().filter(|v| !v.is_none()).ok_or_else(|| PyValueError::new_err(format!("{}: missing field {} for {}.{}", name, f.name, group, bit)))?;
                let fb = encode_field_py(f, &v, remaining)
                    .map_err(|e| PyValueError::new_err(format!("{}:{}: {}", name, f.name, e)))?;
                buf.extend_from_slice(&fb);
            } else {
                let v = args.get_item(&f.name).ok().flatten().ok_or_else(|| PyValueError::new_err(format!("{}: missing required field {}", name, f.name)))?;
                let fb = encode_field_py(f, &v, remaining)
                    .map_err(|e| PyValueError::new_err(format!("{}:{}: {}", name, f.name, e)))?;
                buf.extend_from_slice(&fb);
            }
        }
    } else {
        for f in fields {
            let v = args.get_item(&f.name).ok().flatten()
                .ok_or_else(|| PyValueError::new_err(format!("{}: missing required field {}", name, f.name)))?;
            let fb = encode_field_py(f, &v, remaining)
                .map_err(|e| PyValueError::new_err(format!("{}:{}: {}", name, f.name, e)))?;
            buf.extend_from_slice(&fb);
        }
    }
    Ok(buf)
}

fn encode_field_py(f: &TlFieldDef, val: &Bound<'_, PyAny>, remaining: u8) -> Result<Vec<u8>, String> {
    match f.ftype.as_str() {
        "#" | "int" | "Int" => {
            let n = py_i64(val)? as i32;
            Ok(n.to_le_bytes().to_vec())
        }
        "long" | "Long" => {
            if val.downcast::<PyInt>().is_ok() {
                return Ok(py_i64(val)?.to_le_bytes().to_vec());
            }
            if val.downcast::<PyBytes>().is_ok() || (val.extract::<String>().map(|s| s.len() == 16 && s.bytes().all(|c| c.is_ascii_hexdigit())).unwrap_or(false)) {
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
            let n = val.extract::<f64>().map_err(|_| "double expected".to_string())?;
            Ok(n.to_le_bytes().to_vec())
        }
        "Bool" | "boolTrue" | "boolFalse" => {
            let b = val.extract::<bool>().map_err(|_| "bool expected".to_string())?;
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
                let args = val.downcast::<PyDict>().map_err(|_| "bare constructor expected dict".to_string())?;
                let encoded = serialize_tl_py(&f.ftype, args, ctor.cid, &ctor.fields, ctor.has_flags, encode_child_budget(remaining)?).map_err(|e| e.to_string())?;
                Ok(encoded[4..].to_vec())
            } else {
                encode_nested(val, remaining)
            }
        }
    }
}

fn encode_nested(val: &Bound<'_, PyAny>, remaining: u8) -> Result<Vec<u8>, String> {
    if let Ok(d) = val.downcast::<PyDict>() {
        let ctor = d.get_item("_")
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

fn encode_tl_vector_py(f: &TlFieldDef, val: &Bound<'_, PyAny>, remaining: u8) -> Result<Vec<u8>, String> {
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
            vector_inner: if f.vector_inner_is_vector { Some("int".to_string()) } else { None },
            vector_inner_is_vector: false,
        };
        let eb = encode_field_py(&inner_field, &item, remaining)?;
        buf.extend_from_slice(&eb);
    }
    Ok(buf)
}

fn encode_rpc_method(method: &str, args: &Bound<'_, PyDict>) -> PyResult<Vec<u8>> {
    let schema = schema_arc().ok_or_else(|| PyRuntimeError::new_err("schema not loaded"))?;
    let tl = schema.methods.get(method)
        .ok_or_else(|| PyValueError::new_err(format!("unknown method: {}", method)))?;
    serialize_tl_py(method, args, tl.cid, &tl.fields, tl.has_flags, MAX_TL_ENCODE_DEPTH - 1)
}

#[pyfunction]
fn serialize_method(py: Python<'_>, method: &str, args: Bound<'_, PyAny>) -> PyResult<Py<PyBytes>> {
    let data = encode_rpc_method(method, &as_dict(py, &args)?)?;
    Ok(PyBytes::new_bound(py, &data).unbind())
}

#[pyfunction]
fn serialize_constructor(py: Python<'_>, name: &str, args: Bound<'_, PyAny>) -> PyResult<Py<PyBytes>> {
    let schema = schema_arc().ok_or_else(|| PyRuntimeError::new_err("schema not loaded"))?;
    let tl = schema.ctors.get(name)
        .ok_or_else(|| PyValueError::new_err(format!("unknown constructor: {}", name)))?;
    let dict = as_dict(py, &args)?;
    let data = serialize_tl_py(name, &dict, tl.cid, &tl.fields, tl.has_flags, MAX_TL_ENCODE_DEPTH - 1)?;
    Ok(PyBytes::new_bound(py, &data).unbind())
}

#[pyfunction]
fn dumps(py: Python<'_>, obj: Bound<'_, PyAny>) -> PyResult<Py<PyBytes>> {
    if let Ok(b) = obj.downcast::<PyBytes>() {
        return Ok(PyBytes::new_bound(py, b.as_bytes()).unbind());
    }
    let dict = as_dict(py, &obj)?;
    let name = dict
        .get_item("_")?
        .and_then(|x| x.extract::<String>().ok())
        .ok_or_else(|| PyValueError::new_err("dumps requires _ constructor name"))?;
    let data = serialize_named(&name, &dict, MAX_TL_ENCODE_DEPTH - 1).map_err(PyValueError::new_err)?;
    Ok(PyBytes::new_bound(py, &data).unbind())
}

#[pyfunction]
fn loads(py: Python<'_>, data: &[u8]) -> PyResult<PyObject> {
    deserialize_constructor(py, data)
}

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
    py: Python<'_>, data_len: usize, prefix: &[u8],
    write: impl FnOnce(&mut [MaybeUninit<u8>]),
) -> PyResult<Py<PyBytes>> {
    let length = data_len.checked_add(prefix.len()).and_then(|length| isize::try_from(length).ok())
        .ok_or_else(|| PyValueError::new_err("AES-IGE output is too large"))?;
    unsafe {
        let pointer = pyo3::ffi::PyBytes_FromStringAndSize(std::ptr::null(), length);
        let result = Bound::from_owned_ptr_or_err(py, pointer)?.downcast_into_unchecked::<PyBytes>();
        let buffer = pyo3::ffi::PyBytes_AsString(result.as_ptr()).cast::<MaybeUninit<u8>>();
        if !prefix.is_empty() {
            std::ptr::copy_nonoverlapping(prefix.as_ptr(), buffer.cast(), prefix.len());
        }
        write(std::slice::from_raw_parts_mut(buffer.add(prefix.len()), data_len));
        Ok(result.unbind())
    }
}

fn aes_ige_bytes(
    py: Python<'_>, data: &[u8], key: &[u8], iv: &[u8], direction: u8, prefix: &[u8],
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
    py: Python<'_>, data: &[u8], key: &Bound<'_, PyBytes>, iv: &[u8], direction: u8,
) -> PyResult<Py<PyBytes>> {
    let cipher = AesIge::new(data, key.as_bytes(), iv, direction).map_err(PyValueError::new_err)?;
    if data.is_empty() {
        return allocate_ige_output(py, data.len(), &[], |out| cipher.write(out));
    }
    allocate_ige_output(py, data.len(), &[], |out| {
        let written = IGE_KEY.try_with(|cache| {
            let Ok(mut cache) = cache.try_borrow_mut() else { return false };
            if let Some(entry) = cache.as_ref().filter(|entry| entry.key.as_ptr() == key.as_ptr()) {
                bulk_crypto(py, data.len(), || cipher.write_prepared(&entry.schedule, out));
                return true;
            }
            if unsafe { pyo3::ffi::PyBytes_CheckExact(key.as_ptr()) } == 0 {
                return false;
            }
            let schedule = cipher.prepare();
            bulk_crypto(py, data.len(), || cipher.write_prepared(&schedule, out));
            *cache = Some(CachedIgeKey { key: key.clone().unbind(), schedule });
            true
        }).unwrap_or(false);
        if !written {
            bulk_crypto(py, data.len(), || cipher.write(out));
        }
    })
}

#[pyfunction]
fn aes_ige_enc(py: Python<'_>, data: &[u8], key: &Bound<'_, PyBytes>, iv: &[u8]) -> PyResult<Py<PyBytes>> {
    aes_ige_cached(py, data, key, iv, 1)
}

#[pyfunction]
fn aes_ige_dec(py: Python<'_>, data: &[u8], key: &Bound<'_, PyBytes>, iv: &[u8]) -> PyResult<Py<PyBytes>> {
    aes_ige_cached(py, data, key, iv, 0)
}

#[pyfunction]
fn aes_ige_enc_prefixed(
    py: Python<'_>, data: &[u8], key: &[u8], iv: &[u8], prefix: &[u8],
) -> PyResult<Py<PyBytes>> {
    aes_ige_bytes(py, data, key, iv, 1, prefix)
}

#[pyfunction]
fn aes_ige_dec_from(
    py: Python<'_>, data: &[u8], key: &[u8], iv: &[u8], offset: usize,
) -> PyResult<Py<PyBytes>> {
    let data = data.get(offset..).ok_or_else(|| PyValueError::new_err("AES-IGE offset is out of range"))?;
    aes_ige_bytes(py, data, key, iv, 0, &[])
}

#[pyfunction]
fn aes_ige_enc_raw(py: Python<'_>, data: &[u8], key: &Bound<'_, PyBytes>, iv: &[u8]) -> PyResult<Py<PyBytes>> {
    aes_ige_cached(py, data, key, iv, 1)
}

#[pyfunction]
fn aes_ige_dec_raw(py: Python<'_>, data: &[u8], key: &Bound<'_, PyBytes>, iv: &[u8]) -> PyResult<Py<PyBytes>> {
    aes_ige_cached(py, data, key, iv, 0)
}

#[pyfunction]
fn cut(py: Python<'_>, data: &[u8], offset: usize, length: usize) -> PyResult<Py<PyBytes>> {
    if offset > data.len() { return Err(PyValueError::new_err("offset out of range")); }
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
#[cfg(all(feature = "gcm-asm", target_arch = "x86_64", target_os = "linux", target_env = "gnu"))]
mod handshake_asm;

#[pymodule]
fn ext(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(load_schema, m)?)?;
    m.add_function(wrap_pyfunction!(load_schema_tl, m)?)?;
    m.add_function(wrap_pyfunction!(botjson::_botapi_decode_json, m)?)?;
    m.add_function(wrap_pyfunction!(handshake::mtproto_factor_pq, m)?)?;
    m.add_function(wrap_pyfunction!(handshake::mtproto_dh_exchange, m)?)?;
    m.add_function(wrap_pyfunction!(schema_info, m)?)?;
    m.add_function(wrap_pyfunction!(serialize_method, m)?)?;
    m.add_function(wrap_pyfunction!(serialize_constructor, m)?)?;
    m.add_function(wrap_pyfunction!(deserialize_constructor, m)?)?;
    m.add_function(wrap_pyfunction!(dumps, m)?)?;
    m.add_function(wrap_pyfunction!(loads, m)?)?;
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
