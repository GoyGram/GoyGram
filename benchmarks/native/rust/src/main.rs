use aes_gcm::{Aes256Gcm, KeyInit, aead::Aead};
use ring::aead::{AES_256_GCM, Aad, LessSafeKey, Nonce, UnboundKey};
use serde_json::json;
use std::{env, hint::black_box, time::Instant};

const EXPECTED: &str = "cea7403d4d606b6e074ec5d3baf39d18d0d1c8a799996bf0265b98b5d48ab919";

#[allow(clippy::large_enum_variant)]
enum Cipher {
    Ring(LessSafeKey),
    RustCrypto(Aes256Gcm),
}

impl Cipher {
    fn new(label: &str, key: &[u8; 32]) -> Self {
        match label {
            "rust_ring" => Self::Ring(LessSafeKey::new(UnboundKey::new(&AES_256_GCM, key).unwrap())),
            "rust_aes_gcm" => Self::RustCrypto(Aes256Gcm::new_from_slice(key).unwrap()),
            _ => unreachable!(),
        }
    }

    fn seal(&self, nonce: [u8; 12], data: &[u8]) -> Vec<u8> {
        match self {
            Self::Ring(key) => {
                let mut out = Vec::with_capacity(data.len() + AES_256_GCM.tag_len());
                out.extend_from_slice(data);
                key.seal_in_place_append_tag(Nonce::assume_unique_for_key(nonce), Aad::empty(), &mut out).unwrap();
                out
            }
            Self::RustCrypto(key) => key.encrypt(&nonce.into(), data).unwrap(),
        }
    }

    fn open(&self, nonce: [u8; 12], data: &[u8]) -> Result<Vec<u8>, ()> {
        match self {
            Self::Ring(key) => {
                let mut out = data.to_vec();
                let plaintext_len = key.open_in_place(Nonce::assume_unique_for_key(nonce), Aad::empty(), &mut out).map_err(|_| ())?.len();
                out.truncate(plaintext_len);
                Ok(out)
            }
            Self::RustCrypto(key) => key.decrypt(&nonce.into(), data).map_err(|_| ()),
        }
    }
}

fn count(name: &str, fallback: usize) -> usize {
    let n = env::var(name).map_or(fallback, |value| value.parse().unwrap());
    assert!(n > 0, "{name} must be positive");
    n
}

fn nonce(sequence: u64) -> [u8; 12] {
    let mut bytes = [0; 12];
    bytes[4..].copy_from_slice(&sequence.to_be_bytes());
    bytes
}

fn main() {
    let labels = ["rust_aes_gcm", "rust_ring"];
    let key = [0u8; 32];
    for label in labels {
        let cipher = Cipher::new(label, &key);
        let kat = cipher.seal(nonce(0), &[0u8; 16]);
        assert_eq!(hex::encode(&kat), EXPECTED);
        assert_eq!(cipher.open(nonce(0), &kat).unwrap(), [0u8; 16]);
        let mut corrupt = kat;
        corrupt[31] ^= 1;
        assert!(cipher.open(nonce(0), &corrupt).is_err());
    }
    let samples = count("BENCH_SAMPLES", 5);
    let mut results = Vec::new();
    let sizes = env::var("BENCH_BYTES").unwrap_or_else(|_| "256,4096,65536".into());
    for size in sizes.split(',').map(|size| size.parse::<usize>().unwrap()) {
        assert!(size > 0);
        let plain = vec![0x42; size];
        let iterations = count("BENCH_ITERS", (1_048_576 / size).max(32));
        let fixtures = labels.map(|label| Cipher::new(label, &key).seal(nonce(1), &plain));
        assert_eq!(fixtures[0], fixtures[1]);
        for label in labels {
            let cipher = Cipher::new(label, &key);
            let sealed = &fixtures[0];
            assert_eq!(cipher.open(nonce(1), sealed).unwrap(), plain);
            for (mode, fresh) in [("fresh", true), ("reused", false)] {
                for (operation, encrypt) in [("encrypt", true), ("decrypt", false)] {
                    let mut sequence = 2u64;
                    let mut run = |n| {
                        for _ in 0..n {
                            let current = fresh.then(|| Cipher::new(label, black_box(&key)));
                            let context = current.as_ref().unwrap_or(&cipher);
                            let out = if encrypt {
                                let unique = nonce(sequence);
                                sequence += 1;
                                context.seal(unique, black_box(&plain))
                            } else {
                                context.open(nonce(1), black_box(sealed)).unwrap()
                            };
                            black_box(out);
                        }
                    };
                    run(iterations.min(100));
                    let rates: Vec<_> = (0..samples).map(|_| {
                        let start = Instant::now();
                        run(iterations);
                        start.elapsed().as_secs_f64() * 1e9 / iterations as f64
                    }).collect();
                    results.push(json!({"implementation":label,"mode":mode,"operation":operation,
                                        "bytes":size,"iterations":iterations,"ns_per_op":rates}));
                }
            }
        }
    }
    println!("{}", json!({"results":results,"versions":{"rust_aes_gcm":"0.11.1","rust_ring":"0.17.14"}}));
}
