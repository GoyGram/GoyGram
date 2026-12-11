use super::{Result, write};
use flate2::read::MultiGzDecoder;
use rand::{Rng, SeedableRng, rngs::StdRng};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    fmt::Write,
    fs,
    io::Read,
    path::{Path, PathBuf},
};

const ALPHA: f64 = 0.05;

#[derive(Deserialize)]
pub struct Config {
    datasets: Vec<Dataset>,
    #[serde(default = "draws")]
    bootstrap_draws: usize,
    #[serde(default = "minimum")]
    min_pairs: usize,
    #[serde(default = "tolerance")]
    tolerance: f64,
    #[serde(default = "seed")]
    seed: u64,
    markdown_output: Option<PathBuf>,
}
fn draws() -> usize {
    10_000
}
fn minimum() -> usize {
    10
}
fn tolerance() -> f64 {
    0.05
}
fn seed() -> u64 {
    83536
}

#[derive(Clone, Copy, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Kind {
    Cold,
    Bot,
}

#[derive(Deserialize)]
struct Dataset {
    name: String,
    kind: Kind,
    input: PathBuf,
    candidate: String,
    expected_repeats: usize,
    failures: Option<PathBuf>,
    #[serde(default)]
    include_process_wall: bool,
    #[serde(default)]
    exclude: Vec<Exclusion>,
    #[serde(default)]
    self_clients: Vec<String>,
}
#[derive(Deserialize)]
struct Exclusion {
    case: String,
    competitor: String,
    reason: String,
}

#[derive(Clone)]
struct Sample {
    calls: usize,
    response_bytes: Option<u64>,
    cpu: [Option<String>; 2],
    main: f64,
    extra: f64,
    process_wall: Option<f64>,
}

fn required<'a>(row: &'a Value, key: &str) -> Result<&'a str> {
    row[key]
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or_else(|| format!("missing string {key}").into())
}
fn int(row: &Value, key: &str) -> Result<u64> {
    row[key]
        .as_u64()
        .ok_or_else(|| format!("missing unsigned integer {key}").into())
}
fn files(path: &Path) -> Result<Vec<Value>> {
    let bytes = fs::read(path)?;
    if bytes.starts_with(&[31, 139]) {
        let mut buf = Vec::new();
        MultiGzDecoder::new(&bytes[..]).read_to_end(&mut buf)?;
        return Ok(serde_json::from_slice(&buf)?);
    }
    Ok(serde_json::from_slice(&bytes)?)
}
type Key = (String, String, usize);
fn key(kind: Kind, row: &Value, n: usize) -> Result<Key> {
    let repeat: usize = int(row, "repeat")?.try_into()?;
    if repeat >= n {
        return Err(format!("repeat {repeat} outside 0..{n}").into());
    }
    let case = match kind {
        Kind::Cold => format!(
            "{} / {} ms",
            required(row, "profile")?,
            int(row, "delay_ms")?
        ),
        Kind::Bot => required(row, "case")?.to_owned(),
    };
    Ok((case, required(row, "client")?.into(), repeat))
}
fn sample(kind: Kind, r: &Value, include_process_wall: bool) -> Result<Sample> {
    let cpu = ["client_cpu", "server_cpu"].map(|k| r[k].as_str().map(str::to_owned));
    match kind {
        Kind::Cold => {
            let calls: usize = int(r, "calls")?.try_into()?;
            let total = int(r, "ready_ns")?;
            let hand = int(r, "handshake_ns")?;
            if calls == 0 || hand == 0 || total <= hand {
                return Err("invalid cold timing".into());
            }
            let process_wall = if include_process_wall {
                let wall = int(r, "process_wall_ns")?;
                if wall < total {
                    return Err("process wall clock is shorter than the verified workload".into());
                }
                Some(wall as f64 / 1e6)
            } else {
                None
            };
            Ok(Sample {
                calls,
                response_bytes: None,
                cpu,
                main: total as f64 / 1e6,
                extra: hand as f64 / 1e6,
                process_wall,
            })
        }
        Kind::Bot => {
            let total = int(r, "elapsed_ns")?;
            let mut rounds = r["latencies_ns"]
                .as_array()
                .ok_or("missing latencies")?
                .iter()
                .map(|x| {
                    x.as_u64()
                        .filter(|&x| x > 0 && x <= total)
                        .ok_or("invalid request latency")
                })
                .collect::<std::result::Result<Vec<_>, _>>()?;
            if rounds.is_empty() {
                return Err("empty Bot API timing".into());
            }
            rounds.sort_unstable();
            let count = rounds.len();
            let p95 = rounds[(95 * count).div_ceil(100) - 1];
            Ok(Sample {
                calls: count,
                response_bytes: Some(int(r, "response_bytes")?),
                cpu,
                main: count as f64 * 1e9 / total as f64,
                extra: p95 as f64 / 1e6,
                process_wall: None,
            })
        }
    }
}
fn fits(a: &Sample, b: &Sample) -> bool {
    a.calls == b.calls && a.response_bytes == b.response_bytes && a.cpu == b.cpu
}
fn median_sorted(data: &[f64]) -> f64 {
    let i = data.len() / 2;
    if data.len() % 2 == 0 {
        (data[i - 1] + data[i]) / 2.
    } else {
        data[i]
    }
}
fn median(mut x: Vec<f64>) -> f64 {
    x.sort_unstable_by(f64::total_cmp);
    median_sorted(&x)
}
fn bootstrap(data: &[f64], draws: usize, seed: u64) -> [f64; 2] {
    let mut rng = StdRng::seed_from_u64(seed);
    let mut res = Vec::with_capacity(draws);
    let mut tmp = vec![0.; data.len()];
    for _ in 0..draws {
        for x in &mut tmp {
            *x = data[rng.gen_range(0..data.len())];
        }
        tmp.sort_unstable_by(f64::total_cmp);
        res.push(median_sorted(&tmp));
    }
    res.sort_unstable_by(f64::total_cmp);
    let lo = ((ALPHA / 2.) * draws as f64).floor() as usize;
    let hi = ((1. - ALPHA / 2.) * draws as f64).ceil() as usize - 1;
    [res[lo].exp(), res[hi].exp()]
}
fn group_seed(seed: u64, parts: [&str; 4]) -> u64 {
    parts
        .into_iter()
        .flat_map(|s| s.bytes().chain([0]))
        .fold(seed, |a, b| (a ^ u64::from(b)).wrapping_mul(1099511628211))
}
fn sign_tail(n: usize, k: usize) -> f64 {
    if k == 0 {
        return 1.;
    }
    let mut term = 2_f64.powi(-(n as i32));
    let mut p = 0.;
    for i in 0..=n {
        if i >= k {
            p += term;
        }
        term *= (n - i) as f64 / (i + 1) as f64;
    }
    p.min(1.)
}
fn sign_tests(x: &[f64], margin: f64) -> [f64; 3] {
    let n = x.len();
    [
        sign_tail(n, x.iter().filter(|&&r| r > margin).count()),
        sign_tail(n, x.iter().filter(|&&r| r < -margin).count()),
        sign_tail(n, x.iter().filter(|&&r| r > -margin).count())
            .max(sign_tail(n, x.iter().filter(|&&r| r < margin).count())),
    ]
}
type Test = (f64, usize, usize);
fn holm(tests: &mut [Test]) {
    tests.sort_unstable_by(|a, b| a.0.total_cmp(&b.0));
    let mut prev: f64 = 0.;
    let count = tests.len();
    for (i, (p, _, _)) in tests.iter_mut().enumerate() {
        prev = prev.max((*p * (count - i) as f64).min(1.));
        *p = prev;
    }
}
fn same_product(a: &str, b: &str, additional: &[String]) -> bool {
    (a.eq_ignore_ascii_case(b))
        || (a.to_ascii_lowercase().starts_with("goygram")
            && b.to_ascii_lowercase().starts_with("goygram"))
        || additional.iter().any(|s| s.eq_ignore_ascii_case(b))
}
fn analyze(d: Dataset, cfg: &Config, report: &mut Vec<Value>, tests: &mut Vec<Test>) -> Result<()> {
    let n = d.expected_repeats;
    if n == 0 || n > 1000 || d.name.trim().is_empty() || d.candidate.trim().is_empty() {
        return Err("invalid dataset name, candidate, or repeat count".into());
    }
    if d.include_process_wall && !matches!(d.kind, Kind::Cold) {
        return Err("include_process_wall requires a cold dataset".into());
    }
    let mut measurements = BTreeMap::new();
    let mut failed = BTreeMap::new();
    let mut scenarios: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    let mut recorded_modes = BTreeSet::new();
    for raw in files(&d.input)? {
        if matches!(d.kind, Kind::Cold) {
            let mode = match raw["fixture_dh"].as_str() {
                None if raw["fixture_dh"].is_null() => "live",
                Some("live") => "live",
                Some("one_time_server_public_precomputed") => "one_time_server_public_precomputed",
                _ => return Err("unknown fixture DH mode".into()),
            };
            recorded_modes.insert(mode);
            if recorded_modes.len() > 1 {
                return Err("live and precomputed fixture runs require separate datasets".into());
            }
        }
        let k = key(d.kind, &raw, n)?;
        scenarios
            .entry(k.0.clone())
            .or_default()
            .insert(k.1.clone());
        if measurements
            .insert(k.clone(), sample(d.kind, &raw, d.include_process_wall)?)
            .is_some()
        {
            return Err(format!("duplicate observation {k:?}").into());
        }
    }
    if let Some(path) = &d.failures {
        for raw in files(path)? {
            let k = key(d.kind, &raw, n)?;
            scenarios
                .entry(k.0.clone())
                .or_default()
                .insert(k.1.clone());
            let printed = json!({"repeat":k.2,"client":k.1,"reason":required(&raw,"reason")?,"accepted_calls":raw["accepted_calls"]});
            if measurements.contains_key(&k) || failed.insert(k.clone(), printed).is_some() {
                return Err(format!("duplicate attempt {k:?}").into());
            }
        }
    }
    if !scenarios.values().any(|v| v.contains(&d.candidate)) {
        return Err(format!("candidate {} absent in {}", d.candidate, d.name).into());
    }
    for e in &d.exclude {
        if e.reason.trim().is_empty()
            || !scenarios
                .get(&e.case)
                .is_some_and(|v| v.contains(&d.candidate) && v.contains(&e.competitor))
            || same_product(&d.candidate, &e.competitor, &d.self_clients)
        {
            return Err(format!("invalid exclusion: {} / {}", e.case, e.competitor).into());
        }
    }
    for (case, clients) in scenarios
        .into_iter()
        .filter(|(_, v)| v.contains(&d.candidate))
    {
        for external in clients
            .into_iter()
            .filter(|x| !same_product(&d.candidate, x, &d.self_clients))
        {
            let exclusion = d
                .exclude
                .iter()
                .find(|e| e.case == case && e.competitor == external)
                .map(|e| e.reason.as_str());
            let mut paired = Vec::new();
            let mut unpaired = Vec::new();
            let mut failures = Vec::new();
            for i in 0..n {
                let a = (case.clone(), d.candidate.clone(), i);
                let b = (case.clone(), external.clone(), i);
                for k in [&a, &b] {
                    if let Some(row) = failed.get(k) {
                        failures.push(row);
                    }
                }
                let issue = match (measurements.get(&a), measurements.get(&b)) {
                    (Some(x), Some(y)) if fits(x, y) => {
                        paired.push((i, x, y));
                        continue;
                    }
                    (Some(_), Some(_)) => "request count, response size, or CPU placement differs",
                    (None, Some(_)) => "candidate attempt failed or is missing",
                    (Some(_), None) => "competitor attempt failed or is missing",
                    (None, None) => "both attempts failed or are missing",
                };
                unpaired.push(json!({"repeat":i,"reason":issue}));
            }
            let metrics: &[(&str, &str, bool)] = match (d.kind, d.include_process_wall) {
                (Kind::Cold, true) => &[
                    ("time_to_ready", "ms", false),
                    ("handshake", "ms", false),
                    ("process_wall", "ms", false),
                ],
                (Kind::Cold, false) => {
                    &[("time_to_ready", "ms", false), ("handshake", "ms", false)]
                }
                (Kind::Bot, _) => &[
                    ("throughput", "requests/s", true),
                    ("within_batch_p95", "ms", false),
                ],
            };
            for (j, &(metric, unit, higher)) in metrics.iter().enumerate() {
                let count = paired.len();
                let mut row = json!({"dataset":d.name,"case":case,"candidate":d.candidate,"competitor":external,
                    "metric":metric,"unit":unit,"pairs":count,"expected_repeats":n,
                    "paired_repeats": paired.iter().map(|p|p.0).collect::<Vec<_>>(),
                    "unpaired":unpaired,"failed_attempts":failures,"exclusion_reason":exclusion,
                    "candidate_median":null,"competitor_median":null,"median_speedup":null,"bootstrap_ci":null,"adjusted_sign_test_p":null,
                    "decision":if exclusion.is_some(){"incomparable"}else if count!=n{"incomplete"}else{"inconclusive"}});
                if exclusion.is_none() && count > 0 {
                    let get = |s: &Sample| match j {
                        0 => s.main,
                        1 => s.extra,
                        _ => s.process_wall.expect("validated cold process clock"),
                    };
                    let a: Vec<_> = paired.iter().map(|p| get(p.1)).collect();
                    let b: Vec<_> = paired.iter().map(|p| get(p.2)).collect();
                    let logs: Vec<_> = a
                        .iter()
                        .zip(&b)
                        .map(|(a, b)| if higher { (a / b).ln() } else { (b / a).ln() })
                        .collect();
                    row["candidate_median"] = json!(median(a));
                    row["competitor_median"] = json!(median(b));
                    row["median_speedup"] = json!(median(logs.clone()).exp());
                    if count >= cfg.min_pairs {
                        row["bootstrap_ci"] = json!(bootstrap(
                            &logs,
                            cfg.bootstrap_draws,
                            group_seed(cfg.seed, [&d.name, &case, &external, metric])
                        ));
                        if count == n {
                            let index = report.len();
                            tests.extend(
                                sign_tests(&logs, (1. + cfg.tolerance).ln())
                                    .into_iter()
                                    .enumerate()
                                    .map(|(k, p)| (p, index, k)),
                            );
                        }
                    }
                }
                report.push(row);
            }
        }
    }
    Ok(())
}

const NOTES: [&str; 5] = [
    "Pairs share a scenario and repeat. Unequal request counts, response sizes or recorded CPU placement are not pooled; GoyGram variants are not external comparators.",
    "Speedup is the exponentiated median paired log ratio. Values above 1 favor the candidate. Bootstrap resamples repeats, not individual calls within the same batch.",
    "A win, loss or practical tie requires a 95% percentile interval beyond its stated margin and an exact paired sign test surviving familywise Holm adjustment. A tie is not the same as inconclusive.",
    "Failed or missing pairs prevent categorical claims. Remaining timings in incomplete rows are descriptive only: no outliers deleted, and no failures substituted.",
    "Pairing and monotonic elapsed timers do not eliminate host scheduling, CPU frequency and steal-time variation. Intervals describe these repeats, not other devices or networks.",
];

fn md(rows: &[Value], band: [f64; 2], tests: usize, min_pairs: usize) -> String {
    let mut out = String::from(
        "# Paired benchmark results\n\n| Dataset | Scenario | External SDK | Metric | Pairs | Median speedup (95% CI) | Holm p | Decision |\n| --- | --- | --- | --- | ---: | ---: | ---: | --- |\n",
    );
    let mut issues = BTreeSet::new();
    for r in rows {
        let clean = |k: &str| {
            r[k].as_str()
                .unwrap_or("")
                .replace('|', "\\|")
                .replace('\n', " ")
        };
        let x = r["median_speedup"]
            .as_f64()
            .map_or_else(|| "—".into(), |x| format!("{x:.3}×"));
        let ci = if let (Some(lo), Some(hi)) =
            (r["bootstrap_ci"][0].as_f64(), r["bootstrap_ci"][1].as_f64())
        {
            format!(" ({lo:.3}–{hi:.3})")
        } else {
            String::new()
        };
        let p = r["adjusted_sign_test_p"]
            .as_f64()
            .map_or_else(|| "—".into(), |p| format!("{p:.4}"));
        let _ = writeln!(
            &mut out,
            "| {} | {} | {} | {} | {}/{} | {x}{ci} | {p} | {} |",
            clean("dataset"),
            clean("case"),
            clean("competitor"),
            clean("metric"),
            r["pairs"],
            r["expected_repeats"],
            clean("decision").replace('_', " ")
        );
        if let Some(reason) = r["exclusion_reason"].as_str() {
            issues.insert(format!(
                "{} / {} / {}: incomparable ({reason})",
                clean("dataset"),
                clean("case"),
                clean("competitor")
            ));
        }
        for f in r["failed_attempts"].as_array().unwrap() {
            let count = f["accepted_calls"]
                .as_u64()
                .map_or_else(String::new, |x| format!(" ({x} fixture calls accepted)"));
            issues.insert(format!(
                "{} / {} / {} / repeat {}: {}{count}",
                clean("dataset"),
                clean("case"),
                f["client"].as_str().unwrap(),
                f["repeat"],
                f["reason"].as_str().unwrap()
            ));
        }
        for x in r["unpaired"].as_array().unwrap() {
            issues.insert(format!(
                "{} / {} / {} / repeat {}: {}",
                clean("dataset"),
                clean("case"),
                clean("competitor"),
                x["repeat"],
                x["reason"].as_str().unwrap()
            ));
        }
    }
    if !issues.is_empty() {
        out.push_str("\n## Incomplete or incomparable attempts\n\n");
        for x in issues {
            let _ = writeln!(&mut out, "- {x}");
        }
    }
    let [lo, hi] = band;
    let _ = writeln!(
        &mut out,
        "\n## Method\n\n- Practical band: {lo:.4}–{hi:.4}×. Minimum {min_pairs} pairs. The Holm family includes {tests} tests across complete comparisons."
    );
    for x in NOTES {
        let _ = writeln!(&mut out, "- {x}");
    }
    out
}

pub fn run(mut cfg: Config, output: &Path) -> Result<()> {
    if cfg.datasets.is_empty()
        || !(1000..=100_000).contains(&cfg.bootstrap_draws)
        || !(5..=1000).contains(&cfg.min_pairs)
        || !(0.001..=0.5).contains(&cfg.tolerance)
    {
        return Err("need datasets, 1000..100000 bootstrap draws, 5..1000 minimum pairs, and tolerance 0.001..0.5".into());
    }
    let mut labels = BTreeSet::new();
    let mut rows = Vec::new();
    let mut tests = Vec::new();
    for d in std::mem::take(&mut cfg.datasets) {
        if !labels.insert(d.name.clone()) {
            return Err("duplicate dataset name".into());
        }
        analyze(d, &cfg, &mut rows, &mut tests)?;
    }
    if rows.is_empty() {
        return Err("no external comparisons in common scenarios".into());
    }
    holm(&mut tests);
    let mut p = vec![[1.; 3]; rows.len()];
    for &(q, r, j) in &tests {
        p[r][j] = q;
    }
    let band = [1. / (1. + cfg.tolerance), 1. + cfg.tolerance];
    for (i, r) in rows.iter_mut().enumerate() {
        if r["decision"] != "inconclusive" {
            continue;
        }
        if let (Some(lo), Some(hi)) = (r["bootstrap_ci"][0].as_f64(), r["bootstrap_ci"][1].as_f64())
        {
            let result = if lo > band[1] {
                Some((0, "win"))
            } else if hi < band[0] {
                Some((1, "loss"))
            } else if lo >= band[0] && hi <= band[1] {
                Some((2, "practical_tie"))
            } else {
                None
            };
            if let Some((j, decision)) = result {
                r["adjusted_sign_test_p"] = json!(p[i][j]);
                if p[i][j] <= ALPHA {
                    r["decision"] = json!(decision);
                }
            }
        }
    }
    if let Some(path) = cfg.markdown_output {
        if path == output {
            return Err("JSON and Markdown outputs must differ".into());
        }
        fs::write(path, md(&rows, band, tests.len(), cfg.min_pairs))?;
    }
    write(
        output,
        &json!({
            "confidence":1.-ALPHA,"practical_speedup_band":band,"bootstrap_draws":cfg.bootstrap_draws,
            "min_pairs":cfg.min_pairs,"bootstrap_seed":cfg.seed,"multiplicity_tests":tests.len(),"notes":NOTES,"comparisons":rows
        }),
    )
}

#[cfg(test)]
mod tests {
    #[test]
    fn process_wall_is_opt_in_and_validated() {
        let mut raw = json!({"calls":1,"ready_ns":2_000_000,"handshake_ns":1_000_000});
        assert!(
            sample(Kind::Cold, &raw, false)
                .unwrap()
                .process_wall
                .is_none()
        );
        assert!(sample(Kind::Cold, &raw, true).is_err());
        raw["process_wall_ns"] = json!(1_900_000);
        assert!(sample(Kind::Cold, &raw, true).is_err());
        raw["process_wall_ns"] = json!(3_000_000);
        assert_eq!(
            sample(Kind::Cold, &raw, true).unwrap().process_wall,
            Some(3.0)
        );
    }

    use super::*;
    #[test]
    fn seeded_bootstrap() {
        let log = [
            0.5_f64.ln(),
            1.1_f64.ln(),
            1.2_f64.ln(),
            2_f64.ln(),
            3_f64.ln(),
        ];
        assert_eq!(bootstrap(&log, 2000, 42), bootstrap(&log, 2000, 42));
        assert_eq!(bootstrap(&[2_f64.ln(); 15], 1000, 123), [2.; 2]);
    }
    #[test]
    fn known_sign_and_adjustment() {
        assert!((sign_tail(15, 15) - 1. / 32768.).abs() < 1e-14);
        assert_eq!(sign_tail(4, 3), 5. / 16.);
        let mut p = [(0.01, 0, 0), (0.04, 1, 0), (0.03, 2, 0)];
        holm(&mut p);
        assert_eq!(p, [(0.03, 0, 0), (0.06, 2, 0), (0.06, 1, 0)]);
    }
    #[test]
    fn excludes_internal_variants() {
        assert!(same_product("GoyGram candidate", "goygram 0.8.36", &[]));
        assert!(!same_product("GoyGram candidate", "Grammers", &[]));
    }
}
