use serde::Deserialize;
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    fmt::Write,
    fs,
    path::Path,
    process::Command,
};

type Error = Box<dyn std::error::Error>;

#[derive(Deserialize)]
struct Report {
    inventory: Vec<String>,
    comparisons: Vec<Cohort>,
    gaps: Vec<Gap>,
}

#[derive(Deserialize)]
struct Cohort {
    area: String,
    raw: String,
    candidate: String,
    opponent: String,
    name: String,
    kind: String,
    #[serde(default)]
    cases: BTreeSet<String>,
}

#[derive(Deserialize)]
struct Gap {
    area: String,
    selector: String,
    reason: String,
}

#[derive(Deserialize)]
struct Batch {
    group: String,
    case: String,
    repeat: usize,
    iterations: u64,
    measurement: Measurement,
}

#[derive(Deserialize)]
struct Measurement {
    elapsed_ns: u64,
    operations: u64,
    #[serde(default)]
    metrics: BTreeMap<String, Value>,
}

#[derive(Debug)]
struct Pair {
    count: usize,
    expected: usize,
    goy_microseconds: f64,
    peer_microseconds: f64,
    speed_ratio: f64,
    goy_mib: Option<f64>,
    peer_mib: Option<f64>,
}

fn read<T: serde::de::DeserializeOwned>(path: &str) -> Result<T, Error> {
    let bytes = if path.ends_with(".gz") {
        let out = Command::new("gzip").args(["-cd", "--", path]).output()?;
        if !out.status.success() {
            return Err(format!("cannot decompress {path}").into());
        }
        out.stdout
    } else {
        fs::read(path)?
    };
    Ok(serde_json::from_slice(&bytes)?)
}

fn median(mut values: Vec<f64>) -> f64 {
    values.sort_by(f64::total_cmp);
    let len = values.len();
    (values[(len - 1) / 2] + values[len / 2]) / 2.
}

fn check(left: &Batch, right: &Batch) -> Result<(), Error> {
    let a = &left.measurement;
    let b = &right.measurement;
    if left.iterations == 0
        || left.iterations != right.iterations
        || a.operations == 0
        || a.operations != b.operations
        || a.elapsed_ns == 0
        || b.elapsed_ns == 0
    {
        return Err(format!("unequal iteration count or invalid sample in {}", left.case).into());
    }
    for key in [
        "verified_bytes",
        "verified_rpcs",
        "verified_frames",
        "request_bytes",
        "response_bytes",
        "configured_window_per_link",
        "connection_count",
        "fixture_reply_delay_ms",
        "sent_rtp_packets",
    ] {
        let x = a.metrics.get(key).and_then(Value::as_u64);
        let y = b.metrics.get(key).and_then(Value::as_u64);
        if x.is_some() && y.is_some() && x != y || (key == "verified_bytes" && x != y) {
            return Err(format!("unequal {key} in {}", left.case).into());
        }
    }
    Ok(())
}

fn summarize<'a>(
    a: &BTreeMap<usize, &'a Batch>,
    b: &BTreeMap<usize, &'a Batch>,
) -> Result<Pair, Error> {
    let matched: Vec<_> = a
        .iter()
        .filter_map(|(i, left)| b.get(i).map(|right| (*left, *right)))
        .collect();
    if matched.is_empty() {
        return Err("no matching repeat indices".into());
    }
    let expected = a.len().max(b.len());
    let elapsed =
        |r: &Batch| r.measurement.elapsed_ns as f64 / (1000. * r.measurement.operations as f64);
    let payload = |r: &Batch| {
        let bytes = r.measurement.metrics.get("verified_bytes")?.as_u64()?;
        Some(bytes as f64 * 1e9 / (1_048_576. * r.measurement.elapsed_ns as f64))
    };
    let mut scores = Vec::new();
    let mut first_mib = Vec::new();
    let mut second_mib = Vec::new();
    for (left, right) in &matched {
        check(left, right)?;
        scores.push(elapsed(right) / elapsed(left));
        if let (Some(first), Some(second)) = (payload(left), payload(right)) {
            first_mib.push(first);
            second_mib.push(second);
        }
    }
    Ok(Pair {
        count: matched.len(),
        expected,
        goy_microseconds: median(matched.iter().map(|(r, _)| elapsed(r)).collect()),
        peer_microseconds: median(matched.iter().map(|(_, r)| elapsed(r)).collect()),
        speed_ratio: median(scores),
        goy_mib: (!first_mib.is_empty()).then(|| median(first_mib)),
        peer_mib: (!second_mib.is_empty()).then(|| median(second_mib)),
    })
}

fn load_cohort(c: &Cohort) -> Result<BTreeMap<String, Pair>, Error> {
    let rows: Vec<Batch> = read(&c.raw)?;
    let mut a = BTreeMap::<String, BTreeMap<usize, &Batch>>::new();
    let mut b = a.clone();
    for row in &rows {
        if !c.cases.is_empty() && !c.cases.contains(&row.case) {
            continue;
        }
        let dst = if row.group == c.candidate {
            &mut a
        } else if row.group == c.opponent {
            &mut b
        } else {
            continue;
        };
        if dst
            .entry(row.case.clone())
            .or_default()
            .insert(row.repeat, row)
            .is_some()
        {
            return Err(format!("duplicate sample for {}", row.case).into());
        }
    }
    if b.is_empty() {
        return Err(format!("missing peer samples: {}", c.name).into());
    }
    let overlap: Vec<_> = b
        .iter()
        .filter_map(|(case, peer)| a.get(case).map(|goy| (case, goy, peer)))
        .collect();
    if overlap.is_empty() {
        return Err(format!("no matching cases: {}", c.name).into());
    }
    overlap
        .into_iter()
        .map(|(case, goy, peer)| Ok((case.clone(), summarize(goy, peer)?)))
        .collect()
}

fn escape(s: &str) -> String {
    s.replace('|', "&#124;").replace(['\n', '\r'], " ")
}

fn svg_escape(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
}

fn chart(
    target: &Path,
    comparisons: &BTreeMap<(String, String), Vec<(&Cohort, Pair)>>,
) -> Result<bool, Error> {
    let selected = [
        ("native-network", "tcp-echo-1m-c1"),
        ("native-network", "tcp-echo-64k-c32"),
        ("encrypted-mtproto", "fresh-ping/c1/20ms"),
        ("encrypted-mtproto", "state-burst/c8/0ms"),
        ("encrypted-mtproto", "state-burst/c48/20ms"),
        ("encrypted-mtproto", "charged-download-disk/c8/20ms"),
        ("calls", "call-p2p-opus-251b"),
        ("calls", "call-ivf-vp9-container"),
        ("call-delivery", "call-p2p-duplex-mixed-delivery"),
        ("secret-chats", "secret-establish"),
        ("secret-chats", "secret-order-gap-recovery"),
        ("secret-chats", "secret-file-disk-11534349b"),
        ("secret-chats", "secret-text-4096b"),
    ];
    let rows: Vec<_> = selected
        .into_iter()
        .flat_map(|(area, case)| {
            comparisons
                .get(&(area.into(), case.into()))
                .into_iter()
                .flatten()
                .filter(|(peer, pair)| {
                    pair.count == pair.expected && matches!(peer.kind.as_str(), "SDK" | "Reference")
                })
                .map(move |(peer, pair)| (case, peer.name.as_str(), pair.speed_ratio))
        })
        .collect();
    if rows.is_empty() {
        return Ok(false);
    }
    let extent = rows
        .iter()
        .map(|(_, _, ratio)| ratio.log2().abs())
        .fold(1., f64::max);
    let height = 115 + rows.len() * 32;
    let mid = 958.;
    let mut svg = format!(
        r##"<svg xmlns="http://www.w3.org/2000/svg" width="1370" height="{height}" viewBox="0 0 1370 {height}" role="img" aria-label="Peer runtime compared with GoyGram in selected paired workloads"><rect width="100%" height="100%" fill="#fff"/><style>text{{font-family:DejaVu Sans,sans-serif;fill:#181818}}</style>"##,
    );
    svg.push_str(r#"<text x="30" y="46" font-size="26" font-weight="bold">Selected paired workloads</text><text x="30" y="74" font-size="15">Paired time ratio, log scale. Left: peer faster. Right: GoyGram faster. Labels show the actual ratio.</text>"#);
    write!(
        svg,
        r##"<line x1="{mid}" y1="92" x2="{mid}" y2="{}" stroke="#555"/>"##,
        height - 19
    )?;
    for (i, (case, peer, ratio)) in rows.into_iter().enumerate() {
        let y = 93 + i * 32;
        let width = ratio.log2().abs() / extent * 237.;
        let left = if ratio < 1. { mid - width } else { mid };
        let fill = if ratio < 1. { "#8e8e8e" } else { "#262626" };
        write!(
            svg,
            r#"<text x="30" y="{}" font-size="14">{} / {}</text><rect x="{left:.1}" y="{}" height="15" width="{width:.1}" fill="{fill}"/><text x="1220" y="{}" font-size="14">{ratio:.3}×</text>"#,
            y + 14,
            svg_escape(case),
            svg_escape(peer),
            y,
            y + 14
        )?;
    }
    svg.push_str("</svg>\n");
    fs::write(target.with_file_name("comparison.svg"), svg)?;
    Ok(true)
}

fn main() -> Result<(), Error> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let [manifest, target] = args.as_slice() else {
        return Err("usage: compare MANIFEST.json OUTPUT.md".into());
    };
    let report: Report = serde_json::from_slice(&fs::read(manifest)?)?;
    let mut all = BTreeSet::new();
    for file in &report.inventory {
        let data: Vec<Batch> = read(file)?;
        all.extend(data.into_iter().map(|row| (row.group, row.case)));
    }
    if all.len() != 129 {
        return Err(format!("expected the original 129 cases, got {}", all.len()).into());
    }
    let mut comparisons = BTreeMap::<(String, String), Vec<(&Cohort, Pair)>>::new();
    for cohort in &report.comparisons {
        if !matches!(
            cohort.kind.as_str(),
            "SDK" | "Reference" | "Workflow" | "Diagnostic"
        ) {
            return Err(format!("unsupported comparison group: {}", cohort.kind).into());
        }
        for (case, pair) in load_cohort(cohort)? {
            let key = (cohort.area.clone(), case);
            if !all.contains(&key) {
                return Err(format!("comparison has an unknown original case: {key:?}").into());
            }
            comparisons.entry(key).or_default().push((cohort, pair));
        }
    }
    let mut coverage = BTreeMap::<&str, usize>::new();
    for peers in comparisons.values() {
        let kind = ["SDK", "Workflow", "Reference", "Diagnostic"]
            .into_iter()
            .find(|kind| peers.iter().any(|(c, _)| c.kind == *kind))
            .ok_or("missing scope")?;
        *coverage.entry(kind).or_default() += 1;
    }
    let uncovered = all.len() - comparisons.len();
    let mut out = format!(
        "# GoyGram 2.0.0: peer comparison for all 129 cases\n\n**{}** SDK matches, **{}** broader workflow comparisons, **{}** independent references, **{}** diagnostics only, and **{uncovered}** without a numerical peer. Original solo measurements are not reused as a candidate in a paired comparison.\n\nRows use newly executed samples. Times are median microseconds per verified operation; throughput is median MiB/s when both workloads verify equal byte counts. For equivalent complete pairs the factor is median peer time divided by candidate time; above 1 favors GoyGram in this workload. Incomplete pairs display matching-repeat medians, but no factor. Broader workflows and diagnostics show their observations without claiming equal work. These are descriptive results, not a significance claim.\n\n",
        coverage.get("SDK").unwrap_or(&0),
        coverage.get("Workflow").unwrap_or(&0),
        coverage.get("Reference").unwrap_or(&0),
        coverage.get("Diagnostic").unwrap_or(&0)
    );
    if chart(Path::new(target), &comparisons)? {
        out.push_str("![Selected paired workload ratios](comparison.svg)\n");
    }
    let mut area = String::new();
    let rate = |x: Option<f64>| x.map_or_else(|| "—".into(), |x| format!("{x:.2}"));
    for (group, case) in all {
        if area != group {
            area = group.clone();
            writeln!(out, "\n## {}\n", escape(&area))?;
            out.push_str("| Case | Peer / scope | Pairs | GoyGram µs/op | Peer µs/op | Paired factor | GoyGram MiB/s | Peer MiB/s |\n| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |\n");
        }
        match comparisons.get(&(group.clone(), case.clone())) {
            Some(multiple) => {
                for (c, b) in multiple {
                    writeln!(
                        out,
                        "| {} | {} ({}) | {}/{} | {:.2} | {:.2} | {} | {} | {} |",
                        escape(&case),
                        escape(&c.name),
                        c.kind,
                        b.count,
                        b.expected,
                        b.goy_microseconds,
                        b.peer_microseconds,
                        if b.count == b.expected && matches!(c.kind.as_str(), "SDK" | "Reference") {
                            format!("{:.3}×", b.speed_ratio)
                        } else {
                            "—".into()
                        },
                        rate(b.goy_mib),
                        rate(b.peer_mib)
                    )?;
                }
            }
            None => {
                let reason = report
                    .gaps
                    .iter()
                    .find(|r| {
                        r.area == group
                            && (case == r.selector
                                || r.selector
                                    .strip_suffix('*')
                                    .is_some_and(|p| case.starts_with(p)))
                    })
                    .ok_or_else(|| format!("missing reason for {group}/{case}"))?;
                writeln!(
                    out,
                    "| {} | Not compared: {} | — | — | — | — | — | — |",
                    escape(&case),
                    escape(&reason.reason)
                )?;
            }
        }
    }
    fs::write(Path::new(target), out)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn row(elapsed_ns: u64, operations: u64, bytes: u64) -> Batch {
        Batch {
            group: "test".into(),
            case: "work".into(),
            repeat: 0,
            iterations: 2,
            measurement: Measurement {
                elapsed_ns,
                operations,
                metrics: BTreeMap::from([("verified_bytes".into(), Value::from(bytes))]),
            },
        }
    }
    #[test]
    fn compares_repeated_sample_units_and_declines_different_payloads() {
        let a = row(2000, 2, 64);
        let b = row(3000, 2, 64);
        let good = summarize(&BTreeMap::from([(0, &a)]), &BTreeMap::from([(0, &b)])).unwrap();
        assert_eq!(good.speed_ratio, 1.5);
        assert!(check(&a, &row(3000, 2, 63)).is_err());
        assert!(summarize(&BTreeMap::from([(0, &a)]), &BTreeMap::from([(1, &b)])).is_err());
    }
}
