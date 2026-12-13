use crate::{Error, Failure, Record, write};
use std::{collections::BTreeMap, fmt::Write, path::Path};

struct Row<'a> {
    group: &'a str,
    name: &'a str,
    count: usize,
    ms: f64,
    op_us: f64,
    op_p95_us: Option<f64>,
    rate: f64,
    throughput: Option<f64>,
    metrics: BTreeMap<&'a str, f64>,
}

fn median(mut values: Vec<f64>) -> f64 {
    values.sort_by(f64::total_cmp);
    let len = values.len();
    (values[(len - 1) / 2] + values[len / 2]) / 2.
}

fn p95(mut values: Vec<f64>) -> Option<f64> {
    if values.len() < 15 {
        return None;
    }
    values.sort_by(f64::total_cmp);
    Some(values[(values.len() * 95).div_ceil(100) - 1])
}

fn collect<'a>(records: &'a [Record]) -> Vec<Row<'a>> {
    let mut groups: BTreeMap<(&str, &str), Vec<&Record>> = BTreeMap::new();
    for row in records {
        groups.entry((&row.group, &row.case)).or_default().push(row);
    }
    groups
        .into_iter()
        .map(|((group, name), batches)| {
            let map = |f: fn(&Record) -> f64| batches.iter().map(|row| f(row)).collect();
            let op_time = map(|r| {
                r.measurement.elapsed_ns as f64 / (1000. * r.measurement.operations as f64)
            });
            let present = batches[0].measurement.metrics.keys();
            let metrics = present
                .map(|key| {
                    (
                        key.as_str(),
                        median(
                            batches
                                .iter()
                                .map(|row| row.measurement.metrics[key].as_f64().unwrap())
                                .collect(),
                        ),
                    )
                })
                .collect();
            let bandwidth: Vec<_> = batches
                .iter()
                .filter_map(|row| {
                    let bytes = row.measurement.metrics.get("verified_bytes")?.as_u64()?;
                    Some((bytes as f64 / 1_048_576.) / (row.measurement.elapsed_ns as f64 / 1e9))
                })
                .collect();
            Row {
                group,
                name,
                count: batches.len(),
                ms: median(map(|r| r.measurement.elapsed_ns as f64 / 1e6)),
                op_p95_us: p95(op_time.clone()),
                op_us: median(op_time),
                rate: median(map(|r| {
                    r.measurement.operations as f64 * 1e9 / r.measurement.elapsed_ns as f64
                })),
                throughput: (!bandwidth.is_empty()).then(|| median(bandwidth)),
                metrics,
            }
        })
        .collect()
}

fn axis_label(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}

fn chart(
    output: &Path,
    group: &str,
    kind: &str,
    title: &str,
    unit: &str,
    rows: &[(String, f64)],
) -> Result<(), Error> {
    if rows.is_empty() {
        return Ok(());
    }
    let top = rows.iter().map(|(_, value)| *value).fold(0., f64::max);
    let height = 134 + rows.len() * 29;
    let mut doc = format!(
        r##"<svg xmlns="http://www.w3.org/2000/svg" width="1160" height="{height}" viewBox="0 0 1160 {height}" role="img" aria-label="{}"><rect width="100%" height="100%" fill="#fff"/><style>text{{font-family:DejaVu Sans,sans-serif;fill:#181818}}</style>"##,
        axis_label(title),
    );
    write!(
        doc,
        "<text x=\"30\" y=\"45\" font-size=\"26\" font-weight=\"bold\">{}</text>",
        axis_label(title)
    )?;
    write!(
        doc,
        "<text x=\"30\" y=\"73\" font-size=\"15\">{}, median. Workloads differ; see the report.</text>",
        axis_label(unit)
    )?;
    for (i, (name, value)) in rows.iter().enumerate() {
        let y = 96 + i * 29;
        let width = (value / top.max(f64::MIN_POSITIVE)) * 630.;
        write!(
            doc,
            r##"<text x="30" y="{}" font-size="13">{}</text><rect x="370" y="{}" width="{width:.2}" height="15" fill="#424242"/><text x="{}" y="{}" font-size="13">{value:.2}</text>"##,
            y + 14,
            axis_label(name),
            y,
            380. + width,
            y + 13
        )?;
    }
    doc.push_str("</svg>\n");
    write(&output.join(format!("{group}-{kind}.svg")), doc.as_bytes())?;
    Ok(())
}

pub fn write_reports(
    output: &Path,
    expected: u32,
    records: &[Record],
    failures: &[Failure],
) -> Result<(), Error> {
    let rows = collect(records);
    let mut md = format!(
        "# GoyGram 2.0.0 native workloads\n\n{} valid batches, {} failed. Each case requests {} independent worker processes.\n\n",
        records.len(),
        failures.len(),
        expected,
    );
    md.push_str("The main clock is set by each worker. The raw record retains the full process wall clock as well. p95 below is across per-batch operation averages, not per-packet latency. A worker-reported packet or frame p95 is explicitly named in the metrics column. Throughput only counts validated application payload bytes and does not include MTProto, RTP or TCP framing. Local fixtures are not measurements of public Telegram latency.\n");
    let group_names: Vec<_> = rows
        .iter()
        .map(|r| r.group)
        .collect::<std::collections::BTreeSet<_>>()
        .into_iter()
        .collect();
    for group in group_names {
        writeln!(md, "\n## {group}\n")?;
        let matching: Vec<_> = rows.iter().filter(|r| r.group == group).collect();
        let bandwidth: Vec<_> = matching
            .iter()
            .filter_map(|row| row.throughput.map(|n| (row.name.to_owned(), n)))
            .take(12)
            .collect();
        let latency: Vec<_> = matching
            .iter()
            .map(|row| (row.name.to_owned(), row.op_us))
            .take(12)
            .collect();
        if !bandwidth.is_empty() {
            chart(
                output,
                group,
                "throughput",
                &format!("{group}: verified payload throughput"),
                "MiB/s",
                &bandwidth,
            )?;
            writeln!(
                md,
                "![Selected {group} throughput workloads]({group}-throughput.svg)\n"
            )?;
        }
        chart(
            output,
            group,
            "latency",
            &format!("{group}: operation latency"),
            "µs/op",
            &latency,
        )?;
        writeln!(
            md,
            "![Selected {group} latency workloads]({group}-latency.svg)\n"
        )?;
        md.push_str("| Case | Batches | Batch ms | µs/op | p95 µs/op | Ops/s | MiB/s | Other medians |\n| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |\n");
        for row in matching {
            let extra = row
                .metrics
                .iter()
                .filter(|(k, _)| **k != "verified_bytes")
                .map(|(key, value)| format!("{key}={value:.2}"))
                .collect::<Vec<_>>()
                .join("; ");
            let fmt = |n: Option<f64>| n.map_or("—".to_owned(), |v| format!("{v:.2}"));
            writeln!(
                md,
                "| {} | {}/{} | {:.3} | {:.3} | {} | {:.2} | {} | {} |",
                row.name,
                row.count,
                expected,
                row.ms,
                row.op_us,
                fmt(row.op_p95_us),
                row.rate,
                fmt(row.throughput),
                extra
            )?;
        }
    }
    md.push_str("\n[Raw samples](raw.json.gz) · [Failures](failures.json) · [Build and environment](provenance.json).\n");
    write(&output.join("README.md"), md.as_bytes())?;
    Ok(())
}
