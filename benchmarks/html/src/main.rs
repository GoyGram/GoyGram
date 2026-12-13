mod tdlib;

use serde::Serialize;
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    error::Error,
    hint::black_box,
    io::{BufRead, BufReader, Write},
    path::{Path, PathBuf},
    process::{Child, ChildStdin, ChildStdout, Command, Stdio},
    time::Instant,
};

type Err = Box<dyn Error>;

#[derive(Serialize)]
struct Case {
    case: &'static str,
    html: String,
    iterations: usize,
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
        expected: json!({"text":text,"entities":entities}),
    }
}

struct Worker {
    child: Child,
    input: ChildStdin,
    output: BufReader<ChildStdout>,
    identity: Value,
}

impl Worker {
    fn start(mut command: Command) -> Result<Self, Err> {
        let mut child = command
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()?;
        let input = child.stdin.take().ok_or("failed to open worker input")?;
        let mut output = BufReader::new(child.stdout.take().ok_or("failed to open worker output")?);
        let identity = Self::read(&mut output)?;
        Ok(Self {
            child,
            input,
            output,
            identity,
        })
    }

    fn read(reader: &mut BufReader<ChildStdout>) -> Result<Value, Err> {
        let mut line = String::new();
        if reader.read_line(&mut line)? == 0 {
            return Err("benchmark worker closed its output".into());
        }
        Ok(serde_json::from_str(&line)?)
    }

    fn run(&mut self, case: &Case) -> Result<Value, Err> {
        serde_json::to_writer(
            &mut self.input,
            &json!({"html":case.html,"iterations":case.iterations}),
        )?;
        writeln!(self.input)?;
        self.input.flush()?;
        Self::read(&mut self.output)
    }
}

impl Drop for Worker {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn main() -> Result<(), Err> {
    let args = std::env::args_os()
        .skip(1)
        .map(PathBuf::from)
        .collect::<Vec<_>>();
    if let [mode, library, version] = &args[..] {
        if mode == Path::new("--tdlib-worker") {
            return tdlib::worker(library, version.to_str().ok_or("invalid TDLib version")?);
        }
    }
    let (python, node, dir, out, tdlib) = match &args[..] {
        [python, node, dir, out] => (python, node, dir, out, None),
        [python, node, dir, out, library, version] => {
            (python, node, dir, out, Some((library, version)))
        }
        _ => {
            return Err(
            "Usage: goy-bench-html <python> <node> <adapter-directory> <output.json> [tdjson-library version]".into(),
        );
        }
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
        case(
            "Dense mixed status card",
            &[
                ("b", "⚡ Serveurs 🖥️ 🔐", ""),
                ("", " · ", ""),
                ("i", "2 en attente ⏳ 📦", ""),
                ("", " · ", ""),
                ("code", "🧪 test ✅", ""),
                ("", " · ", ""),
                ("a", "Ouvrir 📋", "https://example.com/jobs?id=7&tab=log"),
            ],
            1800,
            1,
        ),
    ];
    let mut workers = Vec::new();
    for (program, script, implementation) in [
        (python, "worker.py", "goygram"),
        (node, "worker.cjs", "teleproto"),
        (python, "worker.py", "telethon"),
        (node, "worker.cjs", "mtcute"),
    ] {
        let mut command = Command::new(program);
        command.arg(dir.join(script)).arg(implementation);
        workers.push(Worker::start(command)?);
    }
    if let Some((library, version)) = tdlib {
        let mut command = Command::new(std::env::current_exe()?);
        command.arg("--tdlib-worker").arg(library).arg(version);
        workers.push(Worker::start(command)?);
    }
    let rust = json!({"library":"Ferogram parsers 0.6.8","language":"Rust","provenance":{"version":"0.6.8"}});
    let identities: Vec<_> = workers
        .iter()
        .map(|worker| worker.identity.clone())
        .chain([rust])
        .collect();
    let mut attempts: BTreeMap<(usize, usize), Vec<Value>> = BTreeMap::new();
    for round in 0..15 {
        for step in 0..examples.len() {
            let case_id = (step + round * 2) % examples.len();
            let case = &examples[case_id];
            for offset in 0..identities.len() {
                let position = if round % 2 == 0 {
                    offset
                } else {
                    identities.len() - 1 - offset
                };
                let implementation = (position + round + 2 * step) % identities.len();
                let attempt = match workers.get_mut(implementation) {
                    Some(worker) => worker.run(case)?,
                    None => ferogram(case),
                };
                attempts
                    .entry((case_id, implementation))
                    .or_default()
                    .push(attempt);
            }
        }
    }
    let mut accepted = Vec::new();
    let mut mismatches = Vec::new();
    for ((case_id, implementation), batches) in attempts {
        assert_eq!(batches.len(), 15);
        let case = &examples[case_id];
        let identity = &identities[implementation];
        let group = if case_id < 2 { "plain" } else { "markup" };
        let mut row = json!({"case":case.case,"group":group,"library":identity["library"],
                              "language":identity["language"],"provenance":identity["provenance"],
                              "iterations_per_batch":case.iterations});
        let invalid: Vec<_> = batches
            .iter()
            .enumerate()
            .filter(|(_, b)| b["observed"] != case.expected)
            .collect();
        if let Some((batch, first)) = invalid.first() {
            row["reason"] = json!("different normalized output");
            row["mismatched_batches"] = json!(invalid.len());
            row["first_mismatched_batch"] = json!(batch);
            row["expected"] = case.expected.clone();
            row["observed"] = first["observed"].clone();
            mismatches.push(row);
            continue;
        }
        let times: Vec<_> = batches
            .iter()
            .map(|b| b["ns_per_call"].as_f64().unwrap())
            .collect();
        assert!(times.iter().all(|n| n.is_finite() && *n > 0.));
        let mut sorted = times.clone();
        sorted.sort_by(f64::total_cmp);
        row["samples_ns"] = json!(times);
        row["median_ns"] = json!(sorted[sorted.len() / 2]);
        accepted.push(row);
    }
    for example in &examples {
        assert!(
            accepted
                .iter()
                .filter(|r| r["case"] == example.case)
                .count()
                >= 2,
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

fn ferogram(case: &Case) -> Value {
    use ferogram_tl_types::enums::MessageEntity as E;
    let started = Instant::now();
    let mut retained = None;
    for _ in 0..case.iterations {
        retained = Some(black_box(ferogram_parsers::parse_html(black_box(
            &case.html,
        ))));
    }
    let ns = started.elapsed().as_secs_f64() * 1e9 / case.iterations as f64;
    let (text, entities) = retained.expect("a timed parse result");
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
            _ => json!({"kind":"unsupported entity"}),
        };
        actual.push(row);
    }
    actual.sort_by_key(|e| {
        (
            e["offset"].as_i64().unwrap_or(-1),
            e["length"].as_i64().unwrap_or(-1),
            e["kind"].as_str().unwrap().to_owned(),
        )
    });
    json!({"ns_per_call":ns, "observed":{"text":text,"entities":actual}})
}
