use serde_json::{Value, json};
use std::{error::Error, fs, io::{BufRead, BufReader, Write}, net::SocketAddr, path::Path, process::{Child, ChildStdin, ChildStdout, Command, Stdio}, time::Instant};

type Result<T> = std::result::Result<T, Box<dyn Error + Send + Sync>>;

struct Fixture {
    child: Child,
    input: ChildStdin,
    output: BufReader<ChildStdout>,
}

impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Fixture {
    fn read(&mut self) -> Result<String> {
        let mut line = String::new();
        assert!(self.output.read_line(&mut line)? > 0, "fixture stopped");
        Ok(line)
    }

    fn count(&mut self) -> Result<u64> {
        writeln!(self.input, "stats")?;
        self.input.flush()?;
        Ok(self.read()?.trim().parse()?)
    }
}

fn write(path: &Path, result: &Value) -> Result<()> {
    fs::write(path.with_extension("tmp"), serde_json::to_vec(result)?)?;
    fs::rename(path.with_extension("tmp"), path)?;
    Ok(())
}

fn main() -> Result<()> {
    let args = std::env::args().skip(1).collect::<Vec<_>>();
    let [cfg, out] = args.as_slice() else { return Err("expected config and output".into()); };
    let cfg: Value = serde_json::from_slice(&fs::read(cfg)?)?;
    let c = |v: &str| cfg[v].as_str().unwrap();
    let n = |v: &str| cfg[v].as_u64().unwrap();
    let repeats = n("repeats");
    let calls = n("calls");
    let mut rows = Vec::new();
    let mut failures = Vec::new();
    for delay in cfg["delay_ms"].as_array().unwrap() {
        let mut child = Command::new("taskset").args(["-c", c("fixture_cpu"), c("fixture"), "server", &delay.to_string()])
            .stdin(Stdio::piped()).stdout(Stdio::piped()).spawn()?;
        let mut fixture = Fixture {
            input: child.stdin.take().unwrap(),
            output: BufReader::new(child.stdout.take().unwrap()),
            child,
        };
        let endpoint = fixture.read()?;
        let check: Value = serde_json::from_str(&endpoint)?;
        assert!(check["address"].as_str().unwrap().parse::<SocketAddr>()?.ip().is_loopback());
        for slots in cfg["slots"].as_array().unwrap() {
            let case = format!("get-state/c{slots}/{delay}ms");
            for repeat in 0..repeats {
                let clients = cfg["adapters"].as_array().unwrap();
                assert_eq!(clients.len(), 2);
                for rank in 0..clients.len() {
                    let idx = (rank + repeat as usize) % clients.len();
                    let client = &clients[idx];
                    let name = client["label"].as_str().unwrap();
                    let argv = client["command"].as_array().unwrap().iter().map(|x| x.as_str().unwrap());
                    let before = fixture.count()?;
                    let start = Instant::now();
                    let output = Command::new("taskset").args(["-c", c("client_cpu"), "env", "-i",
                        "PATH=/usr/bin:/bin", "LANG=C.UTF-8", "NO_PROXY=127.0.0.1,localhost",
                        "PYTHONHASHSEED=0", "timeout", "60"])
                        .args(argv).args([endpoint.trim(), &slots.to_string(), &calls.to_string()]).output()?;
                    let process_ns = start.elapsed().as_nanos();
                    let accepted = fixture.count()?.checked_sub(before).ok_or("fixture count decreased")?;
                    if !output.status.success() {
                        failures.push(json!({"case":case,"repeat":repeat,"client":name,"order":rank,
                            "status":output.status.code(),"stderr":String::from_utf8_lossy(&output.stderr),"accepted":accepted}));
                        eprintln!("{case} {repeat} {name}: worker failed, accepted {accepted}");
                        continue;
                    }
                    let r: Value = serde_json::from_slice(&output.stdout)?;
                    let elapsed = r["elapsed_ns"].as_u64().unwrap();
                    let auth = r["auth_ns"].as_u64().unwrap();
                    let latencies = r["latencies_ns"].as_array().unwrap();
                    assert_eq!(accepted, calls);
                    assert_eq!(r["calls"].as_u64(), Some(calls));
                    assert_eq!(latencies.len(), calls as usize);
                    assert!(elapsed > 0 && auth > 0 && u128::from(elapsed) + u128::from(auth) <= process_ns);
                    assert!(latencies.iter().all(|v| v.as_u64().is_some_and(|x| x > 0 && x <= elapsed)));
                    rows.push(json!({"case":case,"repeat":repeat,"client":name,"order":rank,
                        "slots":slots,"delay_ms":delay,"elapsed_ns":elapsed,"auth_ns":auth,
                        "latencies_ns":latencies,"accepted":accepted,"response_bytes":24*calls,
                        "client_cpu":c("client_cpu"),"server_cpu":c("fixture_cpu"),"process_ns":process_ns}));
                }
                write(Path::new(out), &json!(rows))?;
                write(&Path::new(out).with_extension("failures.json"), &json!(failures))?;
            }
            eprintln!("{case}: completed {repeats} paired attempts");
        }
    }
    Ok(())
}
