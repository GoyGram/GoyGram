use grammers_mtproto::{authentication::configure_loopback_fixture_rsa, transport::Intermediate};
use grammers_mtsender::{Sender, ServerAddr, connect};
use grammers_tl_types::{
    enums::{InputPeer, Pong, Updates, updates::State},
    functions::{Ping, messages::SendMessage, updates::GetState, upload::SaveFilePart},
};
use num_bigint::BigUint;
use serde_json::{Value, json};
use sha3::{
    Shake256,
    digest::{ExtendableOutput, Update, XofReader},
};
use std::{
    error::Error,
    net::{Ipv4Addr, SocketAddrV4},
    time::{Duration, Instant},
};

type AnyError = Box<dyn Error + Send + Sync>;

async fn first_rpc(
    sender: &mut Sender<Intermediate, grammers_mtproto::mtp::Encrypted>,
    profile: &str,
    message: String,
    bytes: Vec<u8>,
) -> Result<(), AnyError> {
    match profile {
        "ping" => {
            let Pong::Pong(pong) = sender.invoke(&Ping { ping_id: 1 }).await?;
            assert_eq!(pong.ping_id, 1);
        }
        "state" => {
            let State::State(r) = sender.invoke(&GetState {}).await?;
            assert_eq!(
                (r.pts, r.qts, r.date, r.seq, r.unread_count),
                (12, 4, 1797000000, 5, 0)
            );
        }
        "send" => {
            let q = SendMessage {
                no_webpage: false,
                silent: false,
                background: false,
                clear_draft: false,
                noforwards: false,
                update_stickersets_order: false,
                invert_media: false,
                allow_paid_floodskip: false,
                peer: InputPeer::PeerSelf,
                reply_to: None,
                message,
                random_id: 1,
                reply_markup: None,
                entities: None,
                schedule_date: None,
                schedule_repeat_period: None,
                send_as: None,
                quick_reply_shortcut: None,
                effect: None,
                allow_paid_stars: None,
                suggested_post: None,
                rich_message: None,
            };
            let Updates::UpdateShortSentMessage(r) = sender.invoke(&q).await? else {
                return Err("expected updateShortSentMessage".into());
            };
            assert_eq!(
                (r.id, r.pts, r.pts_count, r.date, r.out),
                (1, 1, 1, 1797000000, true)
            );
        }
        "upload" => assert!(
            sender
                .invoke(&SaveFilePart {
                    file_id: 123,
                    file_part: 0,
                    bytes
                })
                .await?
        ),
        _ => return Err("invalid profile".into()),
    }
    Ok(())
}

async fn bench() -> Result<(), AnyError> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [endpoint, case] = &args[..] else {
        return Err(
            "usage: g35-grammers-cold ENDPOINT_JSON N|ping|state|send|upload|dialog".into(),
        );
    };
    let ep: Value = serde_json::from_str(endpoint)?;
    let addr: SocketAddrV4 = ep["address"]
        .as_str()
        .ok_or("missing fixture address")?
        .parse()?;
    if *addr.ip() != Ipv4Addr::LOCALHOST {
        return Err("fixture must be 127.0.0.1".into());
    }
    let modulus = BigUint::parse_bytes(
        ep["modulus"]
            .as_str()
            .ok_or("missing RSA modulus")?
            .as_bytes(),
        16,
    )
    .ok_or("invalid RSA modulus")?;
    let exponent = BigUint::parse_bytes(
        ep["exponent"]
            .as_str()
            .ok_or("missing RSA exponent")?
            .as_bytes(),
        16,
    )
    .ok_or("invalid RSA exponent")?;
    if modulus.bits() != 2048 || exponent != 65537u32.into() {
        return Err("unexpected fixture RSA key format".into());
    }
    let fingerprint = ep["fingerprint"]
        .as_u64()
        .ok_or("missing fixture RSA fingerprint")? as i64;
    configure_loopback_fixture_rsa(
        fingerprint,
        modulus.to_str_radix(10),
        exponent.to_str_radix(10),
    );
    let old_format = case.parse::<usize>().ok();
    let n = old_format.unwrap_or(1);
    let profile = old_format.map(|_| "ping").unwrap_or(case.as_str());
    if n == 0 {
        return Err("N must be positive".into());
    }
    let mut out = Vec::with_capacity(n);
    for _ in 0..n {
        let message = "telegram loopback ".repeat(8);
        let bytes = if profile == "upload" {
            let mut shake = Shake256::default();
            shake.update(&[0]);
            let mut bytes = vec![0; 32768];
            shake.finalize_xof().read(&mut bytes);
            bytes
        } else {
            Vec::new()
        };
        let start = Instant::now();
        let mut sender = connect(
            Intermediate::new(),
            ServerAddr::Tcp {
                address: addr.into(),
            },
        )
        .await?;
        let handshake = start.elapsed().as_nanos();
        let calls = if profile == "dialog" {
            first_rpc(&mut sender, "state", String::new(), Vec::new()).await?;
            first_rpc(&mut sender, "send", message, bytes).await?;
            2
        } else {
            first_rpc(&mut sender, profile, message, bytes).await?;
            1
        };
        let ready = start.elapsed().as_nanos();
        sender.disconnect().await?;
        out.push(json!({"handshake_ns": handshake, "ready_ns": ready, "calls": calls}));
    }
    println!(
        "{}",
        if old_format.is_some() {
            json!(out)
        } else {
            out.remove(0)
        }
    );
    Ok(())
}
#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<(), AnyError> {
    tokio::time::timeout(Duration::from_secs(20), bench()).await?
}
