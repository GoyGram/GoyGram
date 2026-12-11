use crate::{Result, command, write};
use rand::{SeedableRng, rngs::StdRng, seq::SliceRandom};
use serde::Deserialize;
use serde_json::json;
use std::{
    collections::BTreeMap,
    fs,
    path::{Path, PathBuf},
    time::Instant,
};

#[derive(Deserialize)]
struct Generator {
    client: String,
    command: Vec<String>,
    cwd: PathBuf,
    #[serde(default)]
    env: BTreeMap<String, String>,
    output: PathBuf,
    artifacts: Vec<PathBuf>,
}

#[derive(Deserialize)]
pub struct Config {
    cpu: Option<String>,
    repeats: usize,
    generators: Vec<Generator>,
}

pub fn run(config: Config, output: &Path) -> Result<()> {
    if config.repeats == 0 || config.generators.is_empty() {
        return Err("empty local schema configuration".into());
    }
    let mut random = StdRng::seed_from_u64(835);
    let mut rows = Vec::new();
    for repeat in 0..config.repeats {
        let mut order = config.generators.iter().collect::<Vec<_>>();
        order.shuffle(&mut random);
        for adapter in order {
            if adapter.artifacts.is_empty()
                || adapter.artifacts.iter().any(|path| {
                    path.is_absolute()
                        || path
                            .components()
                            .any(|c| c == std::path::Component::ParentDir)
                })
            {
                return Err("codegen artifact paths must be nonempty and relative".into());
            }
            fs::create_dir_all(&adapter.output)?;
            for relative in &adapter.artifacts {
                let path = adapter.output.join(relative);
                if path.is_file() {
                    fs::remove_file(path)?;
                }
            }
            let mut cmd = command(&adapter.command, config.cpu.as_deref())?;
            cmd.current_dir(&adapter.cwd).envs(&adapter.env);
            let started = Instant::now();
            let result = cmd.output()?;
            let generator_wall_ns = u64::try_from(started.elapsed().as_nanos())?;
            if !result.status.success() {
                return Err(format!(
                    "{} codegen: {}",
                    adapter.client,
                    String::from_utf8_lossy(&result.stderr)
                )
                .into());
            }
            let mut bytes = 0;
            for relative in &adapter.artifacts {
                let metadata = fs::metadata(adapter.output.join(relative))?;
                if !metadata.is_file() || metadata.len() == 0 {
                    return Err(format!(
                        "{} missing nonempty artifact: {relative:?}",
                        adapter.client
                    )
                    .into());
                }
                bytes += metadata.len();
            }
            rows.push(json!({
                "client": adapter.client,
                "repeat": repeat,
                "generator_wall_ns": generator_wall_ns,
                "artifact_bytes": bytes,
                "cpu": config.cpu,
            }));
        }
        write(output, &rows)?;
    }
    Ok(())
}
