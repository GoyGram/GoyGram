use crate::{Result, child_json, command, write};
use flate2::{Compression, write::GzEncoder};
use rand::{SeedableRng, rngs::StdRng, seq::SliceRandom};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    fs::{self, File},
    io::{BufRead, BufReader, Write},
    net::SocketAddr,
    path::Path,
    process::{Child, ChildStdin, ChildStdout, Stdio},
    time::Instant,
};

#[derive(Deserialize)]
struct Adapter {
    name: String,
    command: Vec<String>,
    profiles: Vec<String>,
}

#[derive(Deserialize)]
pub struct Config {
    server: Vec<String>,
    client_cpu: Option<String>,
    server_cpu: Option<String>,
    repeats: usize,
    server_dh_pool: Option<usize>,
    timeout_secs: Option<u64>,
    delays_ms: Vec<u64>,
    profiles: Vec<String>,
    adapters: Vec<Adapter>,
}

struct Fixture {
    child: Child,
    stdin: ChildStdin,
    stdout: BufReader<ChildStdout>,
}

impl Fixture {
    fn read_line(&mut self) -> Result<String> {
        let mut line = String::new();
        if self.stdout.read_line(&mut line)? == 0 {
            return Err("fixture closed unexpectedly".into());
        }
        Ok(line)
    }

    fn count(&mut self) -> Result<u64> {
        writeln!(&mut self.stdin, "stats")?;
        self.stdin.flush()?;
        Ok(self.read_line()?.trim().parse()?)
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn calls(profile: &str) -> Result<u64> {
    match profile {
        "ping" | "state" | "send" | "upload" => Ok(1),
        "dialog" => Ok(2),
        "batch" => Ok(5),
        "file" => Ok(8),
        _ => Err(format!("unknown profile {profile}").into()),
    }
}

pub fn run(config: Config, output: &Path) -> Result<()> {
    if config.repeats == 0 || config.delays_ms.is_empty() || config.profiles.is_empty() {
        return Err("empty cold benchmark configuration".into());
    }
    if config.client_cpu.is_some() && config.client_cpu == config.server_cpu {
        return Err("pin the client and fixture to different processors".into());
    }
    let timeout_secs = config.timeout_secs.unwrap_or(40);
    if timeout_secs == 0 {
        return Err("cold worker timeout must be positive".into());
    }
    let mut random = StdRng::seed_from_u64(835);
    let mut rows = Vec::new();
    let mut failures = Vec::new();
    for delay in config.delays_ms {
        for profile in &config.profiles {
            let expected = calls(profile)?;
            let participants = config
                .adapters
                .iter()
                .filter(|a| a.profiles.contains(profile))
                .collect::<Vec<_>>();
            if participants.len() < 2 {
                return Err(
                    format!("at least two compatible SDKs are required for {profile}").into(),
                );
            }
            let mut server = command(&config.server, config.server_cpu.as_deref())?;
            server.args(["server", &delay.to_string()]);
            if let Some(pool) = config.server_dh_pool {
                let minimum = config
                    .repeats
                    .checked_mul(participants.len())
                    .ok_or("sample count overflow")?;
                if pool < minimum || pool > 10_000 {
                    return Err(
                        "fixture DH pool must cover every sample and contain at most 10000 entries"
                            .into(),
                    );
                }
                server.arg(pool.to_string());
            }
            let mut child = server
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .spawn()?;
            let (stdin, stdout) = (
                child.stdin.take().unwrap(),
                BufReader::new(child.stdout.take().unwrap()),
            );
            let mut fixture = Fixture {
                child,
                stdin,
                stdout,
            };
            let endpoint: Value = serde_json::from_str(&fixture.read_line()?)?;
            let address = endpoint["address"]
                .as_str()
                .ok_or("fixture omitted address")?
                .parse::<SocketAddr>()?;
            if !address.ip().is_loopback() {
                return Err("fixture must be local loopback".into());
            }
            let fixture_dh = endpoint["fixture_dh"].as_str().unwrap_or("live");
            let expected_fixture_dh = if config.server_dh_pool.is_some() {
                "one_time_server_public_precomputed"
            } else {
                "live"
            };
            if fixture_dh != expected_fixture_dh {
                return Err("fixture DH mode does not match runner configuration".into());
            }
            let endpoint = serde_json::to_string(&endpoint)?;
            for repeat in 0..config.repeats {
                let mut order = participants.clone();
                order.shuffle(&mut random);
                for client in order {
                    let before = fixture.count()?;
                    let args = client
                        .command
                        .iter()
                        .map(|s| {
                            s.replace("{endpoint}", &endpoint)
                                .replace("{profile}", profile)
                        })
                        .collect::<Vec<_>>();
                    let mut timed = vec!["timeout".to_string(), timeout_secs.to_string()];
                    timed.extend_from_slice(&args);
                    let worker = command(&timed, config.client_cpu.as_deref())?;
                    let started = Instant::now();
                    let result = child_json(worker);
                    let process_wall_ns = u64::try_from(started.elapsed().as_nanos())?;
                    let mut r = match result {
                        Ok(value) => value,
                        Err(error) => {
                            let explanation = error.to_string();
                            let reason = if explanation.to_lowercase().contains("nonce hash")
                                || explanation.contains("new_nonce_hash")
                            {
                                "SDK rejected authentication nonce hash"
                            } else if explanation.to_lowercase().contains("timeout") {
                                "worker exit or timeout"
                            } else {
                                "worker did not complete the verified workload"
                            };
                            eprintln!(
                                "{} {profile}/{delay} sample {repeat}: {reason}",
                                client.name
                            );
                            failures.push(json!({"client":client.name,"profile":profile,"delay_ms":delay,"repeat":repeat,
                                                 "reason":reason,"accepted_calls":fixture.count()?.saturating_sub(before)}));
                            continue;
                        }
                    };
                    if let Some(array) = r.as_array_mut() {
                        if array.len() != 1 {
                            return Err("expected exactly one new session per worker".into());
                        }
                        r = array.pop().unwrap();
                    }
                    let native = r["handshake_ns"].as_u64().ok_or("missing handshake span")?;
                    let total = r["ready_ns"].as_u64().ok_or("missing cold workload span")?;
                    let consumed = fixture
                        .count()?
                        .checked_sub(before)
                        .ok_or("fixture count decreased")?;
                    if native == 0
                        || total <= native
                        || process_wall_ns < total
                        || r["calls"].as_u64() != Some(expected)
                        || consumed != if profile == "ping" { 0 } else { expected }
                    {
                        return Err(format!("{} produced an invalid sample for {profile}: {r} ({consumed} fixture calls)", client.name).into());
                    }
                    let row = r.as_object_mut().ok_or("invalid worker result")?;
                    for (key, value) in [
                        ("process_wall_ns", json!(process_wall_ns)),
                        ("fixture_dh", json!(fixture_dh)),
                        ("profile", json!(profile)),
                        ("client", json!(client.name)),
                        ("delay_ms", json!(delay)),
                        ("repeat", json!(repeat)),
                        ("client_cpu", json!(config.client_cpu)),
                        ("server_cpu", json!(config.server_cpu)),
                    ] {
                        row.insert(key.into(), value);
                    }
                    rows.push(r);
                }
            }
            let temp = output.with_extension("tmp");
            let mut encoder = GzEncoder::new(File::create(&temp)?, Compression::default());
            serde_json::to_writer(&mut encoder, &rows)?;
            encoder.finish()?;
            fs::rename(temp, output)?;
            write(&output.with_extension("failures.json"), &failures)?;
            eprintln!("{profile}: {delay} ms, {} SDKs", participants.len());
        }
    }
    Ok(())
}
