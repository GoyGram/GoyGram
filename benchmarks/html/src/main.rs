use serde::Serialize;
use serde_json::{Value, json};
use std::{
    collections::BTreeSet,
    error::Error,
    io::Write,
    path::{Path, PathBuf},
    process::{Command, Stdio},
};

type Err = Box<dyn Error>;

#[derive(Serialize)]
struct Case {
    case: &'static str,
    html: String,
    iterations: usize,
    repeats: usize,
    expected: Value,
}

fn encode(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}

fn case(name: &'static str, parts: &[(&str, &str, &str)], times: usize, items: usize) -> Case {
    let mut html = String::new();
    let mut text = String::new();
    let mut entities = Vec::new();
    for i in 0..items {
        if i != 0 {
            html.push_str(" · ");
            text.push_str(" · ");
        }
        for &(tag, plain, attr) in parts {
            let offset = text.encode_utf16().count();
            text.push_str(plain);
            let escaped = encode(plain);
            if tag.is_empty() {
                html.push_str(&escaped);
                continue;
            }
            let length = plain.encode_utf16().count();
            let kind = match tag {
                "b" | "strong" => "bold",
                "i" | "em" => "italic",
                "code" => "code",
                "u" => "underline",
                "s" => "strike",
                "a" => "texturl",
                _ => panic!("unhandled tag"),
            };
            let mut entity = json!({"kind":kind,"offset":offset,"length":length});
            if tag == "a" {
                entity["url"] = json!(attr);
                html.push_str(&format!("<a href=\"{}\">{escaped}</a>", encode(attr)));
            } else {
                html.push_str(&format!("<{tag}>{escaped}</{tag}>"));
            }
            entities.push(entity);
        }
    }
    Case {
        case: name,
        html,
        iterations: times,
        repeats: 7,
        expected: json!({"text":text,"entities":entities}),
    }
}

fn run(exe: &Path, adapter: &Path, imp: &str, stdin: &[u8]) -> Result<Vec<Value>, Err> {
    let mut child = Command::new(exe)
        .arg(adapter)
        .arg(imp)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()?;
    child
        .stdin
        .take()
        .ok_or("failed to open worker input")?
        .write_all(stdin)?;
    let out = child.wait_with_output()?;
    if !out.status.success() {
        return Err(format!("{imp}: {}", out.status).into());
    }
    Ok(serde_json::from_slice(&out.stdout)?)
}

fn main() -> Result<(), Err> {
    let args = std::env::args_os()
        .skip(1)
        .map(PathBuf::from)
        .collect::<Vec<_>>();
    let [python, node, dir, out] = &args[..] else {
        return Err(
            "Usage: goy-bench-html <python> <node> <adapter-directory> <output.json>".into(),
        );
    };
    let examples = [
        case(
            "Plain ASCII",
            &[("", "Status report is ready.", "")],
            4000,
            1,
        ),
        case("Plain Unicode", &[("", "Сводка 🙂 結果", "")], 4000, 1),
        case(
            "Bold and italic",
            &[("b", "Status", ""), ("", " is ", ""), ("i", "ready", "")],
            2800,
            1,
        ),
        case(
            "UTF-16 offsets",
            &[
                ("", "🙂 ", ""),
                ("b", "Привет🙂", ""),
                ("", " — ", ""),
                ("i", "結果", ""),
            ],
            2400,
            1,
        ),
        case(
            "URL with entities",
            &[
                ("", "Build & outcome: ", ""),
                ("a", "Details", "https://example.com/?test=1&sample=2"),
            ],
            2400,
            1,
        ),
        case(
            "Inline code",
            &[
                ("", "Compute ", ""),
                ("code", "a<b && b>c", ""),
                ("", " next.", ""),
            ],
            2400,
            1,
        ),
        case(
            "Adjacent styles",
            &[
                ("b", "Bold", ""),
                ("i", "italic", ""),
                ("u", "underlined", ""),
                ("s", "strike", ""),
            ],
            2000,
            1,
        ),
        case(
            "Repeated report",
            &[
                ("b", "7 new messages", ""),
                ("", " — ", ""),
                ("a", "Read more", "https://example.com/"),
                ("", " (✅)", ""),
            ],
            160,
            32,
        ),
    ];
    let input = serde_json::to_vec(&examples)?;
    let order = [
        (python, "worker.py", "goygram"),
        (node, "worker.cjs", "teleproto"),
        (python, "worker.py", "telethon"),
        (node, "worker.cjs", "mtcute"),
    ];
    let mut accepted = Vec::new();
    let mut mismatches = Vec::new();
    for (exe, adapter, imp) in order {
        let samples = run(exe, &dir.join(adapter), imp, &input)?;
        let mut seen = BTreeSet::new();
        for mut row in samples {
            let case = row["case"].as_str().ok_or("missing case")?.to_owned();
            let library = row["library"].as_str().ok_or("missing library")?.to_owned();
            assert!(seen.insert(case.clone()), "duplicated worker case");
            let expected = &examples
                .iter()
                .find(|c| c.case == case)
                .ok_or("unknown worker case")?
                .expected;
            let probe = row
                .as_object_mut()
                .unwrap()
                .remove("observed")
                .ok_or("missing output check")?;
            if &probe != expected {
                mismatches.push(json!({"case":case,"library":library,"reason":"different normalized output","expected_entities":expected["entities"].as_array().unwrap().len(),"actual_entities":probe["entities"].as_array().unwrap().len()}));
                continue;
            }
            let mut time = row["samples_ns"]
                .as_array()
                .ok_or("missing samples")?
                .iter()
                .map(|v| v.as_f64().unwrap())
                .collect::<Vec<_>>();
            assert!(time.len() == 7 && time.iter().all(|n| n.is_finite() && *n > 0.));
            time.sort_by(f64::total_cmp);
            row["median_ns"] = json!(time[3]);
            accepted.push(row);
        }
        assert_eq!(seen.len(), examples.len());
    }
    for example in &examples {
        if let Some(row) = ferogram(example) {
            accepted.push(row);
        } else {
            mismatches.push(json!({"case":example.case,"library":"Ferogram parsers 0.6.8","reason":"different normalized output"}));
        }
    }
    for example in &examples {
        let total = accepted
            .iter()
            .filter(|r| r["case"] == example.case)
            .count();
        assert!(
            total >= 2,
            "fewer than two matching outputs for {}",
            example.case
        );
    }
    std::fs::write(out, serde_json::to_vec_pretty(&accepted)?)?;
    let report = out.with_file_name("html-comparison-mismatches.json");
    std::fs::write(report, serde_json::to_vec_pretty(&mismatches)?)?;
    eprintln!(
        "{} matched timings; {} semantically different rows excluded",
        accepted.len(),
        mismatches.len()
    );
    Ok(())
}

fn ferogram(case: &Case) -> Option<Value> {
    use ferogram_tl_types::enums::MessageEntity as E;
    use std::{hint::black_box, time::Instant};
    let (text, entities) = ferogram_parsers::parse_html(&case.html);
    let mut actual = Vec::with_capacity(entities.len());
    for e in entities {
        let row = match e {
            E::Bold(e) => json!({"kind":"bold","offset":e.offset,"length":e.length}),
            E::Italic(e) => json!({"kind":"italic","offset":e.offset,"length":e.length}),
            E::Code(e) => json!({"kind":"code","offset":e.offset,"length":e.length}),
            E::Underline(e) => json!({"kind":"underline","offset":e.offset,"length":e.length}),
            E::Strike(e) => json!({"kind":"strike","offset":e.offset,"length":e.length}),
            E::TextUrl(e) => {
                json!({"kind":"texturl","offset":e.offset,"length":e.length,"url":e.url})
            }
            _ => return None,
        };
        actual.push(row);
    }
    actual.sort_by_key(|e| {
        (
            e["offset"].as_i64().unwrap(),
            e["length"].as_i64().unwrap(),
            e["kind"].as_str().unwrap().to_owned(),
        )
    });
    if json!({"text":text,"entities":actual}) != case.expected {
        return None;
    }
    let mut timings = Vec::new();
    for _ in 0..case.repeats {
        let started = Instant::now();
        for _ in 0..case.iterations {
            black_box(ferogram_parsers::parse_html(black_box(&case.html)));
        }
        timings.push(started.elapsed().as_secs_f64() * 1e9 / case.iterations as f64);
    }
    let mut sorted = timings.clone();
    sorted.sort_by(f64::total_cmp);
    Some(
        json!({"case":case.case,"library":"Ferogram parsers 0.6.8","language":"Rust","samples_ns":timings,"median_ns":sorted[sorted.len()/2]}),
    )
}
