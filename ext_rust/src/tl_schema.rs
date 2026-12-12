use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::sync::{Arc, RwLock};

use crate::schema_tl;

pub(super) struct Schema {
    pub(super) methods: HashMap<String, Arc<TlMethod>>,
    pub(super) ctors: HashMap<String, Arc<TlConstructor>>,
    pub(super) by_cid: HashMap<u32, (Arc<str>, Arc<TlConstructor>)>,
    pub(super) layer: u32,
}

static SCHEMA: RwLock<Option<Arc<Schema>>> = RwLock::new(None);

fn read_guard<T>(lock: &RwLock<T>) -> std::sync::RwLockReadGuard<'_, T> {
    lock.read().unwrap_or_else(|e| e.into_inner())
}

fn write_guard<T>(lock: &RwLock<T>) -> std::sync::RwLockWriteGuard<'_, T> {
    lock.write().unwrap_or_else(|e| e.into_inner())
}

pub(super) fn schema_arc() -> Option<Arc<Schema>> {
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

fn build_schema(
    layer: u32,
    methods: HashMap<String, TlMethod>,
    ctors: HashMap<String, TlConstructor>,
) -> Arc<Schema> {
    let methods: HashMap<String, Arc<TlMethod>> =
        methods.into_iter().map(|(k, v)| (k, Arc::new(v))).collect();
    let mut by_cid = HashMap::with_capacity(ctors.len());
    let ctors: HashMap<String, Arc<TlConstructor>> = ctors
        .into_iter()
        .map(|(k, v)| {
            let a = Arc::new(v);
            by_cid.insert(a.cid, (Arc::<str>::from(k.as_str()), a.clone()));
            (k, a)
        })
        .collect();
    Arc::new(Schema {
        methods,
        ctors,
        by_cid,
        layer,
    })
}

fn install_schema(
    layer: u32,
    methods: HashMap<String, TlMethod>,
    ctors: HashMap<String, TlConstructor>,
) {
    let schema = build_schema(layer, methods, ctors);
    *write_guard(&SCHEMA) = Some(schema);
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(super) struct TlFieldDef {
    pub(super) name: String,
    #[serde(rename = "type")]
    pub(super) ftype: String,
    #[serde(default)]
    pub(super) flag_bit: Option<u32>,
    #[serde(default)]
    pub(super) flags_group: Option<String>,
    #[serde(default)]
    pub(super) is_bare: bool,
    #[serde(default)]
    pub(super) is_vector: bool,
    #[serde(default)]
    pub(super) vector_bare: bool,
    #[serde(default)]
    pub(super) vector_inner: Option<String>,
    #[serde(default)]
    pub(super) vector_inner_is_vector: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(super) struct TlMethod {
    pub(super) cid: u32,
    pub(super) fields: Vec<TlFieldDef>,
    #[serde(default)]
    pub(super) has_flags: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(super) struct TlConstructor {
    pub(super) cid: u32,
    pub(super) fields: Vec<TlFieldDef>,
    #[serde(default)]
    pub(super) has_flags: bool,
}

#[derive(Debug, Deserialize)]
pub(super) struct SchemaInput {
    #[serde(default)]
    pub(super) layer: u32,
    pub(super) methods: HashMap<String, TlMethod>,
    #[serde(default)]
    pub(super) constructors: HashMap<String, TlConstructor>,
}

static BOOTSTRAP_SCHEMA_JSON: &str = include_str!("bootstrap.json");

fn info_dict(
    py: Python<'_>,
    layer: u32,
    methods: usize,
    constructors: usize,
) -> PyResult<PyObject> {
    let d = PyDict::new_bound(py);
    d.set_item("layer", layer)?;
    d.set_item("methods", methods as u32)?;
    d.set_item("constructors", constructors as u32)?;
    Ok(d.into_any().unbind())
}

#[pyfunction]
pub(super) fn load_schema(py: Python<'_>, schema_json: &str) -> PyResult<PyObject> {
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
pub(super) fn load_schema_tl(
    py: Python<'_>,
    api_text: &str,
    layer: u32,
    mtproto_text: Option<&str>,
) -> PyResult<PyObject> {
    let raw = schema_tl::parse(api_text, layer, mtproto_text).map_err(PyValueError::new_err)?;
    let methods = raw.methods.len();
    let constructors = raw.constructors.len();
    install_schema(layer, raw.methods, raw.constructors);
    info_dict(py, layer, methods, constructors)
}

#[pyfunction]
pub(super) fn schema_info(py: Python<'_>) -> PyResult<PyObject> {
    match schema_arc() {
        Some(s) => info_dict(py, s.layer, s.methods.len(), s.ctors.len()),
        None => info_dict(py, 0, 0, 0),
    }
}

pub(super) fn flag_index(name: &str) -> usize {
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
