use libloading::Library;
use serde_json::{Value, json};
use std::{
    error::Error,
    ffi::{CStr, CString, c_char},
    hint::black_box,
    io::{self, BufRead, Write},
    path::Path,
    time::Instant,
};

pub fn worker(path: &Path, version: &str) -> Result<(), Box<dyn Error>> {
    let library = unsafe { Library::new(path)? };
    let execute = unsafe {
        library.get::<unsafe extern "C" fn(*const c_char) -> *const c_char>(b"td_execute\0")?
    };
    for (request, expected_kind) in [
        (
            cr#"{"@type":"setLogVerbosityLevel","new_verbosity_level":0}"#,
            "ok",
        ),
        (
            cr#"{"@type":"getOption","name":"version"}"#,
            "optionValueString",
        ),
    ] {
        let response = unsafe { execute(request.as_ptr()) };
        if response.is_null() {
            return Err("TDLib returned no identification data".into());
        }
        let parsed: Value = serde_json::from_slice(unsafe { CStr::from_ptr(response) }.to_bytes())?;
        if parsed["@type"] != expected_kind
            || (expected_kind == "optionValueString" && parsed["value"] != version)
        {
            return Err(format!("unexpected TDLib identification: {parsed}").into());
        }
    }
    let mut output = io::BufWriter::new(io::stdout().lock());
    writeln!(
        output,
        "{}",
        json!({"library": format!("TDLib {version}"), "language": "C++ / tdjson", "provenance":{"version":version,"interface":"td_execute"}})
    )?;
    output.flush()?;
    for line in io::stdin().lock().lines() {
        let batch: Value = serde_json::from_str(&line?)?;
        let html = batch["html"].as_str().ok_or("missing input")?;
        let iterations = batch["iterations"]
            .as_u64()
            .filter(|&n| n > 0)
            .ok_or("invalid iteration count")?;
        let request = CString::new(
            json!({"@type":"parseTextEntities", "text":html, "parse_mode":{"@type":"textParseModeHTML"}})
                .to_string(),
        )?;
        let start = Instant::now();
        let mut response = std::ptr::null();
        for _ in 0..iterations {
            response = black_box(unsafe { execute(black_box(request.as_ptr())) });
        }
        let ns = start.elapsed().as_secs_f64() * 1e9 / iterations as f64;
        if response.is_null() {
            return Err("TDLib returned no response".into());
        }
        let parsed: Value = serde_json::from_slice(unsafe { CStr::from_ptr(response) }.to_bytes())?;
        if parsed["@type"] != "formattedText" {
            return Err(format!("unexpected TDLib response: {parsed}").into());
        }
        writeln!(
            output,
            "{}",
            json!({"ns_per_call":ns,"observed":normalize(&parsed)?})
        )?;
        output.flush()?;
    }
    Ok(())
}

fn normalize(parsed: &Value) -> Result<Value, Box<dyn Error>> {
    let mut entities = Vec::new();
    for entity in parsed["entities"].as_array().ok_or("missing entities")? {
        let kind = match entity["type"]["@type"].as_str() {
            Some("textEntityTypeBold") => "bold",
            Some("textEntityTypeItalic") => "italic",
            Some("textEntityTypeCode") => "code",
            Some("textEntityTypeUnderline") => "underline",
            Some("textEntityTypeStrikethrough") => "strike",
            Some("textEntityTypeTextUrl") => "texturl",
            _ => "unsupported entity",
        };
        let mut row = json!({"kind":kind,"offset":entity["offset"],"length":entity["length"]});
        if kind == "texturl" {
            row["url"] = entity["type"]["url"].clone();
        }
        entities.push(row);
    }
    entities.sort_by_cached_key(|e| {
        (
            e["offset"].as_i64().unwrap_or(-1),
            e["length"].as_i64().unwrap_or(-1),
            e["kind"].as_str().unwrap_or("").to_owned(),
        )
    });
    Ok(json!({"text":parsed["text"],"entities":entities}))
}
