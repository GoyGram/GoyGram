use aes_gcm::{aead::Aead, Aes256Gcm, KeyInit};
use serde_json::json;
use std::{env, hint::black_box, time::Instant};

fn main() {
    let key = [0u8; 32];
    let nonce = (&[0u8; 12]).into();
    let cipher = Aes256Gcm::new((&key).into());
    let kat = cipher.encrypt(nonce, &[0u8; 16][..]).unwrap();
    assert_eq!(hex::encode(&kat), "cea7403d4d606b6e074ec5d3baf39d18d0d1c8a799996bf0265b98b5d48ab919");
    let mut corrupt = kat;
    corrupt[31] ^= 1;
    assert!(cipher.decrypt(nonce, &corrupt[..]).is_err());
    let samples: usize = env::var("BENCH_SAMPLES").map_or(5, |v| v.parse().unwrap());
    let mut results = Vec::new();
    for size in env::var("BENCH_BYTES").unwrap_or_else(|_| "256,4096,65536".into()).split(',').map(|s| s.parse::<usize>().unwrap()) {
        let plain = vec![0; size];
        let sealed = cipher.encrypt(nonce, &plain[..]).unwrap();
        assert_eq!(cipher.decrypt(nonce, &sealed[..]).unwrap(), plain);
        let iterations: u64 = env::var("BENCH_ITERS").map_or_else(|_| (1_048_576 / size).max(32) as u64, |v| v.parse().unwrap());
        for mode in ["fresh", "reused"] {
            for operation in ["encrypt", "decrypt"] {
                let mut rates = Vec::new();
                for _ in 0..samples {
                    let start = Instant::now();
                    for _ in 0..iterations {
                        let current = if mode == "fresh" { Some(Aes256Gcm::new(black_box((&key).into()))) } else { None };
                        let context = current.as_ref().unwrap_or(&cipher);
                        let out = if operation == "encrypt" {
                            context.encrypt(nonce, black_box(&plain[..])).unwrap()
                        } else {
                            context.decrypt(nonce, black_box(&sealed[..])).unwrap()
                        };
                        black_box(out);
                    }
                    rates.push(start.elapsed().as_secs_f64() * 1e9 / iterations as f64);
                }
                results.push(json!({"implementation":"rust_aes_gcm","mode":mode,"operation":operation,"bytes":size,"iterations":iterations,"ns_per_op":rates}));
            }
        }
    }
    println!("{}", json!({"results":results}));
}
