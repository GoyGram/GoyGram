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
fn one_goygram(rows: &[Value], field: &str) -> Result<(), Error> {
    let labels: BTreeSet<_> = rows
        .iter()
        .filter_map(|r| r[field].as_str())
        .filter(|label| label.to_ascii_lowercase().starts_with("goygram"))
        .collect();
    if labels.len() != 1 {
        return Err(format!(
            "public comparison must contain exactly one GoyGram label: {labels:?}"
        )
        .into());
    }
    Ok(())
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
fn csv(dir: &Path, name: &str, header: &[&str]) -> Result<csv::Writer<File>, Error> {
    let mut w = csv::WriterBuilder::new()
        .terminator(csv::Terminator::Any(b'\n'))
        .from_path(dir.join(name))?;
    w.write_record(header)?;
    Ok(w)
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

    Ok(())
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
    if root.join("botapi-v0.8.37.json.gz").exists() {
        let input = data(root, "botapi-v0.8.37.json.gz")?;
        let rows = arr(&input);
        one_goygram(rows, "client")?;
        let rates = bot_rates(rows, write_to, "botapi-v0.8.37-summary.csv", true)?;
        for (case, title, name) in [
            (
                "get-me/c1/0ms",
                "Bot API: getMe throughput",
                "32-botapi-getme",
            ),
            (
                "send-ascii/c1/0ms",
                "Bot API: sendMessage throughput",
                "33-botapi-send",
            ),
        ] {
            let samples = bar_order(
                rates
                    .iter()
                    .filter(|((k, _), _)| k == case)
                    .map(|((_, client), value)| (client.clone(), *value)),
            );
            chart(
                bars(
                    f,
                    title,
                    "One worker on loopback. Higher median is better.",
                    &samples,
                    "Requests per second",
                ),
                out,
                name,
            )?;
        }
    }
    if root.join("botapi-getme-release.json.gz").exists() {
        let release = data(root, "botapi-getme-release.json.gz")?;
        let rows = arr(&release);
        one_goygram(rows, "client")?;
        let rates = bot_rates(rows, write_to, "botapi-getme-release-summary.csv", true)?;
        let bars_data = bar_order(
            rates
                .iter()
                .map(|((_, name), value)| (name.clone(), *value)),
        );
        chart(
            bars(
                f,
                "Bot API: getMe requests per second",
                "One worker on loopback, no added delay. Median throughput; higher is better.",
                &bars_data,
                "Requests per second",
            ),
            out,
            "23-botapi-getme-release",
        )?;
    }
    if root.join("botapi-updates50-archive.json.gz").exists() {
        let release = data(root, "botapi-updates50-archive.json.gz")?;
        let rows = arr(&release);
        one_goygram(rows, "client")?;
        let rates = bot_rates(rows, write_to, "botapi-updates50-archive-summary.csv", true)?;
        let cases: BTreeSet<_> = rates.keys().map(|(case, _)| case).collect();
        let clients: BTreeSet<_> = rates.keys().map(|(_, client)| client).collect();
        let labels: Vec<_> = cases
            .iter()
            .map(|case| case.replace("updates-50/", ""))
            .collect();
        let series: Vec<_> = clients
            .into_iter()
            .map(|client| {
                (
                    client.clone(),
                    cases
                        .iter()
                        .map(|case| {
                            rates
                                .get(&((*case).clone(), client.clone()))
                                .copied()
                                .unwrap_or(f64::NAN)
                        })
                        .collect(),
                )
            })
            .collect();
        let title = "Bot API: fetching 50 updates per response";
        let figure = if cases.len() == 1 {
            let pairs = bar_order(
                rates
                    .iter()
                    .map(|((_, client), rate)| (client.clone(), *rate)),
            );
            bars(
                f,
                title,
                &format!(
                    "{}; includes SDK decoding. Median throughput; higher is better.",
                    labels[0]
                ),
                &pairs,
                "Requests per second",
            )
        } else {
            lines(
                f,
                title,
                "Same returned updates, including SDK decoding. Median throughput; higher is better.",
                &series,
                &labels,
                "Workers and fixture delay",
                "Requests per second",
                false,
            )
        };
        chart(figure, out, "26-botapi-updates50-archive")?;
    }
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
    let peers: Vec<_> = clients
        .iter()
        .filter(|n| !n.starts_with("GoyGram"))
        .cloned()
        .collect();
    let matrix: Vec<_> = peers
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
            "Peer throughput relative to GoyGram. Typed SDKs do more object conversion.",
            &peers,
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
    if root.join("mtproto-assembly-live.json.gz").exists() {
        let sample = data(root, "mtproto-assembly-live.json.gz")?;
        let rows = arr(&sample)
            .iter()
            .filter(|r| r["delay_ms"] == 0 && r["profile"] == "send")
            .cloned()
            .collect::<Vec<_>>();
        one_goygram(&rows, "client")?;
        for (field, title, name) in [
            (
                "ready_ns",
                "Fresh MTProto: connection to first send",
                "30-mtproto-assembly-wire",
            ),
            (
                "process_wall_ns",
                "Fresh MTProto: process launch to exit",
                "31-mtproto-assembly-launch",
            ),
        ] {
            let time = grouped(&rows, |r| strv(r, "client"), |r| num(r, field) / 1e6);
            let samples = bar_order(time.into_iter());
            chart(
                bars(
                    f,
                    title,
                    "Same verified first send; new key on each attempt. No added reply delay.",
                    &samples,
                    "Median milliseconds; lower is better",
                ),
                out,
                name,
            )?;
        }
    }
    if root.join("mtproto-launch-lazy.json.gz").exists() {
        let current = data(root, "mtproto-launch-lazy.json.gz")?;
        let rows = arr(&current);
        one_goygram(rows, "client")?;
        let medians = grouped(
            rows,
            |r| (strv(r, "profile"), strv(r, "client")),
            |r| num(r, "process_wall_ns") / 1e6,
        );
        let first_send = bar_order(
            medians
                .into_iter()
                .filter(|((profile, _), _)| profile == "send")
                .map(|((_, client), ms)| (client, ms)),
        );
        chart(
            bars(
                f,
                "MTProto: full launch through the first send",
                "Fresh installed process, local schema, encrypted reply and exit. No network downloads.",
                &first_send,
                "Median milliseconds; lower is better",
            ),
            out,
            "27-mtproto-full-launch",
        )?;
    }

    let mt = data(
        root,
        if root.join("mtproto-release.json.gz").exists() {
            "mtproto-release.json.gz"
        } else {
            "mtproto.json.gz"
        },
    )?;
    let rows = arr(&mt);
    one_goygram(rows, "client")?;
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
    let file_delay = if ready.keys().any(|k| k.0 == "file" && k.1 == 20) {
        20
    } else {
        0
    };
    let files = bar_order(
        ready
            .iter()
            .filter(|(k, _)| k.0 == "file" && k.1 == file_delay)
            .map(|(k, v)| (k.2.clone(), *v)),
    );
    if !files.is_empty() {
        chart(
            bars(
                f,
                "Fresh MTProto: multipart file transfer",
                &format!(
                    "From TCP connect to acknowledgement of every chunk. {file_delay} ms delay per reply."
                ),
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
            "Each point is an operation median at 0 ms delay. Compare peers within a cohort.",
            &series,
        ),
        out,
        "18-fresh-handshake-and-workload",
    )?;
    Ok(())
}

fn gcm(f: &Fonts, root: &Path, out: &Path, write_to: &Path, new: &Value) -> Result<(), Error> {
    let mut rows = vec![];
    let (inputs, include_release_api) = if root.join("gcm-release.json").exists() {
        (vec!["gcm-release.json".to_string()], true)
    } else if root.join("gcm-cross-language.json").exists() {
        (vec!["gcm-cross-language.json".to_string()], false)
    } else {
        (
            ["go", "js", "rust", "py"]
                .map(|ext| format!("gcm-{ext}.json"))
                .to_vec(),
            false,
        )
    };
    for file in inputs {
        if !root.join(&file).exists() {
            continue;
        }
        let doc = data(root, &file)?;
        let data_rows = arr(&doc["results"]);
        if include_release_api {
            one_goygram(data_rows, "implementation")?;
        }
        for r in data_rows {
            let label = match r["implementation"].as_str().unwrap() {
                "go_std" | "go_stdlib" => "Go standard library",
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
    let sizes: BTreeSet<_> = rows.iter().map(|row| row.3).collect();
    if !include_release_api {
        for &size in &sizes {
            for op in ["encrypt", "decrypt"] {
                let case = format!("aes-gcm/{op}/{size}");
                if let Some(ns) = new[case]["median_ns"].as_f64() {
                    rows.push((
                        "GoyGram (Python/Rust)".into(),
                        "fresh".into(),
                        op.into(),
                        size,
                        ns,
                    ));
                }
            }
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
    let mut contexts: BTreeMap<String, BTreeMap<String, BTreeMap<u64, f64>>> = BTreeMap::new();
    for (lib, mode, op, size, ns) in rows {
        w.write_record([
            lib.clone(),
            mode.clone(),
            op.clone(),
            size.to_string(),
            ns.to_string(),
        ])?;
        if op == "encrypt" {
            contexts
                .entry(mode)
                .or_default()
                .entry(lib)
                .or_default()
                .insert(size, 1e3 * size as f64 / ns);
        }
    }
    w.flush()?;
    let labels: Vec<_> = sizes.iter().map(ToString::to_string).collect();
    for (mode, name, subtitle) in [
        (
            "fresh",
            "14-gcm-cross-language",
            "Allocated authenticated output; initializes a new cipher context per call.",
        ),
        (
            "reused",
            "24-gcm-reused-context",
            "Allocated authenticated output; cipher setup is outside the measurement.",
        ),
    ] {
        let Some(series) = contexts.remove(mode) else {
            continue;
        };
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
                &format!("AES-256-GCM: {mode} cipher context"),
                subtitle,
                &pts,
                &labels,
                "Plaintext bytes",
                "Encryption MB/s (log scale)",
                true,
            ),
            out,
            name,
        )?;
    }
    Ok(())
}

fn release_2(f: &Fonts, root: &Path, out: &Path) -> Result<(), Error> {
    let specs = [
        (
            "mtproto-2.0.0.json.gz",
            "send",
            "profile",
            "client",
            "ready_ns",
            1e6,
            "34-v2-first-send",
            "MTProto: first send on a fresh connection",
            "Verified send, fresh authorization, 20 ms added per reply.",
            "Median milliseconds",
        ),
        (
            "established-2.0.0.json.gz",
            "get-state/c48/20ms",
            "case",
            "client",
            "elapsed_ns",
            1e6,
            "35-v2-established",
            "MTProto: 96 RPCs, up to 48 in flight",
            "One freshly authenticated connection, 20 ms added per reply.",
            "Median batch milliseconds",
        ),
        (
            "botapi-2.0.0.json.gz",
            "send-ascii/c1/0ms",
            "case",
            "client",
            "elapsed_ns",
            1e6,
            "36-v2-bot-api",
            "Bot API: sendMessage (ASCII)",
            "Verified requests from each fresh worker, one at a time.",
            "Median batch milliseconds",
        ),
        (
            "html-2.0.0.json",
            "Dense mixed status card",
            "case",
            "library",
            "median_ns",
            1e3,
            "37-v2-html",
            "HTML: dense Telegram markup",
            "Only matching text and UTF-16 entities; TDLib uses tdjson.",
            "Median microseconds",
        ),
    ];
    for (file, case, case_key, client_key, value_key, scale, name, title, subtitle, unit) in specs {
        if !root.join(file).exists() {
            continue;
        }
        let values = data(root, file)?;
        let rows: Vec<Value> = arr(&values)
            .iter()
            .filter(|row| row[case_key] == case && (case_key != "profile" || row["delay_ms"] == 20))
            .cloned()
            .collect();
        if rows.len() < 2 {
            return Err(format!("missing release benchmark data for {case}").into());
        }
        one_goygram(&rows, client_key)?;
        let medians = grouped(
            &rows,
            |row| strv(row, client_key),
            |row| num(row, value_key) / scale,
        );
        let points = bar_order(medians.into_iter());
        chart(bars(f, title, subtitle, &points, unit), out, name)?;
    }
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
    release_2(&fonts, &root, &out)?;
    if !root.join("legacy-import.json").exists() {
        return Ok(());
    }
    legacy(&fonts, &root, &out)?;
    let new = if root.join("gcm-release.json").exists() {
        Value::Null
    } else {
        data(&root, "workloads-0.8.36.json")?
    };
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
    let plot: [(&str, &str, &str, Option<bool>); 2] = if file == "html-comparison" {
        [
            (
                chart_name,
                "HTML markup: equivalent entity parsing",
                "Actual tags and entities only; incompatible outputs are omitted.",
                Some(false),
            ),
            (
                "25-html-plain-text",
                "Plain text: entity-free input",
                "No tags to parse. This panel measures the plain-text shortcut.",
                Some(true),
            ),
        ]
    } else {
        [(chart_name, title, subtitle, None), ("", "", "", None)]
    };
    for (figure, heading, note, plain) in plot.into_iter().filter(|x| !x.0.is_empty()) {
        let subset: Vec<_> = cases
            .iter()
            .filter(|case| plain.is_none_or(|plain| case.starts_with("Plain ") == plain))
            .collect();
        if subset.is_empty() {
            continue;
        }
        let labels: Vec<_> = subset
            .iter()
            .map(|case| match case.as_str() {
                "Dense mixed status card" => "Dense card".to_owned(),
                "URL with entities" => "Escaped URL".to_owned(),
                _ => (*case).clone(),
            })
            .collect();
        let pts: Vec<_> = sets
            .iter()
            .map(|(k, m)| {
                (
                    k.clone(),
                    subset
                        .iter()
                        .map(|case| m.get(*case).copied().unwrap_or(f64::NAN))
                        .collect(),
                )
            })
            .collect();
        chart(
            lines(
                f,
                heading,
                note,
                &pts,
                &labels,
                workload,
                "Nanoseconds per operation (log scale)",
                true,
            ),
            out,
            figure,
        )?;
    }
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

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn public_cohort_refuses_self_comparisons() {
        let one = json!([
            {"client":"GoyGram (archive)"},
            {"client":"GoyGram (archive)"},
            {"client":"External SDK"}
        ]);
        let compared_versions = json!([
            {"client":"GoyGram (archive)"},
            {"client":"goygram archived release"},
            {"client":"External SDK"}
        ]);
        assert!(one_goygram(arr(&one), "client").is_ok());
        assert!(one_goygram(arr(&compared_versions), "client").is_err());
    }
}
