use crate::aes_ige::aes_ige_in_place;
use crate::calls::stun::hmac_sha1_parts;
use crate::secret::crypto::sha256_two;
use aes::cipher::{KeyIvInit, StreamCipher};
use aes::Aes128;
use aes_gcm::{aead::inout::InOutBuf, AeadInOut, Aes128Gcm, KeyInit, Nonce, Tag};
use ctr::Ctr128BE;
use subtle::ConstantTimeEq;
use zeroize::{Zeroize, Zeroizing};

type Aes128Ctr = Ctr128BE<Aes128>;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum SrtpProfile {
    Aes128CmHmacSha1_80,
    AeadAes128Gcm,
}

#[derive(Default)]
struct SsrcState {
    ssrc: u32,
    roc: u32,
    s_l: u16,
    initialized: bool,
    replay_mask: u64,
}

pub(crate) struct SrtpContext {
    profile: SrtpProfile,
    rtp_enc_key: [u8; 16],
    rtp_auth_key: [u8; 20],
    rtp_salt: [u8; 14],
    rtcp_enc_key: [u8; 16],
    rtcp_auth_key: [u8; 20],
    rtcp_salt: [u8; 14],
    rtp_gcm: Option<Aes128Gcm>,
    rtcp_gcm: Option<Aes128Gcm>,
    tx_ssrcs: Vec<SsrcState>,
    rx_ssrcs: Vec<SsrcState>,
    srtcp_tx_index: u32,
    srtcp_rx_max: u32,
    srtcp_rx_init: bool,
    srtcp_rx_mask: u64,
}

impl Drop for SrtpContext {
    fn drop(&mut self) {
        self.rtp_enc_key.zeroize();
        self.rtp_auth_key.zeroize();
        self.rtp_salt.zeroize();
        self.rtcp_enc_key.zeroize();
        self.rtcp_auth_key.zeroize();
        self.rtcp_salt.zeroize();
        self.rtp_gcm = None;
        self.rtcp_gcm = None;
    }
}

fn srtp_kdf(master_key: &[u8; 16], master_salt: &[u8], label: u8, out: &mut [u8]) {
    let mut iv = [0u8; 16];
    iv[..master_salt.len()].copy_from_slice(master_salt);
    iv[7] ^= label;
    out.fill(0);
    let mut cipher = Aes128Ctr::new(master_key.into(), (&iv).into());
    cipher.apply_keystream(out);
    iv.zeroize();
}

fn rtp_header_len(buf: &[u8]) -> Result<usize, &'static str> {
    if buf.len() < 12 || (buf[0] >> 6) != 2 {
        return Err("invalid RTP packet");
    }
    let cc = (buf[0] & 0x0F) as usize;
    let has_ext = (buf[0] & 0x10) != 0;
    let mut len = 12 + cc * 4;
    if len > buf.len() {
        return Err("truncated RTP CSRC list");
    }
    if has_ext {
        if len + 4 > buf.len() {
            return Err("truncated RTP extension header");
        }
        let ext_words = u16::from_be_bytes([buf[len + 2], buf[len + 3]]) as usize;
        len += 4 + ext_words * 4;
        if len > buf.len() {
            return Err("truncated RTP extension body");
        }
    }
    Ok(len)
}

fn find_or_insert_ssrc(list: &mut Vec<SsrcState>, ssrc: u32) -> &mut SsrcState {
    if let Some(pos) = list.iter().position(|s| s.ssrc == ssrc) {
        return &mut list[pos];
    }
    list.push(SsrcState {
        ssrc,
        roc: 0,
        s_l: 0,
        initialized: false,
        replay_mask: 0,
    });
    let last = list.len() - 1;
    &mut list[last]
}

fn build_cm_rtp_iv(salt: &[u8; 14], ssrc: u32, roc: u32, seq: u16) -> [u8; 16] {
    let mut iv = [0u8; 16];
    iv[..14].copy_from_slice(salt);
    let ssrc_b = ssrc.to_be_bytes();
    let roc_b = roc.to_be_bytes();
    let seq_b = seq.to_be_bytes();
    for i in 0..4 {
        iv[4 + i] ^= ssrc_b[i];
        iv[8 + i] ^= roc_b[i];
    }
    iv[12] ^= seq_b[0];
    iv[13] ^= seq_b[1];
    iv
}

fn build_cm_rtcp_iv(salt: &[u8; 14], ssrc: u32, idx: u32) -> [u8; 16] {
    let mut iv = [0u8; 16];
    iv[..14].copy_from_slice(salt);
    let ssrc_b = ssrc.to_be_bytes();
    let idx_b = (idx & 0x7FFF_FFFF).to_be_bytes();
    for i in 0..4 {
        iv[4 + i] ^= ssrc_b[i];
        iv[10 + i] ^= idx_b[i];
    }
    iv
}

fn build_gcm_rtp_iv(salt: &[u8; 14], ssrc: u32, roc: u32, seq: u16) -> [u8; 12] {
    let mut iv = [0u8; 12];
    iv.copy_from_slice(&salt[..12]);
    let ssrc_b = ssrc.to_be_bytes();
    let roc_b = roc.to_be_bytes();
    let seq_b = seq.to_be_bytes();
    for i in 0..4 {
        iv[2 + i] ^= ssrc_b[i];
        iv[6 + i] ^= roc_b[i];
    }
    iv[10] ^= seq_b[0];
    iv[11] ^= seq_b[1];
    iv
}

fn build_gcm_rtcp_iv(salt: &[u8; 14], ssrc: u32, idx: u32) -> [u8; 12] {
    let mut iv = [0u8; 12];
    iv.copy_from_slice(&salt[..12]);
    let ssrc_b = ssrc.to_be_bytes();
    let idx_b = (idx & 0x7FFF_FFFF).to_be_bytes();
    for i in 0..4 {
        iv[2 + i] ^= ssrc_b[i];
        iv[8 + i] ^= idx_b[i];
    }
    iv
}

impl SrtpContext {
    pub(crate) fn new(
        profile: SrtpProfile,
        master_key: &[u8],
        master_salt: &[u8],
    ) -> Result<Self, &'static str> {
        let mk: &[u8; 16] = master_key
            .try_into()
            .map_err(|_| "SRTP master key must be 16 bytes")?;
        let expected_salt_len = match profile {
            SrtpProfile::Aes128CmHmacSha1_80 => 14,
            SrtpProfile::AeadAes128Gcm => 12,
        };
        if master_salt.len() != expected_salt_len {
            return Err("invalid SRTP master salt length");
        }
        let mut rtp_enc_key = [0u8; 16];
        let mut rtp_auth_key = [0u8; 20];
        let mut rtp_salt = [0u8; 14];
        let mut rtcp_enc_key = [0u8; 16];
        let mut rtcp_auth_key = [0u8; 20];
        let mut rtcp_salt = [0u8; 14];

        srtp_kdf(mk, master_salt, 0x00, &mut rtp_enc_key);
        srtp_kdf(mk, master_salt, 0x01, &mut rtp_auth_key);
        srtp_kdf(mk, master_salt, 0x02, &mut rtp_salt[..expected_salt_len]);
        srtp_kdf(mk, master_salt, 0x03, &mut rtcp_enc_key);
        srtp_kdf(mk, master_salt, 0x04, &mut rtcp_auth_key);
        srtp_kdf(mk, master_salt, 0x05, &mut rtcp_salt[..expected_salt_len]);

        let (rtp_gcm, rtcp_gcm) = match profile {
            SrtpProfile::Aes128CmHmacSha1_80 => (None, None),
            SrtpProfile::AeadAes128Gcm => (
                Some(Aes128Gcm::new_from_slice(&rtp_enc_key).map_err(|_| "SRTP GCM init failed")?),
                Some(
                    Aes128Gcm::new_from_slice(&rtcp_enc_key)
                        .map_err(|_| "SRTCP GCM init failed")?,
                ),
            ),
        };

        Ok(Self {
            profile,
            rtp_enc_key,
            rtp_auth_key,
            rtp_salt,
            rtcp_enc_key,
            rtcp_auth_key,
            rtcp_salt,
            rtp_gcm,
            rtcp_gcm,
            tx_ssrcs: Vec::with_capacity(4),
            rx_ssrcs: Vec::with_capacity(4),
            srtcp_tx_index: 0,
            srtcp_rx_max: 0,
            srtcp_rx_init: false,
            srtcp_rx_mask: 0,
        })
    }

    pub(crate) fn protect_rtp_in_place(&mut self, buf: &mut Vec<u8>) -> Result<(), &'static str> {
        let hdr_len = rtp_header_len(buf)?;
        let seq = u16::from_be_bytes([buf[2], buf[3]]);
        let ssrc = u32::from_be_bytes([buf[8], buf[9], buf[10], buf[11]]);

        let st = find_or_insert_ssrc(&mut self.tx_ssrcs, ssrc);
        let roc = if !st.initialized {
            st.initialized = true;
            st.s_l = seq;
            st.roc = 0;
            0
        } else if seq < st.s_l && (st.s_l - seq) > 0x8000 {
            st.roc = st.roc.wrapping_add(1);
            st.s_l = seq;
            st.roc
        } else if seq > st.s_l && (seq - st.s_l) > 0x8000 {
            st.roc.wrapping_sub(1)
        } else {
            if seq > st.s_l {
                st.s_l = seq;
            }
            st.roc
        };

        match self.profile {
            SrtpProfile::Aes128CmHmacSha1_80 => {
                let iv = build_cm_rtp_iv(&self.rtp_salt, ssrc, roc, seq);
                let mut cipher = Aes128Ctr::new((&self.rtp_enc_key).into(), (&iv).into());
                cipher.apply_keystream(&mut buf[hdr_len..]);
                let roc_b = roc.to_be_bytes();
                let mac = hmac_sha1_parts(&self.rtp_auth_key, &[buf.as_slice(), &roc_b]);
                buf.extend_from_slice(&mac[..10]);
                Ok(())
            }
            SrtpProfile::AeadAes128Gcm => {
                let gcm = self.rtp_gcm.as_ref().ok_or("missing GCM cipher")?;
                let nonce = build_gcm_rtp_iv(&self.rtp_salt, ssrc, roc, seq);
                let (aad, payload) = buf.split_at_mut(hdr_len);
                let tag = gcm
                    .encrypt_inout_detached(&Nonce::from(nonce), aad, InOutBuf::from(payload))
                    .map_err(|_| "SRTP GCM encrypt failed")?;
                buf.extend_from_slice(&tag);
                Ok(())
            }
        }
    }

    pub(crate) fn unprotect_rtp_in_place(&mut self, buf: &mut Vec<u8>) -> Result<(), &'static str> {
        let tag_len = match self.profile {
            SrtpProfile::Aes128CmHmacSha1_80 => 10usize,
            SrtpProfile::AeadAes128Gcm => 16usize,
        };
        let hdr_len = rtp_header_len(buf)?;
        if buf.len() < hdr_len + tag_len {
            return Err("SRTP packet too short for auth tag");
        }
        let seq = u16::from_be_bytes([buf[2], buf[3]]);
        let ssrc = u32::from_be_bytes([buf[8], buf[9], buf[10], buf[11]]);

        let st = find_or_insert_ssrc(&mut self.rx_ssrcs, ssrc);
        let v = if !st.initialized {
            0u32
        } else if st.s_l < 0x8000 {
            if seq > st.s_l + 0x8000 {
                if st.roc == 0 {
                    return Err("SRTP sequence underflow");
                }
                st.roc - 1
            } else {
                st.roc
            }
        } else if st.s_l - 0x8000 > seq {
            st.roc.wrapping_add(1)
        } else {
            st.roc
        };

        let idx = ((v as u64) << 16) | (seq as u64);
        let max_idx = ((st.roc as u64) << 16) | (st.s_l as u64);
        if st.initialized && idx <= max_idx {
            let delta = max_idx - idx;
            if delta >= 64 || ((st.replay_mask >> delta) & 1) != 0 {
                return Err("SRTP replay detected");
            }
        }

        let ct_end = buf.len() - tag_len;
        match self.profile {
            SrtpProfile::Aes128CmHmacSha1_80 => {
                let roc_b = v.to_be_bytes();
                let mac = hmac_sha1_parts(&self.rtp_auth_key, &[&buf[..ct_end], &roc_b]);
                if !bool::from(mac[..10].ct_eq(&buf[ct_end..])) {
                    return Err("SRTP authentication failed");
                }
                let iv = build_cm_rtp_iv(&self.rtp_salt, ssrc, v, seq);
                let mut cipher = Aes128Ctr::new((&self.rtp_enc_key).into(), (&iv).into());
                cipher.apply_keystream(&mut buf[hdr_len..ct_end]);
                buf.truncate(ct_end);
            }
            SrtpProfile::AeadAes128Gcm => {
                let gcm = self.rtp_gcm.as_ref().ok_or("missing GCM cipher")?;
                let nonce = build_gcm_rtp_iv(&self.rtp_salt, ssrc, v, seq);
                let tag_bytes: [u8; 16] = buf[ct_end..].try_into().unwrap();
                let (aad, rest) = buf.split_at_mut(hdr_len);
                let ct = &mut rest[..(ct_end - hdr_len)];
                gcm.decrypt_inout_detached(
                    &Nonce::from(nonce),
                    aad,
                    InOutBuf::from(ct),
                    &Tag::from(tag_bytes),
                )
                .map_err(|_| "SRTP GCM authentication failed")?;
                buf.truncate(ct_end);
            }
        }

        let st = find_or_insert_ssrc(&mut self.rx_ssrcs, ssrc);
        if !st.initialized {
            st.initialized = true;
            st.roc = v;
            st.s_l = seq;
            st.replay_mask = 1;
        } else if idx > max_idx {
            let delta = idx - max_idx;
            st.replay_mask = if delta >= 64 {
                1
            } else {
                (st.replay_mask << delta) | 1
            };
            st.roc = v;
            st.s_l = seq;
        } else {
            let delta = max_idx - idx;
            st.replay_mask |= 1u64 << delta;
        }
        Ok(())
    }

    pub(crate) fn protect_rtcp_in_place(&mut self, buf: &mut Vec<u8>) -> Result<(), &'static str> {
        if buf.len() < 8 {
            return Err("RTCP packet too short");
        }
        let ssrc = u32::from_be_bytes([buf[4], buf[5], buf[6], buf[7]]);
        let idx = self.srtcp_tx_index & 0x7FFF_FFFF;
        self.srtcp_tx_index = self.srtcp_tx_index.wrapping_add(1) & 0x7FFF_FFFF;
        let e_idx = (0x8000_0000u32 | idx).to_be_bytes();

        match self.profile {
            SrtpProfile::Aes128CmHmacSha1_80 => {
                let iv = build_cm_rtcp_iv(&self.rtcp_salt, ssrc, idx);
                let mut cipher = Aes128Ctr::new((&self.rtcp_enc_key).into(), (&iv).into());
                cipher.apply_keystream(&mut buf[8..]);
                buf.extend_from_slice(&e_idx);
                let mac = hmac_sha1_parts(&self.rtcp_auth_key, &[buf.as_slice()]);
                buf.extend_from_slice(&mac[..10]);
                Ok(())
            }
            SrtpProfile::AeadAes128Gcm => {
                let gcm = self.rtcp_gcm.as_ref().ok_or("missing SRTCP GCM cipher")?;
                let nonce = build_gcm_rtcp_iv(&self.rtcp_salt, ssrc, idx);
                let mut aad = [0u8; 12];
                aad[..8].copy_from_slice(&buf[..8]);
                aad[8..12].copy_from_slice(&e_idx);
                let tag = gcm
                    .encrypt_inout_detached(
                        &Nonce::from(nonce),
                        &aad,
                        InOutBuf::from(&mut buf[8..]),
                    )
                    .map_err(|_| "SRTCP GCM encrypt failed")?;
                buf.extend_from_slice(&tag);
                buf.extend_from_slice(&e_idx);
                Ok(())
            }
        }
    }

    pub(crate) fn unprotect_rtcp_in_place(
        &mut self,
        buf: &mut Vec<u8>,
    ) -> Result<(), &'static str> {
        let len = buf.len();
        match self.profile {
            SrtpProfile::Aes128CmHmacSha1_80 => {
                if len < 22 {
                    return Err("SRTCP packet too short");
                }
                let tag_pos = len - 10;
                let idx_pos = len - 14;
                let e_idx = u32::from_be_bytes(buf[idx_pos..tag_pos].try_into().unwrap());
                let encrypted = (e_idx & 0x8000_0000) != 0;
                let idx = e_idx & 0x7FFF_FFFF;
                if self.srtcp_rx_init && idx <= self.srtcp_rx_max {
                    let delta = self.srtcp_rx_max - idx;
                    if delta >= 64 || ((self.srtcp_rx_mask >> delta) & 1) != 0 {
                        return Err("SRTCP replay detected");
                    }
                }
                let mac = hmac_sha1_parts(&self.rtcp_auth_key, &[&buf[..tag_pos]]);
                if !bool::from(mac[..10].ct_eq(&buf[tag_pos..])) {
                    return Err("SRTCP authentication failed");
                }
                let ssrc = u32::from_be_bytes([buf[4], buf[5], buf[6], buf[7]]);
                buf.truncate(idx_pos);
                if encrypted {
                    let iv = build_cm_rtcp_iv(&self.rtcp_salt, ssrc, idx);
                    let mut cipher = Aes128Ctr::new((&self.rtcp_enc_key).into(), (&iv).into());
                    cipher.apply_keystream(&mut buf[8..]);
                }
                self.update_srtcp_replay(idx);
                Ok(())
            }
            SrtpProfile::AeadAes128Gcm => {
                if len < 28 {
                    return Err("SRTCP GCM packet too short");
                }
                let e_idx_bytes: [u8; 4] = buf[len - 4..len].try_into().unwrap();
                let e_idx = u32::from_be_bytes(e_idx_bytes);
                let encrypted = (e_idx & 0x8000_0000) != 0;
                let idx = e_idx & 0x7FFF_FFFF;
                if self.srtcp_rx_init && idx <= self.srtcp_rx_max {
                    let delta = self.srtcp_rx_max - idx;
                    if delta >= 64 || ((self.srtcp_rx_mask >> delta) & 1) != 0 {
                        return Err("SRTCP replay detected");
                    }
                }
                let ssrc = u32::from_be_bytes([buf[4], buf[5], buf[6], buf[7]]);
                let gcm = self.rtcp_gcm.as_ref().ok_or("missing SRTCP GCM cipher")?;
                let nonce = build_gcm_rtcp_iv(&self.rtcp_salt, ssrc, idx);
                let tag_start = len - 20;
                let tag_bytes: [u8; 16] = buf[tag_start..len - 4].try_into().unwrap();
                if encrypted {
                    let mut aad = [0u8; 12];
                    aad[..8].copy_from_slice(&buf[..8]);
                    aad[8..12].copy_from_slice(&e_idx_bytes);
                    gcm.decrypt_inout_detached(
                        &Nonce::from(nonce),
                        &aad,
                        InOutBuf::from(&mut buf[8..tag_start]),
                        &Tag::from(tag_bytes),
                    )
                    .map_err(|_| "SRTCP GCM authentication failed")?;
                } else {
                    let mut aad = Vec::with_capacity(tag_start + 4);
                    aad.extend_from_slice(&buf[..tag_start]);
                    aad.extend_from_slice(&e_idx_bytes);
                    let mut empty: [u8; 0] = [];
                    gcm.decrypt_inout_detached(
                        &Nonce::from(nonce),
                        &aad,
                        InOutBuf::from(&mut empty[..]),
                        &Tag::from(tag_bytes),
                    )
                    .map_err(|_| "SRTCP GCM authentication failed")?;
                }
                buf.truncate(tag_start);
                self.update_srtcp_replay(idx);
                Ok(())
            }
        }
    }

    fn update_srtcp_replay(&mut self, idx: u32) {
        if !self.srtcp_rx_init {
            self.srtcp_rx_init = true;
            self.srtcp_rx_max = idx;
            self.srtcp_rx_mask = 1;
        } else if idx > self.srtcp_rx_max {
            let delta = idx - self.srtcp_rx_max;
            self.srtcp_rx_mask = if delta >= 64 {
                1
            } else {
                (self.srtcp_rx_mask << delta) | 1
            };
            self.srtcp_rx_max = idx;
        } else {
            let delta = self.srtcp_rx_max - idx;
            self.srtcp_rx_mask |= 1u64 << delta;
        }
    }
}

fn call_signaling_kdf(
    key: &[u8; 256],
    msg_key: &[u8; 16],
    x: usize,
) -> (Zeroizing<[u8; 32]>, Zeroizing<[u8; 32]>) {
    let sha_a = Zeroizing::new(sha256_two(msg_key, &key[x..x + 36]));
    let sha_b = Zeroizing::new(sha256_two(&key[40 + x..76 + x], msg_key));
    let mut aes_key = Zeroizing::new([0u8; 32]);
    let mut aes_iv = Zeroizing::new([0u8; 32]);
    aes_key[0..8].copy_from_slice(&sha_a[0..8]);
    aes_key[8..24].copy_from_slice(&sha_b[8..24]);
    aes_key[24..32].copy_from_slice(&sha_a[24..32]);
    aes_iv[0..8].copy_from_slice(&sha_b[0..8]);
    aes_iv[8..24].copy_from_slice(&sha_a[8..24]);
    aes_iv[24..32].copy_from_slice(&sha_b[24..32]);
    (aes_key, aes_iv)
}

pub(crate) fn seal_call_signaling(
    key: &[u8; 256],
    is_outgoing_originator: bool,
    payload: &[u8],
) -> Result<Vec<u8>, &'static str> {
    let body_len = 4usize
        .checked_add(payload.len())
        .ok_or("call signaling payload overflow")?;
    let pad = 12 + ((16 - ((body_len + 12) % 16)) % 16);
    let plain_len = body_len + pad;
    let total_len = 16 + plain_len;
    let mut out = vec![0u8; total_len];
    out[16..20].copy_from_slice(&(payload.len() as u32).to_le_bytes());
    out[20..20 + payload.len()].copy_from_slice(payload);
    getrandom::fill(&mut out[20 + payload.len()..total_len])
        .map_err(|_| "random generator failed")?;
    let x = if is_outgoing_originator { 128 } else { 136 };
    let msg_key_large = sha256_two(&key[88 + x..120 + x], &out[16..total_len]);
    let msg_key: [u8; 16] = msg_key_large[8..24].try_into().unwrap();
    out[0..16].copy_from_slice(&msg_key);
    let (aes_key, mut aes_iv) = call_signaling_kdf(key, &msg_key, x);
    aes_ige_in_place(&mut out[16..total_len], &aes_key, &mut aes_iv, true)?;
    Ok(out)
}

pub(crate) fn open_call_signaling(
    key: &[u8; 256],
    is_incoming_from_originator: bool,
    packet: &[u8],
) -> Result<Vec<u8>, &'static str> {
    if packet.len() < 32 || (packet.len() - 16) % 16 != 0 {
        return Err("invalid call signaling packet length");
    }
    let msg_key: [u8; 16] = packet[0..16].try_into().unwrap();
    let mut plain = packet[16..].to_vec();
    let x = if is_incoming_from_originator {
        128
    } else {
        136
    };
    let (aes_key, mut aes_iv) = call_signaling_kdf(key, &msg_key, x);
    aes_ige_in_place(&mut plain, &aes_key, &mut aes_iv, false)?;
    let expected = sha256_two(&key[88 + x..120 + x], &plain);
    if !bool::from(expected[8..24].ct_eq(&msg_key)) {
        plain.zeroize();
        return Err("call signaling message key mismatch");
    }
    let payload_len = u32::from_le_bytes(plain[0..4].try_into().unwrap()) as usize;
    if payload_len > plain.len() - 4 {
        plain.zeroize();
        return Err("call signaling payload length exceeds packet");
    }
    let pad = plain.len() - 4 - payload_len;
    if !(12..=1024).contains(&pad) {
        plain.zeroize();
        return Err("call signaling padding out of range");
    }
    let result = plain[4..4 + payload_len].to_vec();
    plain.zeroize();
    Ok(result)
}

const CALL_EMOJIS: [&str; 333] = [
    "😉", "😍", "😛", "😭", "😱", "😡", "😎", "😴", "😵", "😈", "😬", "😇", "😏", "👮", "👷", "💂",
    "👶", "👨", "👩", "👴", "👵", "😻", "😽", "🙀", "👺", "🙈", "🙉", "🙊", "💀", "👽", "💩", "🔥",
    "💥", "💤", "👂", "👀", "👃", "👅", "👄", "👍", "👎", "👌", "👊", "✌", "✋", "👐", "👆", "👇",
    "👉", "👈", "🙏", "👏", "💪", "🚶", "🏃", "💃", "👫", "👪", "👬", "👭", "💅", "🎩", "👑", "👒",
    "👟", "👞", "👠", "👕", "👗", "👖", "👙", "👜", "👓", "🎀", "💄", "💛", "💙", "💜", "💚", "💍",
    "💎", "🐶", "🐺", "🐱", "🐭", "🐹", "🐰", "🐸", "🐯", "🐨", "🐻", "🐷", "🐮", "🐗", "🐴", "🐑",
    "🐘", "🐼", "🐧", "🐥", "🐔", "🐍", "🐢", "🐛", "🐝", "🐜", "🐞", "🐌", "🐙", "🐚", "🐟", "🐬",
    "🐋", "🐐", "🐊", "🐫", "🍀", "🌹", "🌻", "🍁", "🌾", "🍄", "🌵", "🌴", "🌳", "🌞", "🌚", "🌙",
    "🌎", "🌋", "⚡", "☔", "❄", "⛄", "🌀", "🌈", "🌊", "🎓", "🎆", "🎃", "👻", "🎅", "🎄", "🎁",
    "🎈", "🔮", "🎥", "📷", "💿", "💻", "☎", "📡", "📺", "📻", "🔉", "🔔", "⏳", "⏰", "⌚", "🔒",
    "🔑", "🔎", "💡", "🔦", "🔌", "🔋", "🚿", "🚽", "🔧", "🔨", "🚪", "🚬", "💣", "🔫", "🔪", "💊",
    "💉", "💰", "💵", "💳", "✉", "📫", "📦", "📅", "📁", "✂", "📌", "📎", "✒", "✏", "📐", "📚",
    "🔬", "🔭", "🎨", "🎬", "🎤", "🎧", "🎵", "🎹", "🎻", "🎺", "🎸", "👾", "🎮", "🃏", "🎲", "🎯",
    "🏈", "🏀", "⚽", "⚾", "🎾", "🎱", "🏉", "🎳", "🏁", "🏇", "🏆", "🏊", "🏄", "☕", "🍼", "🍺",
    "🍷", "🍴", "🍕", "🍔", "🍟", "🍗", "🍱", "🍚", "🍜", "🍡", "🍳", "🍞", "🍩", "🍦", "🎂", "🍰",
    "🍪", "🍫", "🍭", "🍯", "🍎", "🍏", "🍊", "🍋", "🍒", "🍇", "🍉", "🍓", "🍑", "🍌", "🍐", "🍍",
    "🍆", "🍅", "🌽", "🏡", "🏥", "🏦", "⛪", "🏰", "⛺", "🏭", "🗻", "🗽", "🎠", "🎡", "⛲", "🎢",
    "🚢", "🚤", "⚓", "🚀", "✈", "🚁", "🚂", "🚋", "🚎", "🚌", "🚙", "🚗", "🚕", "🚛", "🚨", "🚔",
    "🚒", "🚑", "🚲", "🚠", "🚜", "🚦", "⚠", "🚧", "⛽", "🎰", "🗿", "🎪", "🎭", "🇯🇵", "🇰🇷", "🇩🇪",
    "🇨🇳", "🇺🇸", "🇫🇷", "🇪🇸", "🇮🇹", "🇷🇺", "🇬🇧", "1⃣", "2⃣", "3⃣", "4⃣", "5⃣", "6⃣", "7⃣", "8⃣", "9⃣", "0⃣",
    "🔟", "❗", "❓", "♥", "♦", "💯", "🔗", "🔱", "🔴", "🔵", "🔶", "🔷",
];

pub(crate) fn call_emoji_fingerprint(key: &[u8; 256], g_a: &[u8; 256]) -> [&'static str; 4] {
    let hash = sha256_two(key, g_a);
    let mut out = [""; 4];
    for i in 0..4 {
        let raw = u64::from_be_bytes(hash[i * 8..(i + 1) * 8].try_into().unwrap());
        let val = raw & 0x7FFF_FFFF_FFFF_FFFF;
        out[i] = CALL_EMOJIS[(val % 333) as usize];
    }
    out
}
