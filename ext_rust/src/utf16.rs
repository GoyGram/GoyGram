use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction]
pub fn utf16_fix_entities(
    py: Python<'_>,
    text: &str,
    entities: &Bound<'_, PyList>,
) -> PyResult<()> {
    let mut positions = Vec::new();
    let mut offset = 0;
    positions.push(offset);
    for ch in text.chars() {
        offset += ch.len_utf16();
        positions.push(offset);
    }
    let offset_key = pyo3::intern!(py, "offset");
    let length_key = pyo3::intern!(py, "length");
    for entity in entities.iter() {
        let entity = entity.downcast::<PyDict>()?;
        let start: usize = entity
            .get_item(offset_key)?
            .ok_or_else(|| PyValueError::new_err("missing entity offset"))?
            .extract()?;
        let length: usize = entity
            .get_item(length_key)?
            .ok_or_else(|| PyValueError::new_err("missing entity length"))?
            .extract()?;
        let end = start
            .checked_add(length)
            .filter(|&end| end < positions.len())
            .ok_or_else(|| PyValueError::new_err("entity outside text"))?;
        entity.set_item(offset_key, positions[start])?;
        entity.set_item(length_key, positions[end] - positions[start])?;
    }
    Ok(())
}
