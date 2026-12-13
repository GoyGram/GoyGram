mod codec;
#[path = "../../network/src/fixture.rs"]
#[allow(dead_code)]
mod fixture;

use codec::{Peer, Writer};
use fixture::{invalid, pattern, Fixture, REPLY_XOR};
use serde_json::{json, Value};
use std::{
    env, io,
    net::{Ipv4Addr, SocketAddrV4},
    sync::Arc,
    time::{Duration, Instant},
};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::TcpStream,
    runtime::Builder,
    sync::{mpsc, Barrier, Semaphore},
    task::JoinSet,
    time::timeout,
};

const CASES: &[(&str, usize, usize, usize, usize, u64)] = &[
    ("tcp-echo-32b-c1", 32, 32, 1, 1, 0),
    ("tcp-echo-256b-c1", 256, 256, 1, 1, 0),
    ("tcp-echo-4k-c1", 4096, 4096, 1, 1, 0),
    ("tcp-echo-64k-c1", 65536, 65536, 1, 1, 0),
    ("tcp-echo-1m-c1", 1 << 20, 1 << 20, 1, 1, 0),
    ("tcp-echo-256b-c8", 256, 256, 8, 1, 0),
    ("tcp-echo-256b-c32", 256, 256, 32, 1, 0),
    ("tcp-echo-64k-c8", 65536, 65536, 8, 1, 0),
    ("tcp-echo-64k-c32", 65536, 65536, 32, 1, 0),
    ("tcp-upload-256k-c8", 1 << 18, 32, 8, 1, 0),
    ("tcp-download-256k-c8", 32, 1 << 18, 8, 1, 0),
    ("tcp-echo-256b-four-links-c8", 256, 256, 8, 4, 0),
    ("tcp-echo-64k-four-links-c8", 65536, 65536, 8, 4, 0),
    ("tcp-echo-256b-5ms-c1", 256, 256, 1, 1, 5),
    ("tcp-echo-256b-20ms-c1", 256, 256, 1, 1, 20),
    ("tcp-echo-256b-20ms-c8", 256, 256, 8, 1, 20),
    ("tcp-echo-256b-20ms-c32", 256, 256, 32, 1, 20),
    ("tcp-echo-256b-20ms-four-links-c8", 256, 256, 8, 4, 20),
];

struct Client {
    peer: Peer,
    socket: TcpStream,
    writer: Writer,
    request: Arc<[u8]>,
    expected: Arc<[u8]>,
    window: usize,
}

impl Client {
    async fn start(
        peer: Peer,
        port: u16,
        request: Arc<[u8]>,
        expected: Arc<[u8]>,
        window: usize,
    ) -> io::Result<Self> {
        let mut socket = TcpStream::connect(SocketAddrV4::new(Ipv4Addr::LOCALHOST, port)).await?;
        socket.set_nodelay(true)?;
        let mut writer = peer.writer(request.len() + 8);
        socket.write_all(&writer.init_tag()).await?;
        Ok(Self {
            peer,
            socket,
            writer,
            request,
            expected,
            window,
        })
    }

    async fn run(mut self, count: usize, barrier: Arc<Barrier>) -> io::Result<(Vec<u64>, usize)> {
        let (mut read, mut write) = self.socket.into_split();
        let mut reader = self.peer.reader();
        let (tx, mut rx) = mpsc::channel(self.window);
        let permits = Semaphore::new(self.window);
        let mut high = 0;
        let mut request = vec![0; self.request.len() + 8];
        let mut scratch = vec![0; 65536];
        let mut latencies = Vec::with_capacity(count);

        barrier.wait().await;
        let send = async {
            for id in 1..=count as u64 {
                permits.acquire().await.map_err(io::Error::other)?.forget();
                high = high.max(self.window - permits.available_permits());
                let t = Instant::now();
                request[..8].copy_from_slice(&id.to_le_bytes());
                request[8..].copy_from_slice(&self.request);
                tx.send(t).await.map_err(io::Error::other)?;
                write.write_all(self.writer.encode(&request)).await?;
            }
            Ok::<(), io::Error>(())
        };
        let receive = async {
            for expected_id in 1..=count as u64 {
                let t = rx
                    .recv()
                    .await
                    .ok_or_else(|| invalid("missing request timestamp"))?;
                let id = loop {
                    if let Some(id) = reader.decode(&self.expected)? {
                        break id ^ REPLY_XOR;
                    }
                    let size = read.read(&mut scratch).await?;
                    if size == 0 {
                        return Err(invalid("fixture EOF before verified response"));
                    }
                    reader.append(&scratch[..size]);
                };
                if id != expected_id {
                    return Err(invalid("unexpected, duplicate or out-of-order reply"));
                }
                latencies.push(ns(t));
                permits.add_permits(1);
            }
            if !reader.is_empty() {
                return Err(invalid("extra bytes after all expected responses"));
            }
            Ok::<(), io::Error>(())
        };
        tokio::try_join!(send, receive)?;
        Ok((latencies, high))
    }
}

fn ns(t: Instant) -> u64 {
    t.elapsed().as_nanos().max(1).try_into().unwrap_or(u64::MAX)
}

fn quantile(sorted: &[u64], pct: usize) -> u64 {
    sorted[(sorted.len() * pct).div_ceil(100) - 1]
}

#[cfg(target_os = "linux")]
fn resource_usage() -> (u64, u64) {
    let mut usage = std::mem::MaybeUninit::<libc::rusage>::uninit();
    if unsafe { libc::getrusage(libc::RUSAGE_SELF, usage.as_mut_ptr()) } != 0 {
        return (0, 0);
    }
    let usage = unsafe { usage.assume_init() };
    let us = |v: libc::timeval| v.tv_sec as u64 * 1_000_000 + v.tv_usec as u64;
    (
        us(usage.ru_utime) + us(usage.ru_stime),
        usage.ru_maxrss as u64,
    )
}

#[cfg(not(target_os = "linux"))]
fn resource_usage() -> (u64, u64) {
    (0, 0)
}

fn run(peer: Peer, case: &str, count: usize) -> io::Result<Value> {
    let &(_, req, resp, window, links, delay) = CASES
        .iter()
        .find(|x| x.0 == case)
        .ok_or_else(|| invalid("unsupported benchmark case for TCP peer"))?;
    let fixture = Fixture::new()?;
    let (cpu_start, _) = resource_usage();
    let route = fixture.listen(req, resp, Duration::from_millis(delay), None)?;
    let request: Arc<[u8]> = pattern(req, 37).into();
    let response: Arc<[u8]> = pattern(resp, 193).into();
    let runtime = Builder::new_multi_thread()
        .worker_threads(
            std::thread::available_parallelism()
                .map_or(2, usize::from)
                .min(4),
        )
        .enable_all()
        .build()?;
    let (elapsed_ns, max_in_flight, mut samples) = runtime.block_on(async {
        let barrier = Arc::new(Barrier::new(links + 1));
        let mut workers = JoinSet::new();
        for ordinal in 0..links {
            let n = count / links + usize::from(ordinal < count % links);
            let conn = timeout(
                Duration::from_secs(10),
                Client::start(peer, route.port, request.clone(), response.clone(), window),
            )
            .await
            .map_err(io::Error::other)??;
            let gate = barrier.clone();
            workers.spawn(async move {
                timeout(Duration::from_secs(120), conn.run(n, gate))
                    .await
                    .map_err(io::Error::other)?
            });
        }
        let mut samples = Vec::with_capacity(links);
        let mut peak = 0;
        let t = Instant::now();
        barrier.wait().await;
        while let Some(result) = workers.join_next().await {
            let (s, high) = result.map_err(io::Error::other)??;
            samples.push(s);
            peak = peak.max(high);
        }
        let elapsed = ns(t);
        Ok::<_, io::Error>((
            elapsed,
            peak,
            samples.into_iter().flatten().collect::<Vec<_>>(),
        ))
    })?;
    let (cpu_end, peak_rss) = resource_usage();
    if samples.len() != count || samples.contains(&0) {
        return Err(invalid("driver did not verify every requested operation"));
    }
    samples.sort_unstable();
    let mut metrics = json!({
        "verified_bytes":count * (req + resp),
        "p50_ns":quantile(&samples, 50),
        "p95_ns":quantile(&samples, 95),
        "p99_ns":quantile(&samples, 99),
        "request_bytes":req,
        "response_bytes":resp,
        "connection_count":links,
        "configured_window_per_link":window,
        "max_in_flight_per_link":max_in_flight,
        "fixture_reply_delay_ms":delay,
    });
    if peak_rss > 0 {
        metrics["process_peak_rss_kib"] = json!(peak_rss);
        metrics["workload_process_cpu_us"] = json!(cpu_end.saturating_sub(cpu_start));
    }
    Ok(json!({"elapsed_ns":elapsed_ns, "operations":count, "metrics":metrics}))
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<_> = env::args().skip(1).collect();
    match args.as_slice() {
        [peer, mode] if mode == "LIST" => {
            Peer::parse(peer)?;
            println!("{}", json!(CASES.iter().map(|x| x.0).collect::<Vec<_>>()));
        }
        [peer, case, count] => {
            let count = count.parse::<usize>()?;
            if !(1..=1_000_000).contains(&count) {
                return Err(invalid("invalid repeat count").into());
            }
            println!("{}", run(Peer::parse(peer)?, case, count)?);
        }
        _ => {
            return Err(invalid(
                "usage: goy-bench-network-peers telegram-core|grammers LIST | CASE ITERATIONS",
            )
            .into())
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn verified_large_and_delayed_replies() {
        for peer in [Peer::Telegram, Peer::Grammers] {
            for case in ["tcp-echo-1m-c1", "tcp-echo-256b-20ms-four-links-c8"] {
                let value = run(peer, case, 16).unwrap();
                assert_eq!(value["operations"], 16);
                assert!(value["metrics"]["verified_bytes"].as_u64().unwrap() > 0);
            }
        }
    }
}
