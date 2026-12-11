use crate::{Result, child_json, command, read, write};
use serde::Deserialize;
use serde_json::Value;
use std::{collections::BTreeMap, path::Path};

#[derive(Deserialize)]
pub struct Config {
    cpu: Option<String>,
    baseline: Option<String>,
    workers: Vec<Vec<String>>,
}
pub fn run(config: Config, out: &Path) -> Result<()> {
    let mut rows: Vec<Value> = match config.baseline {
        Some(p) => read(&p)?,
        None => Vec::new(),
    };
    for worker in config.workers {
        let chunk: Vec<Value> =
            serde_json::from_value(child_json(command(&worker, config.cpu.as_deref())?)?)?;
        rows.extend(chunk);
    }
    let mut seen = BTreeMap::new();
    for row in &rows {
        let size = row["bytes"].as_u64().ok_or("missing input size")?;
        let hash = row["ciphertext_sha256"]
            .as_str()
            .ok_or("missing ciphertext digest")?;
        let expected = seen.entry(size).or_insert(hash);
        if hash != *expected
            || row["median_ns"]
                .as_f64()
                .is_none_or(|n| !n.is_finite() || n <= 0.)
        {
            return Err(format!("different IGE outputs or invalid timing for {size} bytes").into());
        }
    }
    if seen.len() < 3 {
        return Err("missing IGE size groups".into());
    }
    write(out, &rows)
}
