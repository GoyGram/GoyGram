use serde_json::{Value, json};
use std::{
    collections::BTreeSet,
    env, fs,
    path::{Path, PathBuf, absolute},
    process::{self, Command},
};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const BASE: &str = "baseline-wheel";
const HEAD: &str = "head-wheel";
const CASES: [&str; 2] = ["get-me", "send-ascii"];

fn path(arg: &str) -> Result<PathBuf> {
    let path = absolute(arg)?;
    if !path.is_file() {
        return Err(format!("not a regular input file: {}", path.display()).into());
    }
    Ok(path)
}

fn cpu() -> Result<u32> {
    let status = fs::read_to_string("/proc/self/status")?;
    let list = status
        .lines()
        .find_map(|line| line.strip_prefix("Cpus_allowed_list:"))
        .ok_or("cannot determine allowed Linux CPUs")?;
    Ok(list
        .trim()
        .split(['-', ','])
        .next()
        .ok_or("empty Linux CPU mask")?
        .parse()?)
}

fn command(sh: &mut Command) -> Result<()> {
    let status = sh.status()?;
    if !status.success() {
        return Err(format!("{sh:?} exited with {status}").into());
    }
    Ok(())
}

fn status(report: &Value, repetitions: usize) -> Result<Vec<String>> {
    let rows = report["comparisons"]
        .as_array()
        .ok_or("missing paired analysis")?;
    let expected: BTreeSet<_> = CASES
        .into_iter()
        .flat_map(|c| {
            ["throughput", "within_batch_p95"].map(move |m| (format!("{c}/c1/0ms"), m.to_owned()))
        })
        .collect();
    let mut found = BTreeSet::new();
    let mut fail = Vec::new();
    for row in rows {
        let case = row["case"].as_str().ok_or("missing case")?;
        let metric = row["metric"].as_str().ok_or("missing metric")?;
        let decision = row["decision"].as_str().ok_or("missing decision")?;
        if row["candidate"] != HEAD
            || row["competitor"] != BASE
            || row["pairs"].as_u64() != Some(repetitions as u64)
            || row["expected_repeats"].as_u64() != Some(repetitions as u64)
            || row["bootstrap_ci"]
                .as_array()
                .is_none_or(|ci| ci.len() != 2 || ci.iter().any(|x| x.as_f64().is_none()))
            || !matches!(decision, "win" | "loss" | "practical_tie" | "inconclusive")
            || !found.insert((case.to_owned(), metric.to_owned()))
        {
            return Err(format!("invalid, duplicate, or incomplete measurement: {row}").into());
        }
        let ratio = row["median_speedup"]
            .as_f64()
            .ok_or("missing median paired ratio")?;
        println!(
            "{case} {metric}: {ratio:.3}× (95% CI {:.3}–{:.3}), {}",
            row["bootstrap_ci"][0].as_f64().unwrap(),
            row["bootstrap_ci"][1].as_f64().unwrap(),
            decision
        );
        if metric == "throughput" && decision == "loss" {
            let p = row["adjusted_sign_test_p"]
                .as_f64()
                .filter(|p| (0.0..=0.05).contains(p))
                .ok_or("regression label lacks adjusted p ≤ 0.05")?;
            if row["bootstrap_ci"][1].as_f64().unwrap() >= 1.0 / 1.05 {
                return Err("regression label conflicts with the 5% interval criterion".into());
            }
            println!("Confirmed {case} throughput regression (Holm p = {p:.4})");
            fail.push(case.to_owned());
        }
    }
    if found != expected {
        return Err("paired report does not cover exactly the two declared workloads".into());
    }
    Ok(fail)
}

fn run(args: &[String]) -> Result<Vec<String>> {
    let [
        stand,
        stats,
        head_python,
        base_python,
        worker,
        output,
        repeat @ ..,
    ] = args
    else {
        return Err("usage: bot-regression STAND STATS HEAD_PYTHON BASE_PYTHON SDK_WORKER OUTPUT_DIR [REPEATS]".into());
    };
    let repetitions = match repeat {
        [] => 15,
        [raw] => raw.parse::<usize>()?,
        _ => return Err("only one repeat-count argument is allowed".into()),
    };
    if !(15..=100).contains(&repetitions) {
        return Err("repeat count must be 15..100".into());
    }
    let stand = path(stand)?;
    let stats = path(stats)?;
    let head_python = path(head_python)?;
    let base_python = path(base_python)?;
    if head_python == base_python {
        return Err("HEAD and baseline need separate wheel installations".into());
    }
    let worker = path(worker)?;
    let output = absolute(output)?;
    fs::create_dir_all(&output)?;
    let home = output.join("isolated-home");
    fs::create_dir_all(&home)?;
    let pin = cpu()?.to_string();
    println!(
        "Pinned client and loopback fixture to logical CPU {pin}; repeats {repetitions}. Proxy and user-site environment stripped."
    );
    let runner_config = output.join("fixture-config.json");
    let analysis_config = output.join("analysis-config.json");
    let raw = output.join("raw.json");
    let machine = output.join("paired.json");
    let report_md = output.join("paired.md");
    let adapter = |label: &str, python: &Path| {
        json!({
            "name": label, "command": [
                "/usr/bin/env","-i","PATH=/usr/bin:/bin",format!("HOME={}",home.display()),
                "LC_ALL=C.UTF-8","TZ=UTC","PYTHONHASHSEED=0","PYTHONNOUSERSITE=1","PYTHONDONTWRITEBYTECODE=1",
                "NO_PROXY=127.0.0.1,localhost",python.to_str().unwrap(),worker.to_str().unwrap(),"GoyGram"
            ]
        })
    };
    fs::write(
        &runner_config,
        serde_json::to_vec_pretty(&json!({
            "cases": CASES, "repeats": repetitions,"requests":100,"output":raw,
            "adapters": [adapter(BASE,&base_python),adapter(HEAD,&head_python)]
        }))?,
    )?;
    command(
        Command::new("taskset")
            .arg("-c")
            .arg(&pin)
            .arg(&stand)
            .arg(&runner_config)
            .current_dir(&output),
    )?;
    fs::write(
        &analysis_config,
        serde_json::to_vec_pretty(&json!({
            "min_pairs":15,"bootstrap_draws":10000,"tolerance":0.05,"markdown_output":report_md,
            "datasets":[{"name":"Private Bot API regression gate", "kind":"bot",
                "input":raw,"candidate":HEAD,"expected_repeats":repetitions}]
        }))?,
    )?;
    command(
        Command::new(&stats)
            .args(["stats", analysis_config.to_str().ok_or("invalid path")?])
            .arg(&machine)
            .current_dir(&output),
    )?;
    let report: Value = serde_json::from_slice(&fs::read(machine)?)?;
    status(&report, repetitions)
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    match run(&args) {
        Ok(fail) if fail.is_empty() => println!(
            "No statistically supported throughput regression beyond the 5% elapsed-time margin."
        ),
        Ok(fail) => {
            eprintln!(
                "::error title=Confirmed Bot API slowdown::{}",
                fail.join(", ")
            );
            process::exit(1);
        }
        Err(reason) => {
            eprintln!("::error title=Invalid Bot API benchmark or correctness failure::{reason}");
            process::exit(2);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn report(throughput: &str, tail: &str, pairs: usize) -> Value {
        let rows:Vec<_>=CASES.into_iter().flat_map(|case|[("throughput",throughput),("within_batch_p95",tail)].map(move |(m,d)|json!({
            "case":format!("{case}/c1/0ms"),"metric":m,"decision":d,"pairs":pairs,"expected_repeats":15,
            "candidate":HEAD,"competitor":BASE,"median_speedup":0.8,"bootstrap_ci":[0.75,0.85],"adjusted_sign_test_p":0.01
        }))).collect();
        json!({"comparisons":rows})
    }
    #[test]
    fn ignores_noise_and_diagnostic_latency() {
        assert!(
            status(&report("inconclusive", "loss", 15), 15)
                .unwrap()
                .is_empty()
        );
    }
    #[test]
    fn supported_slowdown_fails() {
        assert_eq!(status(&report("loss", "win", 15), 15).unwrap().len(), 2);
    }
    #[test]
    fn incomplete_or_wrong_result_is_invalid() {
        assert!(status(&report("loss", "win", 14), 15).is_err());
        assert!(status(&report("incomplete", "inconclusive", 15), 15).is_err());
        assert!(status(&json!({}), 15).is_err());
    }
}
