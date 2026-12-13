use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};

fn utf16_positions(py: Python<'_>, text: &Bound<'_, PyString>) -> PyResult<Vec<usize>> {
    if let Ok(s) = text.to_str() {
        let mut positions = Vec::with_capacity(s.len() + 1);
        let mut offset = 0;
        positions.push(offset);
        for ch in s.chars() {
            offset += ch.len_utf16();
            positions.push(offset);
        }
        return Ok(positions);
    }
    let encoded = text.call_method1(
        pyo3::intern!(py, "encode"),
        (
            pyo3::intern!(py, "utf-32-le"),
            pyo3::intern!(py, "surrogatepass"),
        ),
    )?;
    let raw = encoded.downcast::<PyBytes>()?.as_bytes();
    let mut positions = Vec::with_capacity(raw.len() / 4 + 1);
    let mut offset = 0;
    positions.push(offset);
    for chunk in raw.chunks_exact(4) {
        let cp = u32::from_le_bytes([chunk[0], chunk[1], chunk[2], chunk[3]]);
        offset += 1 + usize::from(cp > 0xFFFF);
        positions.push(offset);
    }
    Ok(positions)
}

#[pyfunction]
pub fn utf16_fix_entities(
    py: Python<'_>,
    text: &Bound<'_, PyString>,
    entities: &Bound<'_, PyList>,
) -> PyResult<()> {
    let positions = utf16_positions(py, text)?;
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
