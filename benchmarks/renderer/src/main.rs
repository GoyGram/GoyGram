mod canvas;

use canvas::*;
use flate2::read::GzDecoder;
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::{self, File},
    io::Read,
    path::{Path, PathBuf},
};

type Error = Box<dyn std::error::Error>;
type Data = BTreeMap<(String, String), f64>;

fn data(dir: &Path, name: &str) -> Result<Value, Error> {
    let path = dir.join(name);
    let reader: Box<dyn Read> = if name.ends_with(".gz") {
        Box::new(GzDecoder::new(File::open(path)?))
    } else {
        Box::new(File::open(path)?)
    };
    Ok(serde_json::from_reader(reader)?)
}
fn arr(v: &Value) -> &Vec<Value> {
    v.as_array().expect("expected JSON array")
}
fn strv(v: &Value, key: &str) -> String {
    v[key]
        .as_str()
        .unwrap_or_else(|| panic!("missing string {key}"))
        .to_owned()
}
fn num(v: &Value, key: &str) -> f64 {
    v[key]
        .as_f64()
        .unwrap_or_else(|| panic!("missing number {key}"))
}
fn median(mut vals: Vec<f64>) -> f64 {
    vals.sort_by(f64::total_cmp);
    let n = vals.len();
    (vals[n / 2] + vals[(n - 1) / 2]) / 2.
}
fn grouped<K: Ord>(
    samples: &[Value],
    key: impl Fn(&Value) -> K,
    sample: impl Fn(&Value) -> f64,
) -> BTreeMap<K, f64> {
    let mut g: BTreeMap<K, Vec<f64>> = BTreeMap::new();
    for row in samples {
        g.entry(key(row)).or_default().push(sample(row));
    }
    g.into_iter().map(|(k, v)| (k, median(v))).collect()
}
fn nums(v: &Value) -> Vec<f64> {
    arr(v).iter().map(|n| n.as_f64().unwrap()).collect()
}
fn opt(n: Option<f64>) -> String {
    n.map(|x| x.to_string()).unwrap_or_default()
}
fn csv(dir: &Path, name: &str, header: &[&str]) -> Result<csv::Writer<File>, Error> {
    let mut w = csv::WriterBuilder::new()
        .terminator(csv::Terminator::Any(b'\n'))
        .from_path(dir.join(name))?;
    w.write_record(header)?;
    Ok(w)
}
fn title_label(x: &str) -> String {
    x.replace('_', " ")
}
fn bar_order(rows: impl Iterator<Item = (String, f64)>) -> Vec<(String, f64)> {
    let mut rows = rows.collect::<Vec<_>>();
    rows.sort_by(|a, b| a.1.total_cmp(&b.1));
    rows
}
fn chart(c: Canvas<'_>, out: &Path, name: &str) -> Result<(), Error> {
    c.save(&out.join(format!("{name}.png")))
}

fn legacy(f: &Fonts, root: &Path, out: &Path) -> Result<(), Error> {
    let imp = data(root, "legacy-import.json")?;
    for (name, metric, title, unit) in [
        (
            "01-cold-import",
            "latency",
            "Cold SDK imports",
            "Milliseconds",
        ),
        (
            "02-rss-memory",
            "rss_delta",
            "Memory added by imports",
            "MiB",
        ),
    ] {
        let samples = bar_order(
            arr(&imp["rows"])
                .iter()
                .filter(|r| r["metric"] == metric)
                .map(|r| (strv(r, "implementation"), num(r, "value"))),
        );
        chart(
            bars(
                f,
                title,
                "Fresh processes, median of seven runs. Lower is better.",
                &samples,
                unit,
            ),
            out,
            name,
        )?;
    }

    let crypto = data(root, "legacy-crypto.json")?;
    let rows = arr(&crypto["rows"]);
    let mut series: BTreeMap<String, BTreeMap<u64, f64>> = BTreeMap::new();
    for row in rows.iter().filter(|r| r["metric"] == "throughput") {
        let label = format!("{} / {}", strv(row, "implementation"), strv(row, "backend"));
        series
            .entry(label)
            .or_default()
            .insert(row["size_bytes"].as_u64().unwrap(), num(row, "value"));
    }
    let sizes: BTreeSet<_> = series.values().flat_map(|v| v.keys().copied()).collect();
    let x: Vec<_> = sizes.iter().map(ToString::to_string).collect();
    let ser: Vec<_> = series
        .into_iter()
        .map(|(k, m)| {
            (
                k,
                sizes
                    .iter()
                    .map(|s| *m.get(s).unwrap_or(&f64::NAN))
                    .collect(),
            )
        })
        .collect();
    chart(
        lines(
            f,
            "AES-256-IGE encryption throughput",
            "Equal output and allocated buffers. Higher is better.",
            &ser,
            &x,
            "Input bytes",
            "MB/s",
            false,
        ),
        out,
        "03-aes-ige-throughput",
    )?;
    let samples = bar_order(
        rows.iter()
            .filter(|r| r["metric"] == "batch_mean_latency")
            .map(|r| {
                (
                    format!("{} / {}", strv(r, "implementation"), strv(r, "backend")),
                    num(r, "value"),
                )
            }),
    );
    chart(
        bars(
            f,
            "AES-256-IGE encryption latency",
            "256-byte inputs, median batch means. Lower is better.",
            &samples,
            "Microseconds per call",
        ),
        out,
        "04-aes-ige-latency",
    )?;

    let codec = data(root, "legacy-codec.json")?;
    let rows = arr(&codec["rows"]);
    let codec_samples: Vec<_> = rows
        .iter()
        .filter(|r| {
            r["unit"] == "ops/s"
                && !strv(r, "case").starts_with("ige_")
                && !strv(r, "case").starts_with("gcm_")
        })
        .map(|r| {
            (
                title_label(&strv(r, "case")).replace("messages.", ""),
                num(r, "value"),
            )
        })
        .collect();
    chart(
        bars(
            f,
            "TL encoding and decoding",
            &format!(
                "GoyGram {}, pinned layer 236. Higher is better.",
                codec["environment"]["packages"]["goygram"]
                    .as_str()
                    .unwrap_or("unknown")
            ),
            &codec_samples,
            "Operations per second",
        ),
        out,
        "05-tl-codec",
    )?;
    let latency_samples: Vec<_> = rows
        .iter()
        .filter(|r| r["unit"] == "us")
        .map(|r| (strv(r, "metric"), num(r, "value")))
        .collect();
    chart(
        bars(
            f,
            "Realistic TL update: decode latency",
            "Same update with forwarded text and inline buttons. Lower is better.",
            &latency_samples,
            "Microseconds",
        ),
        out,
        "06-loads-latency",
    )?;
    let vault_samples: Vec<_> = rows
        .iter()
        .filter(|r| strv(r, "case").contains("gcm"))
        .map(|r| (title_label(&strv(r, "case")), num(r, "value")))
        .collect();
    chart(
        bars(
            f,
            "Vault AES-256-GCM throughput",
            "Authenticated encrypt and verified decrypt, 4 KiB. Higher is better.",
            &vault_samples,
            "Operations per second",
        ),
        out,
        "07-aes-gcm-vault",
    )?;
    Ok(())
}

fn workloads(f: &Fonts, root: &Path, out: &Path, write_to: &Path) -> Result<Value, Error> {
    let old = data(root, "workloads-0.8.34.json")?;
    let latest = if root.join("workloads-0.8.36.json").exists() {
        "0.8.36"
    } else {
        "0.8.35"
    };
    let new = data(root, &format!("workloads-{latest}.json"))?;
    let latest_header = format!("goygram_{latest}_ns");
    let mut samples = vec![];
    let mut w = csv(
        write_to,
        "workload-summary.csv",
        &[
            "workload",
            "goygram_0.8.34_ns",
            &latest_header,
            "speedup_equal_output",
        ],
    )?;
    for (key, before) in old.as_object().unwrap() {
        let after = &new[key];
        let matched = before["status"] == "ok"
            && after["status"] == "ok"
            && before["checksum"] == after["checksum"];
        let (a, b) = (before["median_ns"].as_f64(), after["median_ns"].as_f64());
        let speed = if matched {
            a.zip(b).map(|(a, b)| a / b)
        } else {
            None
        };
        if key.starts_with("html") {
            if let Some(s) = speed {
                samples.push((key.replace("html-", "").replace('-', " "), s));
            }
        }
        w.write_record([key.clone(), opt(a), opt(b), opt(speed)])?;
    }
    w.flush()?;
    chart(
        ratios(
            f,
            "Telegram HTML workloads",
            "Matched outputs only, including slower cases. Right of 1x is faster.",
            &samples,
        ),
        out,
        "08-html-workloads",
    )?;
    let mut counts = [0; 3];
    for (_, ratio) in samples {
        counts[if ratio > 1.05 {
            0
        } else if ratio >= 0.95 {
            1
        } else {
            2
        }] += 1;
    }
    chart(
        donut(
            f,
            "HTML case outcomes",
            "Share of fixed scenarios, not actual traffic or overall client speed.",
            counts,
        ),
        out,
        "09-html-outcomes",
    )?;
    Ok(new)
}

fn throughput(r: &Value) -> f64 {
    arr(&r["latencies_ns"]).len() as f64 * 1e9 / num(r, "elapsed_ns")
}
fn p95(r: &Value) -> f64 {
    let mut a = nums(&r["latencies_ns"]);
    a.sort_by(f64::total_cmp);
    a[((a.len() as f64 * 0.95).ceil() as usize).saturating_sub(1)] / 1e6
}
fn bot_rates(rows: &[Value], write_to: &Path, file: &str, first: bool) -> Result<Data, Error> {
    let key = |v: &Value| (strv(v, "case"), strv(v, "client"));
    let rates = grouped(rows, key, throughput);
    let q = grouped(rows, key, p95);
    let a = grouped(rows, key, |v| {
        v["first_ns"]
            .as_f64()
            .unwrap_or_else(|| v["latencies_ns"][0].as_f64().unwrap())
            / 1e6
    });
    let mut head = vec!["workload", "client", "requests_per_second", "p95_ms"];
    if first {
        head.push("first_call_ms");
    }
    let mut w = csv(write_to, file, &head)?;
    for (k, v) in &rates {
        let mut record = vec![k.0.clone(), k.1.clone(), v.to_string(), q[k].to_string()];
        if first {
            record.push(if k.0.contains("/c1/") {
                a[k].to_string()
            } else {
                "".into()
            });
        }
        w.write_record(record)?;
    }
    w.flush()?;
    Ok(rates)
}
fn bots(f: &Fonts, root: &Path, out: &Path, write_to: &Path) -> Result<(), Error> {
    let bot = data(root, "botapi.json.gz")?;
    let rows = arr(&bot);
    let rates = bot_rates(rows, write_to, "botapi-summary.csv", true)?;
    let clients: Vec<_> = rates
        .keys()
        .map(|k| k.1.clone())
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    let batches = ["1", "10", "50", "100"];
    let series: Vec<_> = clients
        .iter()
        .map(|n| {
            (
                n.clone(),
                batches
                    .iter()
                    .map(|size| {
                        rates
                            .get(&(format!("updates-{size}/c1/0ms"), n.clone()))
                            .copied()
                            .unwrap_or(f64::NAN)
                    })
                    .collect(),
            )
        })
        .collect();
    chart(
        lines(
            f,
            "Bot API: fetching batches of updates",
            "Fresh HTTP client, same payloads, including SDK response decoding.",
            &series,
            &batches.map(str::to_owned),
            "Updates per response",
            "Requests per second",
            false,
        ),
        out,
        "10-botapi-updates",
    )?;
    let mut seen = BTreeSet::new();
    let cases: Vec<_> = rows
        .iter()
        .map(|r| strv(r, "case"))
        .filter(|case| seen.insert(case.clone()))
        .collect();
    let labels: Vec<_> = cases
        .iter()
        .map(|s| s.replace("/0ms", "").replace('/', " "))
        .collect();
    let matrix: Vec<_> = clients
        .iter()
        .map(|n| {
            cases
                .iter()
                .map(|case| {
                    (rates
                        .get(&(case.clone(), n.clone()))
                        .copied()
                        .unwrap_or(f64::NAN)
                        / rates
                            .get(&(case.clone(), "GoyGram".to_owned()))
                            .copied()
                            .unwrap_or(f64::NAN))
                    .log2()
                })
                .collect()
        })
        .collect();
    chart(
        heat(
            f,
            "Bot API workload matrix",
            "Equal request and response semantics. Typed SDKs do more object conversion.",
            &clients,
            &labels,
            &matrix,
        ),
        out,
        "11-botapi-heatmap",
    )?;

    let go_label = clients.iter().find(|n| n.contains("go-telegram/bot"));
    let cohort = if let Some(go) = go_label {
        let filtered: Vec<_> = rows
            .iter()
            .filter(|r| rates.contains_key(&(strv(r, "case"), go.clone())))
            .cloned()
            .collect();
        Some(bot_rates(
            &filtered,
            write_to,
            "botapi-go-summary.csv",
            false,
        )?)
    } else if root.join("botapi-go.json.gz").exists() {
        let blob = data(root, "botapi-go.json.gz")?;
        Some(bot_rates(
            arr(&blob),
            write_to,
            "botapi-go-summary.csv",
            false,
        )?)
    } else {
        None
    };
    if let Some(go) = cohort {
        let single: BTreeSet<_> = go
            .keys()
            .filter(|k| k.0.ends_with("/c1/0ms"))
            .map(|k| k.0.clone())
            .collect();
        let clients: BTreeSet<_> = go.keys().map(|k| k.1.clone()).collect();
        let series: Vec<_> = clients
            .iter()
            .map(|n| {
                (
                    n.clone(),
                    single
                        .iter()
                        .map(|p| go.get(&(p.clone(), n.clone())).copied().unwrap_or(f64::NAN))
                        .collect(),
                )
            })
            .collect();
        let labels: Vec<_> = single
            .iter()
            .map(|s| s.split('/').next().unwrap().replace("send-", ""))
            .collect();
        chart(
            lines(
                f,
                "Bot API: Go and comparable SDKs",
                "Only operations supported by the Go SDK. Other missing timings are not interpolated.",
                &series,
                &labels,
                "Operation",
                "Requests per second",
                false,
            ),
            out,
            "16-botapi-go",
        )?;
    }
    Ok(())
}

fn mtproto(f: &Fonts, root: &Path, out: &Path, write_to: &Path) -> Result<(), Error> {
    let mt = data(root, "mtproto.json.gz")?;
    let rows = arr(&mt);
    let key = |r: &Value| {
        (
            strv(r, "profile"),
            r["delay_ms"].as_u64().unwrap(),
            strv(r, "client"),
        )
    };
    let ready = grouped(rows, key, |r| num(r, "ready_ns") / 1e6);
    let hand = grouped(rows, key, |r| num(r, "handshake_ns") / 1e6);
    let rpc = grouped(rows, key, |r| {
        (num(r, "ready_ns") - num(r, "handshake_ns")) / 1e6
    });
    let mut w = csv(
        write_to,
        "mtproto-summary.csv",
        &[
            "profile",
            "delay_ms",
            "client",
            "total_ready_ms",
            "fresh_handshake_ms",
            "operation_ms_after_handshake",
        ],
    )?;
    for (k, value) in &ready {
        w.write_record([
            k.0.clone(),
            k.1.to_string(),
            k.2.clone(),
            value.to_string(),
            hand[k].to_string(),
            rpc[k].to_string(),
        ])?;
    }
    w.flush()?;
    let names: BTreeSet<_> = ready.keys().map(|k| k.2.clone()).collect();
    let delays: BTreeSet<_> = ready
        .keys()
        .filter(|k| k.0 == "send")
        .map(|k| k.1)
        .collect();
    let labels: Vec<_> = delays.iter().map(ToString::to_string).collect();
    let series: Vec<_> = names
        .iter()
        .map(|n| {
            (
                n.clone(),
                delays
                    .iter()
                    .map(|&d| {
                        ready
                            .get(&("send".into(), d, n.clone()))
                            .copied()
                            .unwrap_or(f64::NAN)
                    })
                    .collect(),
            )
        })
        .collect();
    chart(
        lines(
            f,
            "MTProto: first message on a fresh connection",
            "TCP, RSA/Diffie–Hellman and message reply. Local schema and process startup excluded.",
            &series,
            &labels,
            "Fixture delay per response (ms)",
            "Total time to reply (ms)",
            false,
        ),
        out,
        "12-mtproto-first-send",
    )?;
    let files = bar_order(
        ready
            .iter()
            .filter(|(k, _)| k.0 == "file" && k.1 == 20)
            .map(|(k, v)| (k.2.clone(), *v)),
    );
    if !files.is_empty() {
        chart(
            bars(
                f,
                "Fresh MTProto: multipart file transfer",
                "From TCP connect to acknowledgement of every chunk. Fixed 20 ms per reply.",
                &files,
                "Milliseconds",
            ),
            out,
            "13-mtproto-file",
        )?;
    }
    let cold = bar_order(
        ready
            .iter()
            .filter(|(k, _)| k.0 == "ping" && k.1 == 0)
            .map(|(k, v)| (k.2.clone(), *v)),
    );
    chart(
        bars(
            f,
            "MTProto: fresh authorization",
            "TCP, fresh key and first verified ping/pong. Lower is better.",
            &cold,
            "Milliseconds",
        ),
        out,
        "15-mtproto-cold",
    )?;
    let series: Vec<_> = names
        .into_iter()
        .map(|name| {
            let points = ready
                .iter()
                .filter(|(k, _)| k.1 == 0 && k.2 == name)
                .map(|(k, r)| (hand[k], *r))
                .collect();
            (name, points)
        })
        .collect();
    chart(
        scatter(
            f,
            "Handshake versus total workload",
            "Different operations, 0 ms fixture delay. Each point is a median.",
            &series,
        ),
        out,
        "18-fresh-handshake-and-workload",
    )?;
    Ok(())
}

fn gcm(f: &Fonts, root: &Path, out: &Path, write_to: &Path, new: &Value) -> Result<(), Error> {
    let mut rows = vec![];
    let inputs = if root.join("gcm-cross-language.json").exists() {
        vec!["gcm-cross-language.json".to_string()]
    } else {
        ["go", "js", "rust", "py"]
            .map(|ext| format!("gcm-{ext}.json"))
            .to_vec()
    };
    for file in inputs {
        if !root.join(&file).exists() {
            continue;
        }
        let doc = data(root, &file)?;
        for r in arr(&doc["results"]) {
            let label = match r["implementation"].as_str().unwrap() {
                "go_stdlib" => "Go standard library",
                "node_crypto" => "Node crypto",
                "rust_aes_gcm" => "RustCrypto aes-gcm",
                "rust_ring" => "Rust ring",
                "python_cryptography" => "Python cryptography",
                other => other,
            };
            rows.push((
                label.to_owned(),
                strv(r, "mode"),
                strv(r, "operation"),
                r["bytes"].as_u64().unwrap(),
                median(nums(&r["ns_per_op"])),
            ));
        }
    }
    let sizes = [256_u64, 4096, 65536];
    for size in sizes {
        for op in ["encrypt", "decrypt"] {
            let case = format!("aes-gcm/{op}/{size}");
            rows.push((
                "GoyGram (Python/Rust)".into(),
                "fresh public API".into(),
                op.into(),
                size,
                num(&new[case], "median_ns"),
            ));
        }
    }
    let mut w = csv(
        write_to,
        "gcm-summary.csv",
        &[
            "implementation",
            "context",
            "operation",
            "input_bytes",
            "ns_per_call",
        ],
    )?;
    let mut series: BTreeMap<String, BTreeMap<u64, f64>> = BTreeMap::new();
    for (lib, mode, op, size, ns) in rows {
        w.write_record([
            lib.clone(),
            mode.clone(),
            op.clone(),
            size.to_string(),
            ns.to_string(),
        ])?;
        if op == "encrypt" {
            series
                .entry(format!("{lib} / {mode}"))
                .or_default()
                .insert(size, 1e3 * size as f64 / ns);
        }
    }
    w.flush()?;
    let pts: Vec<_> = series
        .into_iter()
        .map(|(label, y)| {
            (
                label,
                sizes
                    .iter()
                    .map(|k| y.get(k).copied().unwrap_or(f64::NAN))
                    .collect(),
            )
        })
        .collect();
    chart(
        lines(
            f,
            "Cross-language AES-256-GCM",
            "Allocated authenticated output. Context modes are separate. Not a Telegram SDK ranking.",
            &pts,
            &sizes.map(|n| n.to_string()),
            "Plaintext bytes",
            "Encryption MB/s (log scale)",
            true,
        ),
        out,
        "14-gcm-cross-language",
    )?;
    Ok(())
}

fn main() -> Result<(), Error> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if !(args.len() == 2 || args.len() == 3) {
        eprintln!(
            "Usage: goygram-bench-render <raw-results-dir> <png-output-dir> [csv-output-dir]"
        );
        std::process::exit(2);
    }
    let (root, out) = (PathBuf::from(&args[0]), PathBuf::from(&args[1]));
    let csv_out = args
        .get(2)
        .map(PathBuf::from)
        .unwrap_or_else(|| out.join("results"));
    fs::create_dir_all(&out)?;
    fs::create_dir_all(&csv_out)?;
    let fonts = Fonts::load()?;
    legacy(&fonts, &root, &out)?;
    let new = workloads(&fonts, &root, &out, &csv_out)?;
    bots(&fonts, &root, &out, &csv_out)?;
    mtproto(&fonts, &root, &out, &csv_out)?;
    gcm(&fonts, &root, &out, &csv_out, &new)?;
    comparisons(
        &fonts,
        &root,
        &out,
        &csv_out,
        "tl-comparison",
        "Cross-language TL codec",
        "Verified equal outputs, allocated results. Lower latency is better.",
        "Telegram TL workload",
        "19-tl-cross-language",
    )?;
    comparisons(
        &fonts,
        &root,
        &out,
        &csv_out,
        "html-comparison",
        "Cross-language HTML parsing",
        "Verified equal outputs. Lower latency is better.",
        "Telegram HTML workload",
        "21-html-cross-language",
    )?;
    full_ige(&fonts, &root, &out)?;
    Ok(())
}

fn comparisons(
    f: &Fonts,
    root: &Path,
    out: &Path,
    write_to: &Path,
    file: &str,
    title: &str,
    subtitle: &str,
    workload: &str,
    chart_name: &str,
) -> Result<(), Error> {
    let input = format!("{file}.json");
    if !root.join(&input).exists() {
        return Ok(());
    }
    let doc = data(root, &input)?;
    let mut cases = vec![];
    let mut seen = BTreeSet::new();
    let mut sets: BTreeMap<String, BTreeMap<String, f64>> = BTreeMap::new();
    let mut w = csv(
        write_to,
        &format!("{file}-summary.csv"),
        &["case", "library", "language", "median_ns"],
    )?;
    for row in arr(&doc) {
        let name = strv(row, "library");
        let case = strv(row, "case");
        let language = strv(row, "language");
        let ns = num(row, "median_ns");
        assert!(ns.is_finite() && ns > 0.);
        if seen.insert(case.clone()) {
            cases.push(case.clone());
        }
        w.write_record([case.clone(), name.clone(), language.clone(), ns.to_string()])?;
        let previous = sets
            .entry(format!("{name} ({language})"))
            .or_default()
            .insert(case, ns);
        assert!(previous.is_none(), "duplicate library and case");
    }
    w.flush()?;
    let pts: Vec<_> = sets
        .into_iter()
        .map(|(k, m)| {
            (
                k,
                cases
                    .iter()
                    .map(|case| m.get(case).copied().unwrap_or(f64::NAN))
                    .collect(),
            )
        })
        .collect();
    chart(
        lines(
            f,
            title,
            subtitle,
            &pts,
            &cases,
            workload,
            "Nanoseconds per operation (log scale)",
            true,
        ),
        out,
        chart_name,
    )?;
    Ok(())
}

fn full_ige(f: &Fonts, root: &Path, out: &Path) -> Result<(), Error> {
    if !root.join("ige-matrix.json").exists() {
        return Ok(());
    }
    let doc = data(root, "ige-matrix.json")?;
    let rows = arr(&doc);
    for (operation, name) in [
        ("encrypt", "20-aes-ige-encrypt-matrix"),
        ("decrypt", "22-aes-ige-decrypt-matrix"),
    ] {
        let mut values: BTreeMap<String, BTreeMap<u64, f64>> = BTreeMap::new();
        let mut checks = BTreeMap::new();
        for row in rows.iter().filter(|r| r["operation"] == operation) {
            let lib = strv(row, "implementation");
            if lib.contains("C++") {
                continue;
            }
            let size = row["bytes"].as_u64().unwrap();
            let ns = num(row, "median_ns");
            let hash = strv(row, "ciphertext_sha256");
            if let Some(old) = checks.insert(size, hash.clone()) {
                assert_eq!(old, hash, "fixture mismatch for {size} bytes");
            }
            assert!(ns.is_finite() && ns > 0.);
            values
                .entry(lib)
                .or_default()
                .insert(size, 1e3 * size as f64 / ns);
        }
        let sizes: BTreeSet<_> = checks.keys().copied().collect();
        let series: Vec<_> = values
            .into_iter()
            .map(|(name, by_size)| {
                (
                    name,
                    sizes
                        .iter()
                        .map(|i| by_size.get(i).copied().unwrap_or(f64::NAN))
                        .collect(),
                )
            })
            .collect();
        let labels: Vec<_> = sizes.into_iter().map(|n| n.to_string()).collect();
        chart(
            lines(
                f,
                &format!("AES-256-IGE {operation}: full backend matrix"),
                "Equal ciphertext verified across backends. Higher throughput is better.",
                &series,
                &labels,
                "Input bytes",
                "Throughput (MB/s, log scale)",
                true,
            ),
            out,
            name,
        )?;
    }
    Ok(())
}
