mod cold;
mod ige;
mod imports;
mod samples;
mod schema;
mod stats;
mod tl;

use serde_json::Value;
use std::{error::Error, fs, path::Path, process::Command};

type Result<T> = std::result::Result<T, Box<dyn Error>>;

fn read<T: serde::de::DeserializeOwned>(path: &str) -> Result<T> {
    Ok(serde_json::from_slice(&fs::read(path)?)?)
}

fn write(path: &Path, value: &impl serde::Serialize) -> Result<()> {
    let temporary = path.with_extension("tmp");
    fs::write(&temporary, serde_json::to_vec_pretty(value)?)?;
    fs::rename(temporary, path)?;
    Ok(())
}

fn command(args: &[String], cpu: Option<&str>) -> Result<Command> {
    let (program, tail) = args.split_first().ok_or("empty command")?;
    let mut command = if let Some(cpu) = cpu {
        let mut c = Command::new("taskset");
        c.args(["-c", cpu, program]);
        c
    } else {
        Command::new(program)
    };
    command.args(tail);
    Ok(command)
}

fn child_json(mut child: Command) -> Result<Value> {
    let output = child.output()?;
    if !output.status.success() {
        return Err(format!("{child:?}: {}", String::from_utf8_lossy(&output.stderr)).into());
    }
    let stdout = String::from_utf8(output.stdout)?;
    Ok(serde_json::from_str(
        stdout.lines().last().ok_or("missing worker result")?,
    )?)
}

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    match args.as_slice() {
        [mode, configuration, output] if mode == "schema" => {
            schema::run(read(configuration)?, Path::new(output))
        }
        [mode, configuration, output] if mode == "cold" => {
            cold::run(read(configuration)?, Path::new(output))
        }
        [mode, configuration, output] if mode == "tl" => {
            tl::run(read(configuration)?, Path::new(output))
        }
        [mode, configuration, output] if mode == "samples" => {
            samples::run(read(configuration)?, Path::new(output))
        }
        [mode, configuration, output] if mode == "imports" => {
            imports::run(read(configuration)?, Path::new(output))
        }
        [mode, configuration, output] if mode == "ige" => {
            ige::run(read(configuration)?, Path::new(output))
        }
        [mode, configuration, output] if mode == "stats" => {
            stats::run(read(configuration)?, Path::new(output))
        }
        _ => Err("usage: goy-bench cold|tl|samples|imports|ige|schema|stats CONFIG.json OUTPUT".into()),
    }
}
