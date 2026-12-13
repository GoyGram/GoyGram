use pyo3::prelude::*;
use pyo3::types::PyModule;

pub(crate) mod crypto;
pub(crate) mod dh;
pub(crate) mod engine;
pub(crate) mod files;
pub(crate) mod schema;
pub(crate) mod store;

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<engine::_SecretEngine>()?;
    m.add_class::<files::_SecretDiskFile>()?;
    m.add_function(wrap_pyfunction!(schema::load_secret_schema_tl, m)?)?;
    m.add_function(wrap_pyfunction!(schema::secret_schema_info, m)?)?;
    m.add_function(wrap_pyfunction!(schema::secret_serialize, m)?)?;
    m.add_function(wrap_pyfunction!(schema::secret_deserialize, m)?)?;
    m.add_function(wrap_pyfunction!(files::secret_file_encrypt_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(files::secret_file_decrypt_bytes, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::crypto::{
        file_key_fingerprint, key_fingerprint, open_e2e_into, seal_e2e_into, visual_fingerprint,
    };
    use super::dh::{dh_accept, dh_compute_shared, dh_generate_keypair, validate_dh_group};
    use super::schema::{SecretSchema, BOOTSTRAP_SECRET_TL};
    use super::store::{PersistedChat, PersistedDh, SecretStore};
    use crate::aes_ige::{aes_ige_in_place_prepared, prepare_schedule};
    use zeroize::Zeroizing;

    const TELEGRAM_P: [u8; 256] = [
        0xc7, 0x1c, 0xae, 0xb9, 0xc6, 0xb1, 0xc9, 0x04, 0x8e, 0x6c, 0x52, 0x2f, 0x70, 0xf1, 0x3f, 0x73,
        0x98, 0x0d, 0x40, 0x23, 0x8e, 0x3e, 0x21, 0xc1, 0x49, 0x34, 0xd0, 0x37, 0x56, 0x3d, 0x93, 0x0f,
        0x48, 0x19, 0x8a, 0x0a, 0xa7, 0xc1, 0x40, 0x58, 0x22, 0x94, 0x93, 0xd2, 0x25, 0x30, 0xf4, 0xdb,
        0xfa, 0x33, 0x6f, 0x6e, 0x0a, 0xc9, 0x25, 0x13, 0x95, 0x43, 0xae, 0xd4, 0x4c, 0xce, 0x7c, 0x37,
        0x20, 0xfd, 0x51, 0xf6, 0x94, 0x58, 0x70, 0x5a, 0xc6, 0x8c, 0xd4, 0xfe, 0x6b, 0x6b, 0x13, 0xab,
        0xdc, 0x97, 0x46, 0x51, 0x29, 0x69, 0x32, 0x84, 0x54, 0xf1, 0x8f, 0xaf, 0x8c, 0x59, 0x5f, 0x64,
        0x24, 0x77, 0xfe, 0x96, 0xbb, 0x2a, 0x94, 0x1d, 0x5b, 0xcd, 0x1d, 0x4a, 0xc8, 0xcc, 0x49, 0x88,
        0x07, 0x08, 0xfa, 0x9b, 0x37, 0x8e, 0x3c, 0x4f, 0x3a, 0x90, 0x60, 0xbe, 0xe6, 0x7c, 0xf9, 0xa4,
        0xa4, 0xa6, 0x95, 0x81, 0x10, 0x51, 0x90, 0x7e, 0x16, 0x27, 0x53, 0xb5, 0x6b, 0x0f, 0x6b, 0x41,
        0x0d, 0xba, 0x74, 0xd8, 0xa8, 0x4b, 0x2a, 0x14, 0xb3, 0x14, 0x4e, 0x0e, 0xf1, 0x28, 0x47, 0x54,
        0xfd, 0x17, 0xed, 0x95, 0x0d, 0x59, 0x65, 0xb4, 0xb9, 0xdd, 0x46, 0x58, 0x2d, 0xb1, 0x17, 0x8d,
        0x16, 0x9c, 0x6b, 0xc4, 0x65, 0xb0, 0xd6, 0xff, 0x9c, 0xa3, 0x92, 0x8f, 0xef, 0x5b, 0x9a, 0xe4,
        0xe4, 0x18, 0xfc, 0x15, 0xe8, 0x3e, 0xbe, 0xa0, 0xf8, 0x7f, 0xa9, 0xff, 0x5e, 0xed, 0x70, 0x05,
        0x0d, 0xed, 0x28, 0x49, 0xf4, 0x7b, 0xf9, 0x59, 0xd9, 0x56, 0x85, 0x0c, 0xe9, 0x29, 0x85, 0x1f,
        0x0d, 0x81, 0x15, 0xf6, 0x35, 0xb1, 0x05, 0xee, 0x2e, 0x4e, 0x15, 0xd0, 0x4b, 0x24, 0x54, 0xbf,
        0x6f, 0x4f, 0xad, 0xf0, 0x34, 0xb1, 0x04, 0x03, 0x11, 0x9c, 0xd8, 0xe3, 0xb9, 0x2f, 0xcc, 0x5b,
    ];

    #[test]
    fn secret_schema_compiles_compactly() {
        let s = SecretSchema::compile(BOOTSTRAP_SECRET_TL).unwrap();
        assert_eq!(s.max_layer, 144);
        assert!(s.ctor_count() >= 60);
        assert!(s.memory_bytes() < 20 * 1024);
        assert!(s.by_name("decryptedMessage").is_some());
        assert!(s.by_name("decryptedMessageLayer").is_some());
        assert!(s.by_name("decryptedMessageMediaDocument").is_some());
        assert!(s.by_name("messageEntityCustomEmoji").is_some());
    }

    #[test]
    fn dh_and_e2e_roundtrip_and_tamper_rejection() {
        validate_dh_group(&TELEGRAM_P, 3).unwrap();
        let (a_sec, g_a) = dh_generate_keypair(&TELEGRAM_P, 3, b"server-rnd").unwrap();
        let (g_b, bob_key) = dh_accept(&TELEGRAM_P, 3, &g_a, b"bob-rnd").unwrap();
        let alice_key = dh_compute_shared(&TELEGRAM_P, &g_b, &a_sec).unwrap();
        assert_eq!(*alice_key, *bob_key);
        let fp = key_fingerprint(&alice_key);
        assert_eq!(fp, key_fingerprint(&bob_key));
        assert_eq!(visual_fingerprint(&alice_key), visual_fingerprint(&bob_key));

        let mut scratch = Vec::new();
        seal_e2e_into(&mut scratch, &alice_key, fp, true, b"hello secret").unwrap();
        let pkt = scratch.clone();
        let plain = open_e2e_into(&mut scratch, &bob_key, false, &pkt).unwrap();
        assert_eq!(plain, b"hello secret");

        let mut tampered = pkt.clone();
        tampered[25] ^= 0x01;
        assert!(open_e2e_into(&mut scratch, &bob_key, false, &tampered).is_err());

        seal_e2e_into(&mut scratch, &bob_key, fp, false, b"reply from bob").unwrap();
        let reply_pkt = scratch.clone();
        let reply_plain = open_e2e_into(&mut scratch, &alice_key, true, &reply_pkt).unwrap();
        assert_eq!(reply_plain, b"reply from bob");
    }

    #[test]
    fn streaming_ige_in_place_matches_single_shot() {
        let key = [0x42u8; 32];
        let iv0 = [0x11u8; 32];
        let _fp = file_key_fingerprint(&key, &iv0);
        let mut full = vec![0u8; 4096];
        for (i, b) in full.iter_mut().enumerate() {
            *b = (i.wrapping_mul(31) ^ 0x5a) as u8;
        }
        let mut chunked = full.clone();
        let sched = prepare_schedule(&key);
        let mut iv_full = iv0;
        aes_ige_in_place_prepared(&mut full, &sched, &mut iv_full, true).unwrap();

        let mut iv_chunk = iv0;
        for chunk in chunked.chunks_mut(1024) {
            aes_ige_in_place_prepared(chunk, &sched, &mut iv_chunk, true).unwrap();
        }
        assert_eq!(full, chunked);
        assert_eq!(iv_full, iv_chunk);

        let mut iv_dec = iv0;
        for chunk in chunked.chunks_mut(512) {
            aes_ige_in_place_prepared(chunk, &sched, &mut iv_dec, false).unwrap();
        }
        for (i, &b) in chunked.iter().enumerate() {
            assert_eq!(b, (i.wrapping_mul(31) ^ 0x5a) as u8);
        }
    }

    #[test]
    fn store_snapshot_and_wal_roundtrip() {
        let mut rnd = [0u8; 8];
        getrandom::fill(&mut rnd).unwrap();
        let path = std::env::temp_dir().join(format!("ggsc_test_{}.bin", hex::encode(rnd)));
        let master = [0x77u8; 32];
        let mut store = SecretStore::open(path.clone(), &master).unwrap();
        let dh = PersistedDh {
            version: 13,
            g: 3,
            p: TELEGRAM_P,
        };
        let chat = PersistedChat {
            chat_id: 99,
            access_hash: 123456789,
            peer_id: 42,
            is_creator: true,
            state: 2,
            layer: 144,
            ttl: 30,
            in_seq: 1,
            out_seq: 2,
            key_used: 3,
            key_created_at: 1700000000,
            key_fp: -555,
            key: Zeroizing::new([0xab; 256]),
            has_prev_key: false,
            prev_key_fp: 0,
            prev_key: Zeroizing::new([0u8; 256]),
        };
        store.save_snapshot(Some(&dh), &[chat]).unwrap();
        assert!(!store.append_seq_tick(99, 7, 9, 16, 60, 144).unwrap());

        let mut store2 = SecretStore::open(path.clone(), &master).unwrap();
        let (loaded_dh, loaded_chats) = store2.load().unwrap();
        assert_eq!(loaded_dh.unwrap().version, 13);
        assert_eq!(loaded_chats.len(), 1);
        assert_eq!(loaded_chats[0].in_seq, 7);
        assert_eq!(loaded_chats[0].out_seq, 9);
        assert_eq!(loaded_chats[0].key_used, 16);
        assert_eq!(loaded_chats[0].ttl, 60);
        assert_eq!(*loaded_chats[0].key, [0xab; 256]);
        let _ = std::fs::remove_file(&path);
    }
}
