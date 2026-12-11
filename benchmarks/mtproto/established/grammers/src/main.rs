use grammers_mtproto::{authentication::configure_loopback_fixture_rsa, transport::Intermediate};
use grammers_mtsender::{ServerAddr, connect};
use grammers_tl_types::{Deserializable, Serializable, enums::updates::State, functions::updates::GetState};
use num_bigint::BigUint;
use serde_json::{Value, json};
use std::{error::Error, net::{Ipv4Addr, SocketAddrV4}, time::{Duration, Instant}};
use tokio::sync::oneshot::{self, error::TryRecvError};

type Result<T> = std::result::Result<T, Box<dyn Error + Send + Sync>>;

async fn worker() -> Result<()> {
    let args = std::env::args().skip(1).collect::<Vec<_>>();
    let [endpoint, slots, calls] = args.as_slice() else { return Err("expected endpoint, concurrency and count".into()); };
    let slots: usize = slots.parse()?;
    let calls: usize = calls.parse()?;
    assert!(calls >= slots && slots > 0);
    let ep: Value = serde_json::from_str(endpoint)?;
    let addr: SocketAddrV4 = ep["address"].as_str().ok_or("missing address")?.parse()?;
    assert_eq!(*addr.ip(), Ipv4Addr::LOCALHOST);
    let modulus = BigUint::parse_bytes(ep["modulus"].as_str().ok_or("missing modulus")?.as_bytes(), 16).ok_or("bad modulus")?;
    assert_eq!(modulus.bits(), 2048);
    assert_eq!(u32::from_str_radix(ep["exponent"].as_str().ok_or("missing exponent")?, 16)?, 65537);
    configure_loopback_fixture_rsa(ep["fingerprint"].as_u64().ok_or("missing fingerprint")? as i64, modulus.to_str_radix(10), "65537".into());
    let auth_start = Instant::now();
    let mut sender = connect(Intermediate::new(), ServerAddr::Tcp { address: addr.into() }).await?;
    let auth_ns = auth_start.elapsed().as_nanos();
    let mut latencies = Vec::with_capacity(calls);
    let started = Instant::now();
    for width in (0..calls).step_by(slots).map(|i|slots.min(calls - i)) {
        let mut pending = Vec::with_capacity(width);
        for _ in 0..width {
            let begin = Instant::now();
            let (tx, rx) = oneshot::channel();
            sender.enqueue_body(GetState {}.to_bytes(), tx);
            pending.push((rx, begin));
        }
        while !pending.is_empty() {
            sender.step().await?;
            let mut i = 0;
            while i < pending.len() {
                match pending[i].0.try_recv() {
                    Ok(result) => {
                        let State::State(r) = State::from_bytes(&result?)?;
                        assert_eq!((r.pts, r.qts, r.date, r.seq, r.unread_count), (12, 4, 1797000000, 5, 0));
                        latencies.push(pending.swap_remove(i).1.elapsed().as_nanos());
                    }
                    Err(TryRecvError::Empty) => i += 1,
                    Err(e) => return Err(e.into()),
                }
            }
        }
    }
    let elapsed_ns = started.elapsed().as_nanos();
    sender.disconnect().await?;
    println!("{}", json!({"auth_ns":auth_ns,"elapsed_ns":elapsed_ns,"latencies_ns":latencies,"calls":calls}));
    Ok(())
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    tokio::time::timeout(Duration::from_secs(50), worker()).await?
}
