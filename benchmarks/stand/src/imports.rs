use crate::{Result, child_json, command, write};
use rand::{SeedableRng, rngs::StdRng, seq::SliceRandom};
use serde::Deserialize;
use serde_json::json;
use std::{path::Path, process::Command};

#[derive(Deserialize)]
struct Probe {
    name: String,
    language: String,
    command: Vec<String>,
}

#[derive(Deserialize)]
pub struct Config {
    cpu: Option<String>,
    repeats: usize,
    probes: Vec<Probe>,
}

pub fn run(cfg: Config, out: &Path) -> Result<()> {
    if cfg.repeats == 0 || cfg.probes.len() < 2 {
        return Err("at least two probes and one repeat are required".into());
    }
    let page_size = String::from_utf8(Command::new("getconf").arg("PAGESIZE").output()?.stdout)?
        .trim()
        .parse::<f64>()?;
    let mut rng = StdRng::seed_from_u64(835);
    let mut collected = vec![Vec::new(); cfg.probes.len()];
    for _ in 0..cfg.repeats {
        let mut order = (0..cfg.probes.len()).collect::<Vec<_>>();
        order.shuffle(&mut rng);
        for idx in order {
            let triple: [u64; 3] = serde_json::from_value(child_json(command(
                &cfg.probes[idx].command,
                cfg.cpu.as_deref(),
            )?)?)?;
            if triple[0] == 0 {
                return Err("invalid import timer".into());
            }
            collected[idx].push(triple);
        }
    }
    let mut rows = Vec::new();
    for (probe, samples) in cfg.probes.iter().zip(collected) {
        let kinds = [
            (
                "cold_import",
                "latency",
                "ms",
                samples
                    .iter()
                    .map(|x| x[0] as f64 / 1e6)
                    .collect::<Vec<_>>(),
            ),
            (
                "post_import_rss",
                "rss_delta",
                "MiB",
                samples
                    .iter()
                    .map(|x| (x[2] as f64 - x[1] as f64) * page_size / 1048576.)
                    .collect(),
            ),
            (
                "post_import_rss",
                "rss_total",
                "MiB",
                samples
                    .iter()
                    .map(|x| x[2] as f64 * page_size / 1048576.)
                    .collect(),
            ),
        ];
        for (case, metric, unit, raw) in kinds {
            let mut ordered = raw.clone();
            ordered.sort_by(f64::total_cmp);
            let n = ordered.len();
            let value = (ordered[(n - 1) / 2] + ordered[n / 2]) / 2.;
            rows.push(json!({"case":case,"implementation":probe.name,"language":probe.language,"metric":metric,"unit":unit,"value":value,"samples":raw}));
        }
    }
    write(
        out,
        &json!({"schema_version":1,"benchmark":"import","environment":{"cpu_affinity":cfg.cpu,"page_size":page_size},
                      "parameters":{"runs":cfg.repeats},"rows":rows}),
    )
}
