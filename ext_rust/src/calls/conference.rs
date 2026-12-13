use crate::secret::crypto::{sha256_one, sha256_two};
use aes_gcm::{aead::inout::InOutBuf, AeadInOut, Aes256Gcm, KeyInit, Nonce, Tag};
use subtle::ConstantTimeEq;
use zeroize::{Zeroize, Zeroizing};

const HEADER_LEN: usize = 8;
const NONCE_LEN: usize = 12;
const TAG_LEN: usize = 16;
const MAX_BLOCK_MEMBERS: usize = 16_384;

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct ConferenceBlock {
    pub height: u64,
    pub prev_hash: [u8; 32],
    pub block_hash: [u8; 32],
    pub epoch: u32,
    pub members: Vec<i64>,
}

struct EpochSlot {
    epoch: u32,
    key: [u8; 32],
    base_iv: [u8; NONCE_LEN],
    cipher: Aes256Gcm,
}

impl EpochSlot {
    fn new(epoch: u32, key: [u8; 32]) -> Self {
        let iv_hash = Zeroizing::new(sha256_two(&epoch.to_be_bytes(), &key));
        let mut base_iv = [0u8; NONCE_LEN];
        base_iv.copy_from_slice(&iv_hash[..NONCE_LEN]);
        let cipher = Aes256Gcm::new((&key).into());
        Self {
            epoch,
            key,
            base_iv,
            cipher,
        }
    }

    fn derive_nonce(&self, sender_id: u64, counter: u32) -> [u8; NONCE_LEN] {
        let mut nonce = self.base_iv;
        let sid = sender_id.to_be_bytes();
        let ctr = counter.to_be_bytes();
        for i in 0..8 {
            nonce[i] ^= sid[i];
        }
        for i in 0..4 {
            nonce[8 + i] ^= ctr[i];
        }
        nonce
    }
}

impl Drop for EpochSlot {
    fn drop(&mut self) {
        self.key.zeroize();
        self.base_iv.zeroize();
        self.epoch.zeroize();
    }
}

struct SubChainTip {
    sub_chain_id: i32,
    last_hash: [u8; 32],
    next_height: u64,
    has_blocks: bool,
}

impl Drop for SubChainTip {
    fn drop(&mut self) {
        self.last_hash.zeroize();
        self.next_height.zeroize();
    }
}

pub(crate) struct ConferenceState {
    current: EpochSlot,
    prev: [Option<EpochSlot>; 2],
    frame_counter: u32,
    sub_chains: Vec<SubChainTip>,
    last_block: Option<ConferenceBlock>,
}

impl ConferenceState {
    pub(crate) fn new(mut group_secret: [u8; 32]) -> Self {
        let current = EpochSlot::new(0, group_secret);
        group_secret.zeroize();
        Self {
            current,
            prev: [None, None],
            frame_counter: 0,
            sub_chains: Vec::new(),
            last_block: None,
        }
    }

    pub(crate) fn encode_block(prev_hash: &[u8; 32], height: u64, members: &[i64]) -> Vec<u8> {
        let mut out = Vec::with_capacity(44 + members.len() * 8);
        out.extend_from_slice(prev_hash);
        out.extend_from_slice(&height.to_le_bytes());
        out.extend_from_slice(&(members.len() as u32).to_le_bytes());
        for &m in members {
            out.extend_from_slice(&m.to_le_bytes());
        }
        out
    }

    pub(crate) fn apply_chain_block(
        &mut self,
        sub_chain_id: i32,
        block_bytes: &[u8],
    ) -> Result<u32, &'static str> {
        if sub_chain_id < 0 {
            return Err("invalid sub_chain_id");
        }
        if block_bytes.len() < 32 {
            return Err("conference block too short");
        }
        let mut prev_hash = [0u8; 32];
        prev_hash.copy_from_slice(&block_bytes[..32]);

        let tip_idx = self
            .sub_chains
            .iter()
            .position(|t| t.sub_chain_id == sub_chain_id);
        let (expected_prev, expected_height, has_blocks) = match tip_idx {
            Some(idx) => {
                let tip = &self.sub_chains[idx];
                (tip.last_hash, tip.next_height, tip.has_blocks)
            }
            None => ([0u8; 32], 0u64, false),
        };

        if !bool::from(prev_hash.ct_eq(&expected_prev)) {
            return Err("conference block prev_hash mismatch");
        }

        let (height, members) = if block_bytes.len() >= 44 {
            let parsed_height = u64::from_le_bytes([
                block_bytes[32],
                block_bytes[33],
                block_bytes[34],
                block_bytes[35],
                block_bytes[36],
                block_bytes[37],
                block_bytes[38],
                block_bytes[39],
            ]);
            let member_count = u32::from_le_bytes([
                block_bytes[40],
                block_bytes[41],
                block_bytes[42],
                block_bytes[43],
            ]) as usize;
            let expected_len = 44usize.checked_add(member_count.saturating_mul(8));
            if member_count <= MAX_BLOCK_MEMBERS && expected_len == Some(block_bytes.len()) {
                if has_blocks && parsed_height != expected_height {
                    return Err("conference block height mismatch");
                }
                let mut members = Vec::with_capacity(member_count);
                let mut pos = 44;
                for _ in 0..member_count {
                    members.push(i64::from_le_bytes([
                        block_bytes[pos],
                        block_bytes[pos + 1],
                        block_bytes[pos + 2],
                        block_bytes[pos + 3],
                        block_bytes[pos + 4],
                        block_bytes[pos + 5],
                        block_bytes[pos + 6],
                        block_bytes[pos + 7],
                    ]));
                    pos += 8;
                }
                (parsed_height, members)
            } else {
                (expected_height, Vec::new())
            }
        } else {
            (expected_height, Vec::new())
        };

        let block_hash = sha256_one(block_bytes);
        let new_epoch = self
            .current
            .epoch
            .checked_add(1)
            .ok_or("conference epoch overflow")?;
        let new_key = Zeroizing::new(sha256_two(&self.current.key, &block_hash));
        let new_slot = EpochSlot::new(new_epoch, *new_key);

        let old_current = std::mem::replace(&mut self.current, new_slot);
        self.prev[1] = self.prev[0].take();
        self.prev[0] = Some(old_current);
        self.frame_counter = 0;

        let next_height = height.saturating_add(1);
        match tip_idx {
            Some(idx) => {
                let tip = &mut self.sub_chains[idx];
                tip.last_hash = block_hash;
                tip.next_height = next_height;
                tip.has_blocks = true;
            }
            None => {
                self.sub_chains.push(SubChainTip {
                    sub_chain_id,
                    last_hash: block_hash,
                    next_height,
                    has_blocks: true,
                });
            }
        }

        self.last_block = Some(ConferenceBlock {
            height,
            prev_hash,
            block_hash,
            epoch: new_epoch,
            members,
        });

        Ok(new_epoch)
    }

    pub(crate) fn epoch(&self) -> u32 {
        self.current.epoch
    }

    pub(crate) fn epoch_fingerprint(&self) -> [u8; 32] {
        sha256_one(&self.current.key)
    }

    pub(crate) fn last_block(&self) -> Option<&ConferenceBlock> {
        self.last_block.as_ref()
    }

    pub(crate) fn seal_frame(
        &mut self,
        sender_id: u64,
        plaintext: &[u8],
        out: &mut Vec<u8>,
    ) -> Result<(), &'static str> {
        if self.frame_counter == u32::MAX {
            return Err("conference frame counter exhausted");
        }
        let counter = self.frame_counter;
        self.frame_counter += 1;

        let epoch = self.current.epoch;
        let mut header = [0u8; HEADER_LEN];
        header[0..4].copy_from_slice(&epoch.to_be_bytes());
        header[4..8].copy_from_slice(&counter.to_be_bytes());

        let mut aad = [0u8; 16];
        aad[0..8].copy_from_slice(&header);
        aad[8..16].copy_from_slice(&sender_id.to_be_bytes());

        let nonce = self.current.derive_nonce(sender_id, counter);
        let total = HEADER_LEN
            .checked_add(plaintext.len())
            .and_then(|n| n.checked_add(TAG_LEN))
            .ok_or("conference frame size overflow")?;

        out.clear();
        out.reserve(total);
        out.extend_from_slice(&header);
        let body_start = out.len();
        out.extend_from_slice(plaintext);
        out.resize(body_start + plaintext.len() + TAG_LEN, 0);

        let (body, tag_out) = out[body_start..].split_at_mut(plaintext.len());
        match self.current.cipher.encrypt_inout_detached(
            &Nonce::from(nonce),
            &aad,
            InOutBuf::from(body),
        ) {
            Ok(tag) => {
                tag_out.copy_from_slice(&tag);
                Ok(())
            }
            Err(_) => {
                out.zeroize();
                out.clear();
                Err("conference frame encrypt failed")
            }
        }
    }

    pub(crate) fn open_frame(
        &self,
        sender_id: u64,
        packet: &[u8],
        out: &mut Vec<u8>,
    ) -> Result<(), &'static str> {
        if packet.len() < HEADER_LEN + TAG_LEN {
            return Err("conference frame too short");
        }
        let pkt_epoch = u32::from_be_bytes([packet[0], packet[1], packet[2], packet[3]]);
        let counter = u32::from_be_bytes([packet[4], packet[5], packet[6], packet[7]]);

        let slot = if self.current.epoch == pkt_epoch {
            &self.current
        } else if let Some(s) = self.prev[0].as_ref().filter(|s| s.epoch == pkt_epoch) {
            s
        } else if let Some(s) = self.prev[1].as_ref().filter(|s| s.epoch == pkt_epoch) {
            s
        } else {
            return Err("unknown or expired conference epoch");
        };

        let mut aad = [0u8; 16];
        aad[0..8].copy_from_slice(&packet[0..8]);
        aad[8..16].copy_from_slice(&sender_id.to_be_bytes());

        let nonce = slot.derive_nonce(sender_id, counter);
        let ct_end = packet.len() - TAG_LEN;
        let ciphertext = &packet[HEADER_LEN..ct_end];
        let mut tag_bytes = [0u8; TAG_LEN];
        tag_bytes.copy_from_slice(&packet[ct_end..]);

        out.clear();
        out.extend_from_slice(ciphertext);
        let tag = Tag::from(tag_bytes);
        if slot
            .cipher
            .decrypt_inout_detached(
                &Nonce::from(nonce),
                &aad,
                InOutBuf::from(out.as_mut_slice()),
                &tag,
            )
            .is_err()
        {
            out.zeroize();
            out.clear();
            return Err("conference frame authentication failed");
        }
        Ok(())
    }
}

impl Drop for ConferenceState {
    fn drop(&mut self) {
        self.frame_counter.zeroize();
        self.prev[0] = None;
        self.prev[1] = None;
        self.sub_chains.clear();
        self.last_block = None;
    }
}
