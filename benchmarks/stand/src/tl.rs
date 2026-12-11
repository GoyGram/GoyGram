use crate::{Result, child_json, command, write};
use serde::Deserialize;
use serde_json::{Value, json};
use sha3::{
    Shake256,
    digest::{ExtendableOutput, Update, XofReader},
};
use std::{collections::BTreeSet, path::Path};

#[derive(Deserialize)]
pub struct Config {
    cpu: Option<String>,
    workers: Vec<Vec<String>>,
}

fn field(x: &[u8], buf: &mut Vec<u8>) {
    if x.len() < 254 {
        buf.push(x.len() as u8);
    } else {
        buf.push(254);
        buf.extend_from_slice(&(x.len() as u32).to_le_bytes()[..3]);
    }
    buf.extend_from_slice(x);
    while !buf.len().is_multiple_of(4) {
        buf.push(0);
    }
}

fn fixtures() -> Value {
    let mut fixtures = serde_json::Map::new();
    for (name, text) in [
        ("notify-ASCII", "Status ready".to_string()),
        ("notify-Unicode", "Проверка ✅ 結果".to_string()),
        ("long-message", "Status ready. ".repeat(256)),
    ] {
        let mut bytes = [0xfef48f62u32, 0, 0x7da07ec9]
            .into_iter()
            .flat_map(u32::to_le_bytes)
            .collect();
        field(text.as_bytes(), &mut bytes);
        bytes.extend_from_slice(&42u64.to_le_bytes());
        fixtures.insert(name.into(), json!({"operation":"encode","constructor":"send","bytes":hex::encode(bytes),"text":text,"iterations":5000}));
    }
    for size in [4096, 65536] {
        let mut shake = Shake256::default();
        shake.update(b"codec fixture");
        let mut payload = vec![0; size];
        shake.finalize_xof().read(&mut payload);
        let mut bytes = 0xb304a621u32.to_le_bytes().to_vec();
        bytes.extend_from_slice(&123u64.to_le_bytes());
        bytes.extend_from_slice(&0u32.to_le_bytes());
        field(&payload, &mut bytes);
        fixtures.insert(format!("upload-{size}"), json!({"operation":"encode","constructor":"upload","bytes":hex::encode(bytes),"payload":hex::encode(payload),"iterations":1200}));
    }
    for (name, constructor, words) in [
        (
            "read-update-state",
            "state",
            [0xa56c2a3e, 17, 4, 1797000000, 42, 2],
        ),
        (
            "read-sent-reply",
            "sent",
            [0x9015e101, 2, 42, 17, 1, 1797000000],
        ),
    ] {
        let bytes: Vec<u8> = words.into_iter().flat_map(u32::to_le_bytes).collect();
        fixtures.insert(name.into(),json!({"operation":"decode","constructor":constructor,"bytes":hex::encode(bytes),"iterations":8000}));
    }
    Value::Object(fixtures)
}

pub fn run(config: Config, output: &Path) -> Result<()> {
    if config.workers.len() < 2 {
        return Err("use at least two real library workers".into());
    }
    let fixture = output.with_extension("fixture.json");
    let inputs = fixtures();
    write(&fixture, &inputs)?;
    let result = (|| -> Result<()> {
        let cases: BTreeSet<&str> = inputs
            .as_object()
            .unwrap()
            .keys()
            .map(String::as_str)
            .collect();
        let mut all = Vec::new();
        for recipe in config.workers {
            let args = recipe
                .iter()
                .map(|a| a.replace("{fixture}", &fixture.to_string_lossy()))
                .collect::<Vec<_>>();
            let rows = child_json(command(&args, config.cpu.as_deref())?)?;
            let rows = rows.as_array().ok_or("expected array of TL rows")?;
            let seen: BTreeSet<_> = rows.iter().filter_map(|r| r["case"].as_str()).collect();
            if seen != cases || rows.len() != cases.len() {
                return Err("every worker must validate and measure all identical inputs".into());
            }
            for mut row in rows.iter().cloned() {
                let mut values = row["samples_ns"]
                    .as_array()
                    .ok_or("missing samples")?
                    .iter()
                    .filter_map(Value::as_f64)
                    .collect::<Vec<_>>();
                if values.len() != 7 || values.iter().any(|x| !x.is_finite() || *x <= 0.0) {
                    return Err("invalid timer samples".into());
                }
                values.sort_by(f64::total_cmp);
                row["median_ns"] = json!(values[3]);
                all.push(row);
            }
        }
        write(output, &all)
    })();
    let _ = std::fs::remove_file(fixture);
    result
}
