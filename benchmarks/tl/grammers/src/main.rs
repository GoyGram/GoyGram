use grammers_tl_types::{
    Deserializable, Serializable,
    enums::{InputPeer, Updates, updates::State},
    functions::{messages::SendMessage, upload::SaveFilePart},
};
use serde_json::{Value, json};
use std::{env, fs, hint::black_box, time::Instant};

fn times<T>(n: usize, mut f: impl FnMut() -> T) -> Vec<f64> {
    (0..7)
        .map(|_| {
            let start = Instant::now();
            for _ in 0..n {
                black_box(f());
            }
            start.elapsed().as_secs_f64() * 1e9 / n as f64
        })
        .collect()
}

fn main() {
    let suite: Value =
        serde_json::from_str(&fs::read_to_string(env::args().nth(1).unwrap()).unwrap()).unwrap();
    let mut rows = Vec::new();
    for (label, q) in suite.as_object().unwrap() {
        let iterations = q["iterations"].as_u64().unwrap() as usize;
        let checked = hex::decode(q["bytes"].as_str().unwrap()).unwrap();
        let times = match q["constructor"].as_str().unwrap() {
            "send" => {
                let req = SendMessage {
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
                    message: q["text"].as_str().unwrap().to_string(),
                    random_id: 42,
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
                assert_eq!(req.to_bytes(), checked);
                times(iterations, || black_box(&req).to_bytes())
            }
            "upload" => {
                let req = SaveFilePart {
                    file_id: 123,
                    file_part: 0,
                    bytes: hex::decode(q["payload"].as_str().unwrap()).unwrap(),
                };
                assert_eq!(req.to_bytes(), checked);
                times(iterations, || black_box(&req).to_bytes())
            }
            "state" => {
                let State::State(value) = State::from_bytes(&checked).unwrap();
                assert_eq!((value.pts, value.seq), (17, 42));
                assert_eq!(State::State(value).to_bytes(), checked);
                times(iterations, || {
                    State::from_bytes(black_box(&checked)).unwrap()
                })
            }
            "sent" => {
                let Updates::UpdateShortSentMessage(value) = Updates::from_bytes(&checked).unwrap()
                else {
                    panic!("Incorrect reply");
                };
                assert_eq!((value.pts, value.id), (17, 42));
                assert_eq!(Updates::UpdateShortSentMessage(value).to_bytes(), checked);
                times(iterations, || {
                    Updates::from_bytes(black_box(&checked)).unwrap()
                })
            }
            _ => panic!("Unsupported TL constructor"),
        };
        rows.push(
            json!({"case":label,"library":"Grammers 0.12.0","language":"Rust","samples_ns":times}),
        );
    }
    println!("{}", json!(rows));
}
