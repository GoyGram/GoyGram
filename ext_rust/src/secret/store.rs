use aes_gcm::{aead::inout::InOutBuf, AeadInOut, Aes256Gcm, KeyInit, Nonce, Tag};
use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use zeroize::{Zeroize, Zeroizing};

const MAGIC: &[u8; 4] = b"GGSC";
const VERSION: u8 = 1;
const FRAME_SNAPSHOT: u8 = 1;
const FRAME_SEQ_TICK: u8 = 2;
const NONCE_LEN: usize = 12;
const TAG_LEN: usize = 16;
const WAL_COMPACT_FRAMES: u32 = 256;

#[derive(Clone, Debug)]
pub(crate) struct PersistedDh {
    pub(crate) version: i32,
    pub(crate) g: u32,
    pub(crate) p: [u8; 256],
}

#[derive(Clone)]
pub(crate) struct PersistedChat {
    pub(crate) chat_id: i32,
    pub(crate) access_hash: i64,
    pub(crate) peer_id: i64,
    pub(crate) is_creator: bool,
    pub(crate) state: u8,
    pub(crate) layer: u32,
    pub(crate) ttl: i32,
    pub(crate) in_seq: i32,
    pub(crate) out_seq: i32,
    pub(crate) key_used: u32,
    pub(crate) key_created_at: u64,
    pub(crate) key_fp: i64,
    pub(crate) key: Zeroizing<[u8; 256]>,
    pub(crate) has_prev_key: bool,
    pub(crate) prev_key_fp: i64,
    pub(crate) prev_key: Zeroizing<[u8; 256]>,
}

pub(crate) struct SecretStore {
    path: PathBuf,
    cipher: Aes256Gcm,
    wal_frames: u32,
}

impl SecretStore {
    pub(crate) fn open(path: PathBuf, key: &[u8; 32]) -> Result<Self, &'static str> {
        let cipher = Aes256Gcm::new(key.into());
        Ok(Self {
            path,
            cipher,
            wal_frames: 0,
        })
    }

    fn encrypt_frame(&self, frame_type: u8, plain: &[u8]) -> Result<Vec<u8>, &'static str> {
        let mut nonce = [0u8; NONCE_LEN];
        getrandom::fill(&mut nonce).map_err(|_| "random generator failed")?;
        let mut out = Vec::with_capacity(1 + 4 + NONCE_LEN + plain.len() + TAG_LEN);
        out.push(frame_type);
        out.extend_from_slice(&(plain.len() as u32).to_le_bytes());
        out.extend_from_slice(&nonce);
        let body_start = out.len();
        out.extend_from_slice(plain);
        out.resize(body_start + plain.len() + TAG_LEN, 0);
        let (body, tag_out) = out[body_start..].split_at_mut(plain.len());
        let buf = InOutBuf::from(body);
        let aad = [frame_type, VERSION];
        let tag = self
            .cipher
            .encrypt_inout_detached(&Nonce::from(nonce), &aad, buf)
            .map_err(|_| "secret store encrypt failed")?;
        tag_out.copy_from_slice(&tag);
        Ok(out)
    }

    fn decrypt_frame(&self, frame_type: u8, nonce: &[u8; NONCE_LEN], ciphertext: &[u8]) -> Result<Zeroizing<Vec<u8>>, &'static str> {
        if ciphertext.len() < TAG_LEN {
            return Err("truncated secret store frame");
        }
        let body_len = ciphertext.len() - TAG_LEN;
        let (body, tag_bytes) = ciphertext.split_at(body_len);
        let mut plain = Zeroizing::new(body.to_vec());
        let tag = Tag::from(<[u8; TAG_LEN]>::try_from(tag_bytes).unwrap());
        let aad = [frame_type, VERSION];
        self.cipher
            .decrypt_inout_detached(&Nonce::from(*nonce), &aad, InOutBuf::from(plain.as_mut_slice()), &tag)
            .map_err(|_| "secret store decrypt failed")?;
        Ok(plain)
    }

    pub(crate) fn load(&mut self) -> Result<(Option<PersistedDh>, Vec<PersistedChat>), &'static str> {
        if !self.path.exists() {
            return Ok((None, Vec::new()));
        }
        let mut raw = Vec::new();
        File::open(&self.path)
            .map_err(|_| "cannot open secret store")?
            .read_to_end(&mut raw)
            .map_err(|_| "cannot read secret store")?;
        if raw.len() < 5 || &raw[..4] != MAGIC || raw[4] != VERSION {
            return Err("invalid secret store header");
        }
        let mut pos = 5usize;
        let mut dh: Option<PersistedDh> = None;
        let mut chats: Vec<PersistedChat> = Vec::new();
        let mut frames = 0u32;
        while pos < raw.len() {
            if pos + 1 + 4 + NONCE_LEN + TAG_LEN > raw.len() {
                break;
            }
            let ftype = raw[pos];
            pos += 1;
            let plen = u32::from_le_bytes(raw[pos..pos + 4].try_into().unwrap()) as usize;
            pos += 4;
            let nonce: [u8; NONCE_LEN] = raw[pos..pos + NONCE_LEN].try_into().unwrap();
            pos += NONCE_LEN;
            let clen = plen + TAG_LEN;
            if pos + clen > raw.len() {
                break;
            }
            let plain = self.decrypt_frame(ftype, &nonce, &raw[pos..pos + clen])?;
            pos += clen;
            match ftype {
                FRAME_SNAPSHOT => {
                    let (d, c) = decode_snapshot(&plain)?;
                    dh = d;
                    chats = c;
                    frames = 0;
                }
                FRAME_SEQ_TICK => {
                    if plain.len() == 24 {
                        let chat_id = i32::from_le_bytes(plain[0..4].try_into().unwrap());
                        let in_seq = i32::from_le_bytes(plain[4..8].try_into().unwrap());
                        let out_seq = i32::from_le_bytes(plain[8..12].try_into().unwrap());
                        let key_used = u32::from_le_bytes(plain[12..16].try_into().unwrap());
                        let ttl = i32::from_le_bytes(plain[16..20].try_into().unwrap());
                        let layer = u32::from_le_bytes(plain[20..24].try_into().unwrap());
                        if let Some(chat) = chats.iter_mut().find(|c| c.chat_id == chat_id) {
                            chat.in_seq = in_seq;
                            chat.out_seq = out_seq;
                            chat.key_used = key_used;
                            chat.ttl = ttl;
                            chat.layer = layer;
                        }
                    }
                    frames += 1;
                }
                _ => {}
            }
        }
        self.wal_frames = frames;
        Ok((dh, chats))
    }

    pub(crate) fn save_snapshot(
        &mut self,
        dh: Option<&PersistedDh>,
        chats: &[PersistedChat],
    ) -> Result<(), &'static str> {
        let mut plain = Zeroizing::new(Vec::with_capacity(300 + chats.len() * 560));
        encode_snapshot(dh, chats, &mut plain);
        let frame = self.encrypt_frame(FRAME_SNAPSHOT, &plain)?;
        if let Some(parent) = self.path.parent() {
            if !parent.as_os_str().is_empty() {
                let _ = std::fs::create_dir_all(parent);
            }
        }
        let mut rnd = [0u8; 8];
        let _ = getrandom::fill(&mut rnd);
        let tmp_name = format!(
            ".{}.{}.tmp",
            self.path.file_name().and_then(|n| n.to_str()).unwrap_or("secret"),
            hex::encode(rnd)
        );
        let tmp_path = self.path.with_file_name(tmp_name);
        write_atomic(&tmp_path, &self.path, MAGIC, VERSION, &frame)?;
        self.wal_frames = 0;
        Ok(())
    }

    pub(crate) fn append_seq_tick(
        &mut self,
        chat_id: i32,
        in_seq: i32,
        out_seq: i32,
        key_used: u32,
        ttl: i32,
        layer: u32,
    ) -> Result<bool, &'static str> {
        if !self.path.exists() || self.wal_frames >= WAL_COMPACT_FRAMES {
            return Ok(true);
        }
        let mut plain = [0u8; 24];
        plain[0..4].copy_from_slice(&chat_id.to_le_bytes());
        plain[4..8].copy_from_slice(&in_seq.to_le_bytes());
        plain[8..12].copy_from_slice(&out_seq.to_le_bytes());
        plain[12..16].copy_from_slice(&key_used.to_le_bytes());
        plain[16..20].copy_from_slice(&ttl.to_le_bytes());
        plain[20..24].copy_from_slice(&layer.to_le_bytes());
        let frame = self.encrypt_frame(FRAME_SEQ_TICK, &plain)?;
        plain.zeroize();
        let mut f = OpenOptions::new()
            .append(true)
            .open(&self.path)
            .map_err(|_| "cannot append secret store WAL")?;
        f.write_all(&frame).map_err(|_| "cannot write secret store WAL")?;
        self.wal_frames += 1;
        Ok(false)
    }
}

fn write_atomic(
    tmp: &Path,
    dest: &Path,
    magic: &[u8; 4],
    version: u8,
    frame: &[u8],
) -> Result<(), &'static str> {
    let mut opts = OpenOptions::new();
    opts.create_new(true).write(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opts.mode(0o600);
    }
    let mut file = opts.open(tmp).map_err(|_| "cannot create temp secret store")?;
    let res = (|| -> std::io::Result<()> {
        file.write_all(magic)?;
        file.write_all(&[version])?;
        file.write_all(frame)?;
        file.sync_data()?;
        Ok(())
    })();
    drop(file);
    if res.is_err() {
        let _ = std::fs::remove_file(tmp);
        return Err("failed writing secret store");
    }
    std::fs::rename(tmp, dest).map_err(|_| {
        let _ = std::fs::remove_file(tmp);
        "failed renaming secret store"
    })
}

fn encode_snapshot(dh: Option<&PersistedDh>, chats: &[PersistedChat], out: &mut Vec<u8>) {
    match dh {
        Some(d) => {
            out.push(1);
            out.extend_from_slice(&d.version.to_le_bytes());
            out.extend_from_slice(&d.g.to_le_bytes());
            out.extend_from_slice(&d.p);
        }
        None => out.push(0),
    }
    out.extend_from_slice(&(chats.len() as u32).to_le_bytes());
    for c in chats {
        out.extend_from_slice(&c.chat_id.to_le_bytes());
        out.extend_from_slice(&c.access_hash.to_le_bytes());
        out.extend_from_slice(&c.peer_id.to_le_bytes());
        out.push(u8::from(c.is_creator));
        out.push(c.state);
        out.extend_from_slice(&c.layer.to_le_bytes());
        out.extend_from_slice(&c.ttl.to_le_bytes());
        out.extend_from_slice(&c.in_seq.to_le_bytes());
        out.extend_from_slice(&c.out_seq.to_le_bytes());
        out.extend_from_slice(&c.key_used.to_le_bytes());
        out.extend_from_slice(&c.key_created_at.to_le_bytes());
        out.extend_from_slice(&c.key_fp.to_le_bytes());
        out.extend_from_slice(&*c.key);
        out.push(u8::from(c.has_prev_key));
        if c.has_prev_key {
            out.extend_from_slice(&c.prev_key_fp.to_le_bytes());
            out.extend_from_slice(&*c.prev_key);
        }
    }
}

fn decode_snapshot(data: &[u8]) -> Result<(Option<PersistedDh>, Vec<PersistedChat>), &'static str> {
    let mut pos = 0usize;
    if pos >= data.len() {
        return Err("empty secret snapshot");
    }
    let has_dh = data[pos];
    pos += 1;
    let dh = if has_dh != 0 {
        if pos + 264 > data.len() {
            return Err("truncated DH in secret snapshot");
        }
        let version = i32::from_le_bytes(data[pos..pos + 4].try_into().unwrap());
        let g = u32::from_le_bytes(data[pos + 4..pos + 8].try_into().unwrap());
        let mut p = [0u8; 256];
        p.copy_from_slice(&data[pos + 8..pos + 264]);
        pos += 264;
        Some(PersistedDh { version, g, p })
    } else {
        None
    };
    if pos + 4 > data.len() {
        return Err("truncated chat count");
    }
    let count = u32::from_le_bytes(data[pos..pos + 4].try_into().unwrap()) as usize;
    pos += 4;
    let mut chats = Vec::with_capacity(count.min(4096));
    for _ in 0..count {
        if pos + 315 > data.len() {
            return Err("truncated secret chat record");
        }
        let chat_id = i32::from_le_bytes(data[pos..pos + 4].try_into().unwrap());
        let access_hash = i64::from_le_bytes(data[pos + 4..pos + 12].try_into().unwrap());
        let peer_id = i64::from_le_bytes(data[pos + 12..pos + 20].try_into().unwrap());
        let is_creator = data[pos + 20] != 0;
        let state = data[pos + 21];
        let layer = u32::from_le_bytes(data[pos + 22..pos + 26].try_into().unwrap());
        let ttl = i32::from_le_bytes(data[pos + 26..pos + 30].try_into().unwrap());
        let in_seq = i32::from_le_bytes(data[pos + 30..pos + 34].try_into().unwrap());
        let out_seq = i32::from_le_bytes(data[pos + 34..pos + 38].try_into().unwrap());
        let key_used = u32::from_le_bytes(data[pos + 38..pos + 42].try_into().unwrap());
        let key_created_at = u64::from_le_bytes(data[pos + 42..pos + 50].try_into().unwrap());
        let key_fp = i64::from_le_bytes(data[pos + 50..pos + 58].try_into().unwrap());
        let mut key = Zeroizing::new([0u8; 256]);
        key.copy_from_slice(&data[pos + 58..pos + 314]);
        let has_prev_key = data[pos + 314] != 0;
        pos += 315;
        let mut prev_key_fp = 0i64;
        let mut prev_key = Zeroizing::new([0u8; 256]);
        if has_prev_key {
            if pos + 264 > data.len() {
                return Err("truncated prev key");
            }
            prev_key_fp = i64::from_le_bytes(data[pos..pos + 8].try_into().unwrap());
            prev_key.copy_from_slice(&data[pos + 8..pos + 264]);
            pos += 264;
        }
        chats.push(PersistedChat {
            chat_id,
            access_hash,
            peer_id,
            is_creator,
            state,
            layer,
            ttl,
            in_seq,
            out_seq,
            key_used,
            key_created_at,
            key_fp,
            key,
            has_prev_key,
            prev_key_fp,
            prev_key,
        });
    }
    Ok((dh, chats))
}
