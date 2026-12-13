use grammers_mtproto::{authentication::configure_loopback_fixture_rsa, mtp::Encrypted, transport::Intermediate};
use grammers_mtsender::{Sender, ServerAddr, connect};
use grammers_tl_types::{Deserializable, Serializable, enums::{Pong, updates::State}, functions::{Ping, updates::GetState}};
use num_bigint::BigUint;
use serde_json::{Value, json};
use std::{
    error::Error, fs, io::{BufRead, BufReader, Write}, net::{Ipv4Addr, SocketAddrV4},
    process::{Child, ChildStdin, ChildStdout, Command, Stdio}, time::{Duration, Instant},
};
use tokio::sync::oneshot::{self, error::TryRecvError};

type Result<T> = std::result::Result<T, Box<dyn Error + Send + Sync>>;
type Connection = Sender<Intermediate, Encrypted>;
const DELAYS: [u32; 3] = [0, 5, 20];
const WIDTHS: [usize; 4] = [1, 8, 20, 48];
const STATES: usize = 96;

struct Fixture {
    child: Child,
    input: ChildStdin,
    output: BufReader<ChildStdout>,
}

impl Fixture {
    fn start(executable: &str, delay: u32) -> Result<Self> {
        let mut child = Command::new(executable).args(["file-server", &delay.to_string()])
            .stdin(Stdio::piped()).stdout(Stdio::piped()).spawn()?;
        let input = child.stdin.take().ok_or("missing fixture input")?;
        let output = BufReader::new(child.stdout.take().ok_or("missing fixture output")?);
        Ok(Self { child, input, output })
    }

    fn line(&mut self) -> Result<String> {
        let mut text = String::new();
        if self.output.read_line(&mut text)? == 0 { return Err("fixture exited before reply".into()); }
        Ok(text)
    }

    fn route(&mut self) -> Result<SocketAddrV4> {
        let ep: Value = serde_json::from_str(&self.line()?)?;
        let addr: SocketAddrV4 = ep["address"].as_str().ok_or("missing fixture address")?.parse()?;
        if *addr.ip() != Ipv4Addr::LOCALHOST || ep["fixture_dh"] != "live" {
            return Err("only a loopback fixture with fresh DH is accepted".into());
        }
        let modulus = BigUint::parse_bytes(ep["modulus"].as_str().ok_or("missing modulus")?.as_bytes(), 16).ok_or("invalid modulus")?;
        if modulus.bits() != 2048 || u32::from_str_radix(ep["exponent"].as_str().ok_or("missing exponent")?, 16)? != 65537 {
            return Err("unexpected fixture RSA key shape".into());
        }
        configure_loopback_fixture_rsa(ep["fingerprint"].as_u64().ok_or("missing fingerprint")? as i64,
                                      modulus.to_str_radix(10), "65537".into());
        Ok(addr)
    }

    fn verified_count(&mut self) -> Result<usize> {
        self.input.write_all(b"stats\n")?;
        self.input.flush()?;
        Ok(self.line()?.trim().parse()?)
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn cases() -> Vec<(String, Option<usize>, u32)> {
    DELAYS.into_iter().flat_map(|delay| {
        std::iter::once((format!("fresh-ping/c1/{delay}ms"), None, delay))
            .chain(WIDTHS.into_iter().map(move |width| {
                (format!("state-burst/c{width}/{delay}ms"), Some(width), delay)
            }))
    }).collect()
}

async fn client(endpoint: SocketAddrV4) -> Result<Connection> {
    let sender = connect(Intermediate::new(), ServerAddr::Tcp { address: endpoint.into() }).await?;
    if sender.auth_key() == [0; 256] { return Err("fresh authorization failed".into()); }
    Ok(sender)
}

async fn state_burst(sender: &mut Connection, slots: usize, latencies: &mut Vec<u64>) -> Result<()> {
    for width in (0..STATES).step_by(slots).map(|offset| slots.min(STATES - offset)) {
        let mut pending = Vec::with_capacity(width);
        for _ in 0..width {
            let begin = Instant::now();
            let (tx, rx) = oneshot::channel();
            sender.enqueue_body(GetState {}.to_bytes(), tx);
            pending.push((rx, begin));
        }
        while !pending.is_empty() {
            sender.step().await?;
            let mut index = 0;
            while index < pending.len() {
                match pending[index].0.try_recv() {
                    Ok(result) => {
                        let decoded = State::from_bytes(&result?)?;
                        let elapsed = pending.swap_remove(index).1.elapsed().as_nanos() as u64;
                        let State::State(state) = decoded;
                        if (state.pts, state.qts, state.date, state.seq, state.unread_count) != (12, 4, 1797000000, 5, 0) {
                            return Err("fixture state fields did not match".into());
                        }
                        latencies.push(elapsed);
                    }
                    Err(TryRecvError::Empty) => index += 1,
                    Err(error) => return Err(error.into()),
                }
            }
        }
    }
    Ok(())
}

fn peak_rss() -> Result<u64> {
    let status = fs::read_to_string("/proc/self/status")?;
    let fields = status.lines().find(|line| line.starts_with("VmHWM:")).ok_or("missing RSS")?;
    Ok(fields.split_whitespace().nth(1).ok_or("missing RSS value")?.parse()?)
}

async fn worker() -> Result<()> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    if args.last().is_some_and(|last| last == "LIST") && args.len() <= 2 {
        println!("{}", json!(cases().into_iter().map(|(name, _, _)| name).collect::<Vec<_>>()));
        return Ok(());
    }
    let [fixture, case, count] = args.as_slice() else { return Err("expected fixture binary, CASE and ITERATIONS".into()); };
    let (_, slots, delay) = cases().into_iter().find(|entry| &entry.0 == case).ok_or("unknown case")?;
    let count: usize = count.parse()?;
    if count == 0 || count > 10_000 { return Err("invalid iteration count".into()); }
    let mut fixture = Fixture::start(fixture, delay)?;
    let address = fixture.route()?;
    let (elapsed, operations, metrics) = if let Some(slots) = slots {
        let mut sender = client(address).await?;
        let operations = count * STATES;
        let mut samples = Vec::with_capacity(operations);
        let mut elapsed = Duration::ZERO;
        for _ in 0..count {
            let start = Instant::now();
            state_burst(&mut sender, slots, &mut samples).await?;
            elapsed += start.elapsed();
        }
        if samples.len() != operations { return Err("RPC count did not match".into()); }
        let rss = peak_rss()?;
        sender.disconnect().await?;
        samples.sort_unstable();
        let percentile = |p: usize| samples[(p * samples.len()).div_ceil(100) - 1];
        (elapsed, operations, json!({"verified_rpcs": operations, "client_peak_rss_kib": rss,
                                  "rpc_p50_ns": percentile(50), "rpc_p95_ns": percentile(95)}))
    } else {
        let mut elapsed = Duration::ZERO;
        for index in 0..count {
            let start = Instant::now();
            let mut sender = client(address).await?;
            let expected = (index + 1) as i64;
            let Pong::Pong(reply) = sender.invoke(&Ping { ping_id: expected }).await?;
            elapsed += start.elapsed();
            if reply.ping_id != expected { return Err("fixture pong did not match".into()); }
            sender.disconnect().await?;
        }
        (elapsed, count, json!({"verified_rpcs": count, "client_peak_rss_kib": peak_rss()?}))
    };
    if fixture.verified_count()? != operations { return Err("fixture count did not match verified operations".into()); }
    println!("{}", json!({"elapsed_ns": elapsed.as_nanos(), "operations": operations, "metrics": metrics}));
    Ok(())
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    tokio::time::timeout(Duration::from_secs(50), worker()).await?
}
