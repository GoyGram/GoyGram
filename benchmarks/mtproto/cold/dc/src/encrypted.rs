use crate::wire::{Cursor, invalid, message_id, u32s, u64s};
use grammers_crypto::{
    AuthKey,
    aes::{ige_decrypt, ige_encrypt},
    get_padding_data_v2,
};
use sha2::{Digest, Sha256};
use std::io;
use subtle::ConstantTimeEq;

pub struct Envelope {
    pub session: [u8; 8],
    pub message: u64,
    pub body: Vec<u8>,
}

pub struct PacketKey {
    raw: [u8; 256],
    pub salt: [u8; 8],
    id: [u8; 8],
}

fn hash(a: &[u8], b: &[u8]) -> [u8; 32] {
    let mut h = Sha256::new();
    h.update(a);
    h.update(b);
    h.finalize().into()
}

impl PacketKey {
    pub fn new(raw: [u8; 256], salt: [u8; 8]) -> Self {
        Self {
            id: AuthKey::from_bytes(raw).key_id(),
            raw,
            salt,
        }
    }

    fn material(&self, x: usize, msg_key: &[u8]) -> ([u8; 32], [u8; 32]) {
        let a = hash(msg_key, &self.raw[x..36 + x]);
        let b = hash(&self.raw[40 + x..76 + x], msg_key);
        let mut key = [0; 32];
        let mut iv = [0; 32];
        key[..8].copy_from_slice(&a[..8]);
        key[8..24].copy_from_slice(&b[8..24]);
        key[24..].copy_from_slice(&a[24..]);
        iv[..8].copy_from_slice(&b[..8]);
        iv[8..24].copy_from_slice(&a[8..24]);
        iv[24..].copy_from_slice(&b[24..]);
        (key, iv)
    }

    pub fn open(&self, mut packet: Vec<u8>) -> io::Result<Envelope> {
        if packet.len() < 72 || (packet.len() - 24) % 16 != 0 {
            return Err(invalid("invalid ciphertext length"));
        }
        if !bool::from(packet[..8].ct_eq(&self.id)) {
            return Err(invalid("authorization key ID mismatch"));
        }
        let (_, rest) = packet.split_at_mut(8);
        let (msg_key, data) = rest.split_at_mut(16);
        let (key, iv) = self.material(0, msg_key);
        ige_decrypt(data, &key, &iv);
        let tag = hash(&self.raw[88..120], data);
        if !bool::from(msg_key.ct_eq(&tag[8..24])) {
            return Err(invalid("encrypted payload integrity failure"));
        }
        let mut cursor = Cursor::new(data);
        cursor.take(8)?;
        let session = cursor.take(8)?.try_into().unwrap();
        let message = cursor.u64()?;
        if message % 4 != 0 {
            return Err(invalid("invalid client msg_id"));
        }
        cursor.u32()?;
        let length = cursor.u32()? as usize;
        if length < 4 || length % 4 != 0 {
            return Err(invalid("invalid encrypted message body length"));
        }
        let body = cursor.take(length)?.to_vec();
        if !(12..=1024).contains(&cursor.rest.len()) {
            return Err(invalid("invalid encrypted padding"));
        }
        Ok(Envelope {
            session,
            message,
            body,
        })
    }

    pub fn seal(&self, session: [u8; 8], body: &[u8], last: &mut u64, seq: u32) -> Vec<u8> {
        let mut out = Vec::with_capacity(56 + body.len() + 32);
        out.extend_from_slice(&self.id);
        out.resize(24, 0);
        out.extend_from_slice(&self.salt);
        out.extend_from_slice(&session);
        u64s(&mut out, &[message_id(last)]);
        u32s(&mut out, &[seq, body.len() as u32]);
        out.extend_from_slice(body);
        let (padding, n) = get_padding_data_v2(out.len() - 24);
        out.extend_from_slice(&padding[..n]);
        let h = hash(&self.raw[96..128], &out[24..]);
        out[8..24].copy_from_slice(&h[8..24]);
        let (key, iv) = self.material(8, &h[8..24]);
        ige_encrypt(&mut out[24..], &key, &iv);
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use grammers_crypto::encrypt_data_v2;

    #[test]
    fn client_packet_id_and_tamper() {
        let raw = [17; 256];
        let auth = AuthKey::from_bytes(raw);
        let server = PacketKey::new(raw, [7; 8]);
        let mut payload = vec![7; 16];
        u64s(&mut payload, &[1236]);
        u32s(&mut payload, &[1, 4, 0xedd4882a]);
        let (padding, n) = get_padding_data_v2(payload.len());
        payload.extend_from_slice(&padding[..n]);
        let tag = encrypt_data_v2(&mut payload, &auth);
        let mut full = auth.key_id().to_vec();
        full.extend_from_slice(&tag);
        full.extend_from_slice(&payload);
        let e = server.open(full.clone()).unwrap();
        assert_eq!(e.message, 1236);
        assert_eq!(e.body, 0xedd4882au32.to_le_bytes());
        assert_eq!(e.session, [7; 8]);
        full[39] ^= 1;
        assert!(server.open(full).is_err());
        let mut answer = server.seal(e.session, &e.body, &mut 0, 1);
        let opened = grammers_crypto::decrypt_data_v2(&mut answer, &auth).unwrap();
        assert_eq!(&opened[32..36], &e.body);
    }
}
