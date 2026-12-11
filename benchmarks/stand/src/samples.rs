use crate::{Result, child_json, command, write};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{collections::BTreeSet, path::Path};

#[derive(Deserialize)]
pub struct Config {
    workers: Vec<Vec<String>>,
    cpu: Option<String>,
}
pub fn run(config: Config, output: &Path) -> Result<()> {
    let mut rows = Vec::new();
    let mut cells = BTreeSet::new();
    for worker in config.workers {
        let data = child_json(command(&worker, config.cpu.as_deref())?)?;
        let batch = data
            .get("results")
            .and_then(Value::as_array)
            .ok_or("worker did not return results")?;
        for row in batch {
            let id = serde_json::to_string(&json!([
                row["implementation"],
                row["mode"],
                row["operation"],
                row["bytes"]
            ]))?;
            let samples = row["ns_per_op"]
                .as_array()
                .ok_or("missing repeated sample values")?;
            if samples.is_empty()
                || !cells.insert(id)
                || samples
                    .iter()
                    .any(|v| !matches!(v.as_f64(), Some(x) if x.is_finite() && x > 0.0))
            {
                return Err("invalid or duplicated benchmark sample group".into());
            }
            rows.push(row.clone());
        }
    }
    if rows.is_empty() {
        return Err("no benchmark samples".into());
    }
    write(output, &json!({"results": rows}))
}
