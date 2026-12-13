use aes::{
    cipher::{KeyIvInit, StreamCipher},
    Aes256,
};
use goygram_net::{Transform, Wire};
use sha2::{Digest, Sha256};
use std::io;
use zeroize::Zeroizing;

fn stream(seed: &[u8; 64], secret: &[u8]) -> Transform {
    let key = Sha256::new()
        .chain_update(&seed[8..40])
        .chain_update(secret)
        .finalize();
    let mut cipher = ctr::Ctr128BE::<Aes256>::new(&key, (&seed[40..56]).into());
    Box::new(move |data| cipher.apply_keystream(data))
}

fn random(buffer: &mut [u8]) -> io::Result<()> {
    getrandom::fill(buffer).map_err(|_| io::Error::other("MTProxy randomness unavailable"))
}

fn padding() -> io::Result<Vec<u8>> {
    let mut data = [0; 16];
    random(&mut data)?;
    Ok(data[..(data[15] & 15) as usize].to_vec())
}

pub fn wire(secret: &[u8], dc: i16) -> io::Result<Wire> {
    let mut seed = Zeroizing::new([0; 64]);
    loop {
        random(&mut *seed)?;
        if seed[0] != 0xef
            && seed[4..8] != [0; 4]
            && !matches!(
                &seed[..4],
                b"HEAD"
                    | b"POST"
                    | b"GET "
                    | b"OPTI"
                    | b"\x16\x03\x01\x02"
                    | b"\xdd\xdd\xdd\xdd"
                    | b"\xee\xee\xee\xee"
            )
        {
            break;
        }
    }
    let padded = secret.len() == 17;
    let key = &secret[usize::from(padded)..];
    seed[56..60].fill(if padded { 0xdd } else { 0xee });
    seed[60..62].copy_from_slice(&dc.to_le_bytes());
    let mut encrypt = stream(&seed, key);
    let mut header = seed.to_vec();
    seed.reverse();
    let decrypt = stream(&seed, key);
    seed.reverse();
    encrypt(&mut *seed);
    header[56..].copy_from_slice(&seed[56..]);
    Ok(Wire {
        header,
        encrypt: Some(encrypt),
        decrypt: Some(decrypt),
        padding: if padded { Some(padding) } else { None },
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn mtproxy_header_and_partial_blocks() {
        let secret = [0xdd; 17];
        let mut wire = wire(&secret, 4).unwrap();
        let mut seed = [0; 64];
        seed.copy_from_slice(&wire.header);
        let mut decoder = stream(&seed, &secret[1..]);
        decoder(&mut seed);
        assert_eq!(&seed[56..62], &[0xdd, 0xdd, 0xdd, 0xdd, 4, 0]);
        let mut frame = [7; 51];
        wire.encrypt.as_mut().unwrap()(&mut frame);
        for chunk in frame.chunks_mut(5) {
            decoder(chunk);
        }
        assert_eq!(frame, [7; 51]);
    }
}
