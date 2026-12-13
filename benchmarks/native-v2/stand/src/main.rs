mod report;

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    fs, io,
    path::Path,
    process::Command,
    time::Instant,
};

type Error = Box<dyn std::error::Error>;

#[derive(Deserialize)]
struct Suite {
    group: String,
    command: Vec<String>,
    cpu: Option<String>,
    #[serde(default)]
    iterations: BTreeMap<String, u32>,
    default_iterations: u32,
}

#[derive(Deserialize)]
struct Config {
    repeats: u32,
    timeout_seconds: u32,
    output_identity: BTreeMap<String, String>,
    suites: Vec<Suite>,
}

#[derive(Debug, Deserialize, Serialize)]
struct Measurement {
    elapsed_ns: u64,
    operations: u64,
    #[serde(default)]
    metrics: BTreeMap<String, Value>,
}

#[derive(Serialize)]
struct Record {
    group: String,
    case: String,
    repeat: u32,
    iterations: u32,
    process_wall_ns: u64,
    measurement: Measurement,
}

#[derive(Serialize)]
struct Failure {
    group: String,
    case: String,
    repeat: u32,
    reason: String,
}

struct Job {
    suite: usize,
    case: String,
    iterations: u32,
}

fn benchmark_worker(suite: &Suite, time_limit: u32, args: &[&str]) -> Result<Value, Error> {
    let (binary, options) = suite
        .command
        .split_first()
        .ok_or("missing worker command")?;
    let mut command = Command::new("timeout");
    command.args(["--kill-after=3", &time_limit.to_string()]);
    if let Some(cpu) = &suite.cpu {
        command.args(["taskset", "-c", cpu]);
    }
    let output = command.arg(binary).args(options).args(args).output()?;
    if !output.status.success() {
        let detail = String::from_utf8_lossy(&output.stderr);
        let last = detail.lines().rev().take(6).collect::<Vec<_>>();
        let mut last = last.into_iter().rev().collect::<Vec<_>>().join("\n");
        last.truncate(last.floor_char_boundary(2048));
        return Err(format!("worker status {}: {last}", output.status).into());
    }
    let text = std::str::from_utf8(&output.stdout)?;
    let line = text.lines().next_back().ok_or("empty worker output")?;
    Ok(serde_json::from_str(line)?)
}

fn valid_name(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 100
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"/_-.".contains(&b))
}

fn inventory(config: &Config) -> Result<Vec<Job>, Error> {
    if config.repeats == 0
        || config.timeout_seconds == 0
        || config.suites.is_empty()
        || !config.output_identity.contains_key("goygram")
    {
        return Err("positive repeats, timeout, suites and GoyGram identity are required".into());
    }
    let mut result = Vec::new();
    let mut groups = BTreeSet::new();
    for (index, suite) in config.suites.iter().enumerate() {
        if !valid_name(&suite.group) || !groups.insert(&suite.group) {
            return Err(format!("invalid or duplicate suite name {}", suite.group).into());
        }
        let cases: Vec<String> =
            serde_json::from_value(benchmark_worker(suite, config.timeout_seconds, &["LIST"])?)?;
        let unique: BTreeSet<_> = cases.iter().map(String::as_str).collect();
        if unique.is_empty() || unique.len() != cases.len() || !cases.iter().all(|s| valid_name(s))
        {
            return Err(format!("invalid or duplicate cases for {}", suite.group).into());
        }
        if suite
            .iterations
            .keys()
            .any(|key| !unique.contains(key.as_str()))
        {
            return Err(
                format!("{}: iteration override names an unknown case", suite.group).into(),
            );
        }
        for case in cases {
            let count = *suite
                .iterations
                .get(&case)
                .unwrap_or(&suite.default_iterations);
            if count == 0 {
                return Err("iterations must be positive".into());
            }
            result.push(Job {
                suite: index,
                case,
                iterations: count,
            });
        }
    }
    Ok(result)
}

fn validate(sample: &Measurement, wall_ns: u64) -> Result<(), Error> {
    if sample.operations == 0 || sample.elapsed_ns == 0 || sample.elapsed_ns > wall_ns {
        return Err("invalid operations or elapsed time".into());
    }
    if sample.metrics.iter().any(|(key, value)| {
        !valid_name(key) || !matches!(value.as_f64(), Some(n) if n.is_finite() && n >= 0.0)
    }) {
        return Err("metrics must be finite nonnegative numbers with explicit names".into());
    }
    if sample
        .metrics
        .get("verified_bytes")
        .is_some_and(|n| !matches!(n.as_u64(), Some(count) if count > 0))
    {
        return Err("verified_bytes must be a positive whole number".into());
    }
    Ok(())
}

fn execute(config: &Config, job: &Job, repeat: u32) -> Result<Record, Error> {
    let suite = &config.suites[job.suite];
    let start = Instant::now();
    let result = benchmark_worker(
        suite,
        config.timeout_seconds,
        &[&job.case, &job.iterations.to_string()],
    )?;
    let wall = start.elapsed().as_nanos().try_into()?;
    let measurement = serde_json::from_value(result)?;
    validate(&measurement, wall)?;
    Ok(Record {
        group: suite.group.clone(),
        case: job.case.clone(),
        repeat,
        iterations: job.iterations,
        process_wall_ns: wall,
        measurement,
    })
}

fn order(len: usize, round: u32, seed: u64) -> Vec<usize> {
    let mut random = seed ^ u64::from(round).wrapping_mul(0x9E3779B97F4A7C15);
    let mut order: Vec<_> = (0..len).collect();
    for i in (1..len).rev() {
        random ^= random << 13;
        random ^= random >> 7;
        random ^= random << 17;
        order.swap(i, ((random >> 32) as usize) % (i + 1));
    }
    order
}

fn write(path: &Path, content: &[u8]) -> io::Result<()> {
    let temp = path.with_extension("tmp");
    fs::write(&temp, content)?;
    fs::rename(temp, path)
}

fn main() -> Result<(), Error> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let [config, output] = args.as_slice() else {
        return Err("usage: goygram-native-bench CONFIG.json OUTPUT_DIRECTORY".into());
    };
    let config: Config = serde_json::from_slice(&fs::read(config)?)?;
    let output = Path::new(output);
    fs::create_dir_all(output)?;
    let jobs = inventory(&config)?;
    let seed = 0xD91B7823D96A5E04;
    let mut records: Vec<Record> = Vec::new();
    let mut failures = Vec::new();
    let mut invariant = BTreeMap::new();
    for repeat in 0..config.repeats {
        for index in order(jobs.len(), repeat, seed) {
            let job = &jobs[index];
            let checked = execute(&config, job, repeat).and_then(|row| {
                let schema = (
                    row.measurement.operations,
                    row.measurement.metrics.keys().cloned().collect::<Vec<_>>(),
                );
                let expected = invariant.entry(index).or_insert_with(|| schema.clone());
                if *expected != schema {
                    return Err(
                        "operation count or metric schema changed between repetitions".into(),
                    );
                }
                Ok(row)
            });
            match checked {
                Ok(row) => records.push(row),
                Err(err) => {
                    let group = config.suites[job.suite].group.clone();
                    eprintln!("{group}/{} repeat {repeat}: {err}", job.case);
                    failures.push(Failure {
                        group,
                        case: job.case.clone(),
                        repeat,
                        reason: err.to_string(),
                    });
                }
            }
        }
        write(&output.join("raw.json"), &serde_json::to_vec(&records)?)?;
        write(
            &output.join("failures.json"),
            &serde_json::to_vec_pretty(&failures)?,
        )?;
        eprintln!(
            "batch {}/{}: {} valid, {} failed",
            repeat + 1,
            config.repeats,
            records.len(),
            failures.len()
        );
    }
    let conditions: BTreeMap<_, _> = config
        .suites
        .iter()
        .map(|s| (s.group.clone(), s.cpu.clone()))
        .collect();
    write(
        &output.join("provenance.json"),
        &serde_json::to_vec_pretty(&serde_json::json!({
            "identity":config.output_identity,"cases":jobs.len(),"repeats":config.repeats,"seed":seed,"cpu":conditions
        }))?,
    )?;
    report::write_reports(output, config.repeats, &records, &failures)?;
    if !failures.is_empty() {
        return Err("some scenarios failed; see retained failures and raw samples".into());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn refuses_empty_or_out_of_clock_samples() {
        let mut sample = Measurement {
            elapsed_ns: 7,
            operations: 2,
            metrics: BTreeMap::new(),
        };
        assert!(validate(&sample, 7).is_ok());
        assert!(validate(&sample, 6).is_err());
        sample.operations = 0;
        assert!(validate(&sample, 9).is_err());
        sample.operations = 1;
        sample
            .metrics
            .insert("verified_bytes".into(), Value::from(1.5));
        assert!(validate(&sample, 9).is_err());
    }

    #[test]
    fn order_is_reproducible_without_replacement() {
        let a = order(28, 4, 17);
        assert_eq!(a, order(28, 4, 17));
        assert_ne!(a, order(28, 5, 17));
        assert_eq!(a.into_iter().collect::<BTreeSet<_>>(), (0..28).collect());
    }
}
