use std::collections::HashMap;

use jiter::{Jiter, JiterError, JiterErrorType, JsonErrorType, NumberAny, NumberInt, Peek};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PyString};

fn parse_value<'py>(
    py: Python<'py>,
    jiter: &mut Jiter<'_>,
    peek: Peek,
    keys: &mut Option<HashMap<String, Bound<'py, PyString>>>,
    depth: u8,
) -> Option<Bound<'py, PyAny>> {
    if depth == 0 {
        return None;
    }
    match peek {
        Peek::Null => {
            jiter.known_null().ok()?;
            Some(py.None().into_bound(py))
        }
        Peek::True | Peek::False => Some(
            PyBool::new(py, jiter.known_bool(peek).ok()?)
                .to_owned()
                .into_any(),
        ),
        Peek::String => Some(PyString::new(py, jiter.known_str().ok()?).into_any()),
        Peek::Array => {
            let mut values = Vec::new();
            let mut item = jiter.known_array().ok()?;
            while let Some(peek) = item {
                values.push(parse_value(py, jiter, peek, keys, depth - 1)?);
                item = jiter.array_step().ok()?;
            }
            Some(PyList::new(py, values).ok()?.into_any())
        }
        Peek::Object => {
            let dict = PyDict::new(py);
            let mut item = jiter.known_object().ok()?;
            while let Some(key) = item {
                let py_key = match keys {
                    Some(keys) => {
                        if let Some(existing) = keys.get(key) {
                            existing.clone()
                        } else {
                            let native = PyString::new(py, key);
                            keys.insert(key.to_owned(), native.clone());
                            native
                        }
                    }
                    None => PyString::new(py, key),
                };
                let peek = jiter.peek().ok()?;
                let value = parse_value(py, jiter, peek, keys, depth - 1)?;
                dict.set_item(py_key, value).ok()?;
                item = jiter.next_key().ok()?;
            }
            Some(dict.into_any())
        }
        _ => match jiter.known_number(peek) {
            Ok(NumberAny::Int(NumberInt::Int(value))) => {
                Some(value.into_pyobject(py).ok()?.into_any())
            }
            Ok(NumberAny::Float(value)) => Some(value.into_pyobject(py).ok()?.into_any()),
            Err(JiterError {
                error_type: JiterErrorType::JsonError(JsonErrorType::NumberOutOfRange),
                ..
            }) => {
                let mut probe = jiter.clone();
                let raw = probe.next_number_bytes().ok()?;
                if !raw.iter().any(|byte| matches!(byte, b'.' | b'e' | b'E')) {
                    return None;
                }
                Some(
                    jiter
                        .known_float(peek)
                        .ok()?
                        .into_pyobject(py)
                        .ok()?
                        .into_any(),
                )
            }
            Err(_) => None,
        },
    }
}

#[pyfunction]
pub(crate) fn _botapi_decode_json<'py>(py: Python<'py>, raw: &[u8]) -> Option<Bound<'py, PyAny>> {
    let mut jiter = Jiter::new(raw);
    let peek = jiter.peek().ok()?;
    if peek != Peek::Object {
        return None;
    }
    let mut keys = (raw.len() >= 4096).then(HashMap::new);
    let output = parse_value(py, &mut jiter, peek, &mut keys, 128)?;
    jiter.finish().ok()?;
    Some(output)
}
