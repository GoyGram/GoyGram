// CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
use aes::cipher::{BlockDecrypt, BlockEncrypt, KeyInit};
use aes::{Aes256, Block};
use std::mem::MaybeUninit;
#[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
use zeroize::Zeroizing;

#[cfg(target_arch = "x86_64")]
type HardwareRoundKeys = [std::arch::x86_64::__m128i; 15];
#[cfg(target_arch = "aarch64")]
type HardwareRoundKeys = [std::arch::aarch64::uint8x16_t; 15];

#[cfg(any(target_arch = "aarch64", test))]
static AES_SBOX: [u8; 256] = [
    0x63, 0x7c, 0x77, 0x7b, 0xf2, 0x6b, 0x6f, 0xc5, 0x30, 0x01, 0x67, 0x2b, 0xfe, 0xd7, 0xab, 0x76,
    0xca, 0x82, 0xc9, 0x7d, 0xfa, 0x59, 0x47, 0xf0, 0xad, 0xd4, 0xa2, 0xaf, 0x9c, 0xa4, 0x72, 0xc0,
    0xb7, 0xfd, 0x93, 0x26, 0x36, 0x3f, 0xf7, 0xcc, 0x34, 0xa5, 0xe5, 0xf1, 0x71, 0xd8, 0x31, 0x15,
    0x04, 0xc7, 0x23, 0xc3, 0x18, 0x96, 0x05, 0x9a, 0x07, 0x12, 0x80, 0xe2, 0xeb, 0x27, 0xb2, 0x75,
    0x09, 0x83, 0x2c, 0x1a, 0x1b, 0x6e, 0x5a, 0xa0, 0x52, 0x3b, 0xd6, 0xb3, 0x29, 0xe3, 0x2f, 0x84,
    0x53, 0xd1, 0x00, 0xed, 0x20, 0xfc, 0xb1, 0x5b, 0x6a, 0xcb, 0xbe, 0x39, 0x4a, 0x4c, 0x58, 0xcf,
    0xd0, 0xef, 0xaa, 0xfb, 0x43, 0x4d, 0x33, 0x85, 0x45, 0xf9, 0x02, 0x7f, 0x50, 0x3c, 0x9f, 0xa8,
    0x51, 0xa3, 0x40, 0x8f, 0x92, 0x9d, 0x38, 0xf5, 0xbc, 0xb6, 0xda, 0x21, 0x10, 0xff, 0xf3, 0xd2,
    0xcd, 0x0c, 0x13, 0xec, 0x5f, 0x97, 0x44, 0x17, 0xc4, 0xa7, 0x7e, 0x3d, 0x64, 0x5d, 0x19, 0x73,
    0x60, 0x81, 0x4f, 0xdc, 0x22, 0x2a, 0x90, 0x88, 0x46, 0xee, 0xb8, 0x14, 0xde, 0x5e, 0x0b, 0xdb,
    0xe0, 0x32, 0x3a, 0x0a, 0x49, 0x06, 0x24, 0x5c, 0xc2, 0xd3, 0xac, 0x62, 0x91, 0x95, 0xe4, 0x79,
    0xe7, 0xc8, 0x37, 0x6d, 0x8d, 0xd5, 0x4e, 0xa9, 0x6c, 0x56, 0xf4, 0xea, 0x65, 0x7a, 0xae, 0x08,
    0xba, 0x78, 0x25, 0x2e, 0x1c, 0xa6, 0xb4, 0xc6, 0xe8, 0xdd, 0x74, 0x1f, 0x4b, 0xbd, 0x8b, 0x8a,
    0x70, 0x3e, 0xb5, 0x66, 0x48, 0x03, 0xf6, 0x0e, 0x61, 0x35, 0x57, 0xb9, 0x86, 0xc1, 0x1d, 0x9e,
    0xe1, 0xf8, 0x98, 0x11, 0x69, 0xd9, 0x8e, 0x94, 0x9b, 0x1e, 0x87, 0xe9, 0xce, 0x55, 0x28, 0xdf,
    0x8c, 0xa1, 0x89, 0x0d, 0xbf, 0xe6, 0x42, 0x68, 0x41, 0x99, 0x2d, 0x0f, 0xb0, 0x54, 0xbb, 0x16,
];

#[cfg(any(target_arch = "aarch64", test))]
const fn aes_xtime(x: u8) -> u8 {
    (x << 1) ^ (0x1b & 0u8.wrapping_sub(x >> 7))
}

#[cfg(any(target_arch = "aarch64", test))]
fn aes256_round_keys(key: &[u8; 32]) -> [u8; 240] {
    let mut w = [0u8; 240];
    w[..32].copy_from_slice(key);

    let mut rcon: u8 = 1;
    let mut i = 8;
    while i < 60 {
        let p = 4 * i;
        let mut t = [w[p - 4], w[p - 3], w[p - 2], w[p - 1]];
        if i % 8 == 0 {
            t = [
                AES_SBOX[t[1] as usize] ^ rcon,
                AES_SBOX[t[2] as usize],
                AES_SBOX[t[3] as usize],
                AES_SBOX[t[0] as usize],
            ];
            rcon = aes_xtime(rcon);
        } else if i % 8 == 4 {
            t = [
                AES_SBOX[t[0] as usize],
                AES_SBOX[t[1] as usize],
                AES_SBOX[t[2] as usize],
                AES_SBOX[t[3] as usize],
            ];
        }
        let q = 4 * (i - 8);
        w[p] = w[q] ^ t[0];
        w[p + 1] = w[q + 1] ^ t[1];
        w[p + 2] = w[q + 2] ^ t[2];
        w[p + 3] = w[q + 3] ^ t[3];
        i += 1;
    }
    w
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "aes")]
unsafe fn ige_expand_keys(key: &[u8; 32]) -> [std::arch::x86_64::__m128i; 15] {
    use std::arch::x86_64::*;

    let mut keys = [_mm_setzero_si128(); 15];
    keys[0] = _mm_loadu_si128(key.as_ptr().cast());
    keys[1] = _mm_loadu_si128(key.as_ptr().add(16).cast());

    macro_rules! expand_key {
        ($left:expr, $transformed:expr) => {{
            let key = _mm_xor_si128($left, _mm_slli_si128::<4>($left));
            let key = _mm_xor_si128(key, _mm_slli_si128::<8>(key));
            _mm_xor_si128(key, $transformed)
        }};
    }

    let mut round_constant = 1;
    for index in (2..15).step_by(2) {
        let last_word = _mm_shuffle_epi32::<0xff>(keys[index - 1]);
        let rotated = _mm_or_si128(
            _mm_srli_epi32::<8>(last_word),
            _mm_slli_epi32::<24>(last_word),
        );
        let transformed = _mm_aesenclast_si128(rotated, _mm_set1_epi32(round_constant));
        keys[index] = expand_key!(keys[index - 2], transformed);
        if index < 14 {
            let last_word = _mm_shuffle_epi32::<0xff>(keys[index]);
            let transformed = _mm_aesenclast_si128(last_word, _mm_setzero_si128());
            keys[index + 1] = expand_key!(keys[index - 1], transformed);
        }
        round_constant <<= 1;
    }
    keys
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "aes")]
unsafe fn ige_inv_keys(keys: &HardwareRoundKeys) -> HardwareRoundKeys {
    use std::arch::x86_64::*;
    [
        keys[14],
        _mm_aesimc_si128(keys[13]),
        _mm_aesimc_si128(keys[12]),
        _mm_aesimc_si128(keys[11]),
        _mm_aesimc_si128(keys[10]),
        _mm_aesimc_si128(keys[9]),
        _mm_aesimc_si128(keys[8]),
        _mm_aesimc_si128(keys[7]),
        _mm_aesimc_si128(keys[6]),
        _mm_aesimc_si128(keys[5]),
        _mm_aesimc_si128(keys[4]),
        _mm_aesimc_si128(keys[3]),
        _mm_aesimc_si128(keys[2]),
        _mm_aesimc_si128(keys[1]),
        keys[0],
    ]
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "aes")]
unsafe fn aes_ige_x86<const DECRYPT: bool>(
    data: &[u8],
    keys: &HardwareRoundKeys,
    iv: &[u8; 32],
    output: &mut [MaybeUninit<u8>],
) {
    use std::arch::x86_64::*;

    let mut previous_input = _mm_loadu_si128(iv.as_ptr().add(16).cast());
    let mut previous_output = _mm_loadu_si128(iv.as_ptr().cast());
    if DECRYPT {
        std::mem::swap(&mut previous_input, &mut previous_output);
    }

    let first_key = keys[0];
    let last_key = _mm_xor_si128(keys[14], first_key);
    let mut state = _mm_xor_si128(previous_output, first_key);
    for offset in (0..data.len()).step_by(16) {
        let input = _mm_loadu_si128(data.as_ptr().add(offset).cast());
        let final_round_key = _mm_xor_si128(previous_input, last_key);
        let mut block = _mm_xor_si128(input, state);
        for round_key in &keys[1..14] {
            block = if DECRYPT {
                _mm_aesdec_si128(block, *round_key)
            } else {
                _mm_aesenc_si128(block, *round_key)
            };
        }
        state = if DECRYPT {
            _mm_aesdeclast_si128(block, final_round_key)
        } else {
            _mm_aesenclast_si128(block, final_round_key)
        };
        _mm_storeu_si128(
            output.as_mut_ptr().add(offset).cast(),
            _mm_xor_si128(state, first_key),
        );
        previous_input = input;
    }
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "aes")]
unsafe fn aes_ige_x86_in_place<const DECRYPT: bool>(
    buf: &mut [u8],
    keys: &HardwareRoundKeys,
    iv: &mut [u8; 32],
) {
    use std::arch::x86_64::*;

    let mut previous_input = _mm_loadu_si128(iv.as_ptr().add(16).cast());
    let mut previous_output = _mm_loadu_si128(iv.as_ptr().cast());
    if DECRYPT {
        std::mem::swap(&mut previous_input, &mut previous_output);
    }

    let first_key = keys[0];
    let last_key = _mm_xor_si128(keys[14], first_key);
    let mut state = _mm_xor_si128(previous_output, first_key);
    for offset in (0..buf.len()).step_by(16) {
        let ptr = buf.as_mut_ptr().add(offset);
        let input = _mm_loadu_si128(ptr.cast());
        let final_round_key = _mm_xor_si128(previous_input, last_key);
        let mut block = _mm_xor_si128(input, state);
        for round_key in &keys[1..14] {
            block = if DECRYPT {
                _mm_aesdec_si128(block, *round_key)
            } else {
                _mm_aesenc_si128(block, *round_key)
            };
        }
        state = if DECRYPT {
            _mm_aesdeclast_si128(block, final_round_key)
        } else {
            _mm_aesenclast_si128(block, final_round_key)
        };
        let out = _mm_xor_si128(state, first_key);
        _mm_storeu_si128(ptr.cast(), out);
        previous_input = input;
    }
    let final_output = _mm_xor_si128(state, first_key);
    if DECRYPT {
        _mm_storeu_si128(iv.as_mut_ptr().cast(), previous_input);
        _mm_storeu_si128(iv.as_mut_ptr().add(16).cast(), final_output);
    } else {
        _mm_storeu_si128(iv.as_mut_ptr().cast(), final_output);
        _mm_storeu_si128(iv.as_mut_ptr().add(16).cast(), previous_input);
    }
}

#[cfg(target_arch = "aarch64")]
mod arm64 {
    use super::{aes256_round_keys, HardwareRoundKeys, MaybeUninit};
    use core::arch::aarch64::*;

    #[inline]
    #[target_feature(enable = "aes", enable = "neon")]
    unsafe fn enc_block(mut s: uint8x16_t, k: &[uint8x16_t; 15]) -> uint8x16_t {
        let mut i = 0;
        while i < 13 {
            s = vaesmcq_u8(vaeseq_u8(s, k[i]));
            i += 1;
        }
        veorq_u8(vaeseq_u8(s, k[13]), k[14])
    }

    #[inline]
    #[target_feature(enable = "aes", enable = "neon")]
    unsafe fn dec_block(mut s: uint8x16_t, k: &[uint8x16_t; 15]) -> uint8x16_t {
        let mut i = 0;
        while i < 13 {
            s = vaesimcq_u8(vaesdq_u8(s, k[i]));
            i += 1;
        }
        veorq_u8(vaesdq_u8(s, k[13]), k[14])
    }

    #[target_feature(enable = "aes", enable = "neon")]
    pub(super) unsafe fn expand(key: &[u8; 32]) -> HardwareRoundKeys {
        let bytes = aes256_round_keys(key);
        std::array::from_fn(|index| vld1q_u8(bytes.as_ptr().add(index * 16)))
    }

    #[target_feature(enable = "aes", enable = "neon")]
    pub(super) unsafe fn inverse(mut keys: HardwareRoundKeys) -> HardwareRoundKeys {
        for key in &mut keys[1..14] {
            *key = vaesimcq_u8(*key);
        }
        keys.reverse();
        keys
    }

    #[target_feature(enable = "aes", enable = "neon")]
    pub(super) unsafe fn run(
        data: &[u8],
        keys: &HardwareRoundKeys,
        iv: &[u8; 32],
        direction: u8,
        output: &mut [MaybeUninit<u8>],
    ) {
        let mut x = vld1q_u8(if direction == 0 {
            iv.as_ptr().add(16)
        } else {
            iv.as_ptr()
        });
        let mut y = vld1q_u8(if direction == 0 {
            iv.as_ptr()
        } else {
            iv.as_ptr().add(16)
        });
        let mut off = 0usize;
        while off < data.len() {
            let m = vld1q_u8(data.as_ptr().add(off));
            let t = veorq_u8(m, x);
            let out = if direction == 0 {
                dec_block(t, keys)
            } else {
                enc_block(t, keys)
            };
            let out = veorq_u8(out, y);
            vst1q_u8(output.as_mut_ptr().add(off).cast(), out);
            x = out;
            y = m;
            off += 16;
        }
    }

    #[target_feature(enable = "aes", enable = "neon")]
    pub(super) unsafe fn run_in_place(
        buf: &mut [u8],
        keys: &HardwareRoundKeys,
        iv: &mut [u8; 32],
        direction: u8,
    ) {
        let mut x = vld1q_u8(if direction == 0 {
            iv.as_ptr().add(16)
        } else {
            iv.as_ptr()
        });
        let mut y = vld1q_u8(if direction == 0 {
            iv.as_ptr()
        } else {
            iv.as_ptr().add(16)
        });
        let mut off = 0usize;
        while off < buf.len() {
            let ptr = buf.as_mut_ptr().add(off);
            let m = vld1q_u8(ptr);
            let t = veorq_u8(m, x);
            let out = if direction == 0 {
                dec_block(t, keys)
            } else {
                enc_block(t, keys)
            };
            let out = veorq_u8(out, y);
            vst1q_u8(ptr, out);
            x = out;
            y = m;
            off += 16;
        }
        if direction == 0 {
            vst1q_u8(iv.as_mut_ptr(), y);
            vst1q_u8(iv.as_mut_ptr().add(16), x);
        } else {
            vst1q_u8(iv.as_mut_ptr(), x);
            vst1q_u8(iv.as_mut_ptr().add(16), y);
        }
    }
}

pub(crate) fn has_hardware_aes() -> bool {
    #[cfg(target_arch = "x86_64")]
    {
        std::arch::is_x86_feature_detected!("aes") && std::arch::is_x86_feature_detected!("sse2")
    }
    #[cfg(target_arch = "aarch64")]
    {
        std::arch::is_aarch64_feature_detected!("aes")
    }
    #[cfg(not(any(target_arch = "x86_64", target_arch = "aarch64")))]
    {
        false
    }
}

pub(crate) struct AesIge<'a> {
    data: &'a [u8],
    key: &'a [u8; 32],
    iv: &'a [u8; 32],
    direction: u8,
}

impl<'a> AesIge<'a> {
    pub(crate) fn new(
        data: &'a [u8],
        key: &'a [u8],
        iv: &'a [u8],
        direction: u8,
    ) -> Result<Self, &'static str> {
        if data.len() % 16 != 0 {
            return Err("AES-IGE data length must be a multiple of 16");
        }
        let key = key.try_into().map_err(|_| "AES-IGE key must be 32 bytes")?;
        let iv = iv.try_into().map_err(|_| "AES-IGE IV must be 32 bytes")?;
        Ok(Self {
            data,
            key,
            iv,
            direction,
        })
    }

    pub(crate) fn write(&self, output: &mut [MaybeUninit<u8>]) {
        let Self {
            data,
            key,
            iv,
            direction,
        } = *self;
        assert_eq!(data.len(), output.len());
        if data.is_empty() {
            return;
        }

        #[cfg(target_arch = "x86_64")]
        if has_hardware_aes() {
            unsafe {
                let keys = ige_expand_keys(key);
                if direction == 0 {
                    aes_ige_x86::<true>(data, &ige_inv_keys(&keys), iv, output);
                } else {
                    aes_ige_x86::<false>(data, &keys, iv, output);
                }
            }
            return;
        }

        #[cfg(target_arch = "aarch64")]
        if has_hardware_aes() {
            unsafe {
                let keys = arm64::expand(key);
                let keys = if direction == 0 {
                    arm64::inverse(keys)
                } else {
                    keys
                };
                arm64::run(data, &keys, iv, direction, output);
            }
            return;
        }

        self.write_portable(&Aes256::new(key.into()), output);
    }

    pub(crate) fn prepare(&self) -> Schedule {
        #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
        if has_hardware_aes() {
            unsafe {
                #[cfg(target_arch = "x86_64")]
                let (enc, dec) = {
                    let enc = ige_expand_keys(self.key);
                    (enc, ige_inv_keys(&enc))
                };
                #[cfg(target_arch = "aarch64")]
                let (enc, dec) = {
                    let enc = arm64::expand(self.key);
                    (enc, arm64::inverse(enc))
                };
                return Schedule::Hardware {
                    enc: Zeroizing::new(enc),
                    dec: Zeroizing::new(dec),
                };
            }
        }
        Schedule::Portable(Aes256::new(self.key.into()))
    }

    pub(crate) fn write_prepared(&self, schedule: &Schedule, output: &mut [MaybeUninit<u8>]) {
        let Self {
            data,
            iv,
            direction,
            ..
        } = *self;
        assert_eq!(data.len(), output.len());
        match schedule {
            #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
            Schedule::Hardware { enc, dec } => unsafe {
                #[cfg(target_arch = "x86_64")]
                if direction == 0 {
                    aes_ige_x86::<true>(data, dec, iv, output);
                } else {
                    aes_ige_x86::<false>(data, enc, iv, output);
                }
                #[cfg(target_arch = "aarch64")]
                arm64::run(
                    data,
                    if direction == 0 { dec } else { enc },
                    iv,
                    direction,
                    output,
                );
            },
            Schedule::Portable(cipher) => self.write_portable(cipher, output),
        }
    }

    fn write_portable(&self, cipher: &Aes256, output: &mut [MaybeUninit<u8>]) {
        let Self {
            data,
            iv,
            direction,
            ..
        } = *self;
        let mut previous_input: [u8; 16] = iv[16..].try_into().unwrap();
        let mut previous_output: [u8; 16] = iv[..16].try_into().unwrap();
        if direction == 0 {
            std::mem::swap(&mut previous_input, &mut previous_output);
        }

        for (input, output) in data.chunks_exact(16).zip(output.chunks_exact_mut(16)) {
            let mut block = Block::from(std::array::from_fn::<_, 16, _>(|i| {
                input[i] ^ previous_output[i]
            }));
            if direction == 0 {
                cipher.decrypt_block(&mut block);
            } else {
                cipher.encrypt_block(&mut block);
            }
            for (i, byte) in output.iter_mut().enumerate() {
                previous_output[i] = block[i] ^ previous_input[i];
                byte.write(previous_output[i]);
            }
            previous_input.copy_from_slice(input);
        }
    }
}

pub(crate) enum Schedule {
    #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
    Hardware {
        enc: Zeroizing<HardwareRoundKeys>,
        dec: Zeroizing<HardwareRoundKeys>,
    },
    Portable(Aes256),
}

pub(crate) fn aes_ige_impl(
    data: &[u8],
    key: &[u8],
    iv: &[u8],
    direction: u8,
) -> Result<Vec<u8>, &'static str> {
    let cipher = AesIge::new(data, key, iv, direction)?;
    let mut output = Vec::with_capacity(data.len());
    cipher.write(&mut output.spare_capacity_mut()[..data.len()]);
    unsafe { output.set_len(data.len()) };
    Ok(output)
}

pub(crate) fn prepare_schedule(key: &[u8; 32]) -> Schedule {
    #[cfg(target_arch = "x86_64")]
    if has_hardware_aes() {
        let (enc, dec) = unsafe {
            let enc = ige_expand_keys(key);
            (enc, ige_inv_keys(&enc))
        };
        return Schedule::Hardware {
            enc: Zeroizing::new(enc),
            dec: Zeroizing::new(dec),
        };
    }
    #[cfg(target_arch = "aarch64")]
    if has_hardware_aes() {
        let (enc, dec) = unsafe {
            let enc = arm64::expand(key);
            (enc, arm64::inverse(enc))
        };
        return Schedule::Hardware {
            enc: Zeroizing::new(enc),
            dec: Zeroizing::new(dec),
        };
    }
    Schedule::Portable(Aes256::new(key.into()))
}

pub(crate) fn aes_ige_in_place_prepared(
    buf: &mut [u8],
    schedule: &Schedule,
    iv: &mut [u8; 32],
    encrypt: bool,
) -> Result<(), &'static str> {
    if !buf.len().is_multiple_of(16) {
        return Err("Data length must be a multiple of 16 bytes");
    }
    if buf.is_empty() {
        return Ok(());
    }
    match schedule {
        #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
        Schedule::Hardware { enc, dec } => unsafe {
            #[cfg(target_arch = "x86_64")]
            if encrypt {
                aes_ige_x86_in_place::<false>(buf, enc, iv);
            } else {
                aes_ige_x86_in_place::<true>(buf, dec, iv);
            }
            #[cfg(target_arch = "aarch64")]
            arm64::run_in_place(buf, if encrypt { enc } else { dec }, iv, u8::from(encrypt));
        },
        Schedule::Portable(cipher) => {
            let mut previous_input: [u8; 16] = iv[16..].try_into().unwrap();
            let mut previous_output: [u8; 16] = iv[..16].try_into().unwrap();
            if !encrypt {
                std::mem::swap(&mut previous_input, &mut previous_output);
            }
            for chunk in buf.chunks_exact_mut(16) {
                let mut input = [0u8; 16];
                input.copy_from_slice(chunk);
                let mut block = Block::from(std::array::from_fn::<_, 16, _>(|i| {
                    input[i] ^ previous_output[i]
                }));
                if encrypt {
                    cipher.encrypt_block(&mut block);
                } else {
                    cipher.decrypt_block(&mut block);
                }
                for (i, byte) in chunk.iter_mut().enumerate() {
                    previous_output[i] = block[i] ^ previous_input[i];
                    *byte = previous_output[i];
                }
                previous_input = input;
            }
            if encrypt {
                iv[..16].copy_from_slice(&previous_output);
                iv[16..].copy_from_slice(&previous_input);
            } else {
                iv[..16].copy_from_slice(&previous_input);
                iv[16..].copy_from_slice(&previous_output);
            }
        }
    }
    Ok(())
}

pub(crate) fn aes_ige_in_place(
    buf: &mut [u8],
    key: &[u8; 32],
    iv: &mut [u8; 32],
    encrypt: bool,
) -> Result<(), &'static str> {
    if !buf.len().is_multiple_of(16) {
        return Err("Data length must be a multiple of 16 bytes");
    }
    if buf.is_empty() {
        return Ok(());
    }
    #[cfg(target_arch = "x86_64")]
    if has_hardware_aes() {
        unsafe {
            let enc = Zeroizing::new(ige_expand_keys(key));
            if encrypt {
                aes_ige_x86_in_place::<false>(buf, &enc, iv);
            } else {
                let dec = Zeroizing::new(ige_inv_keys(&enc));
                aes_ige_x86_in_place::<true>(buf, &dec, iv);
            }
        }
        return Ok(());
    }
    #[cfg(target_arch = "aarch64")]
    if has_hardware_aes() {
        unsafe {
            let enc = Zeroizing::new(arm64::expand(key));
            if encrypt {
                arm64::run_in_place(buf, &enc, iv, 1);
            } else {
                let dec = Zeroizing::new(arm64::inverse(*enc));
                arm64::run_in_place(buf, &dec, iv, 0);
            }
        }
        return Ok(());
    }
    let schedule = Schedule::Portable(Aes256::new(key.into()));
    aes_ige_in_place_prepared(buf, &schedule, iv, encrypt)
}

#[cfg(test)]
mod tests {
    use super::{aes256_round_keys, aes_ige_impl, Aes256, AesIge, KeyInit, MaybeUninit};

    const KEY: [u8; 32] = [
        0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x0e,
        0x0f, 0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17, 0x18, 0x19, 0x1a, 0x1b, 0x1c, 0x1d,
        0x1e, 0x1f,
    ];
    const IV: [u8; 32] = [
        0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x29, 0x2a, 0x2b, 0x2c, 0x2d, 0x2e,
        0x2f, 0x30, 0x31, 0x32, 0x33, 0x34, 0x35, 0x36, 0x37, 0x38, 0x39, 0x3a, 0x3b, 0x3c, 0x3d,
        0x3e, 0x3f,
    ];

    fn plain() -> Vec<u8> {
        (0x00u8..0x40).collect()
    }

    const EXPECTED: &str = "42e66e1a756cccf5b27acc47523ad074ee39bf54e3db37bbdf415df6b400fca977f708327c9e9341cc3dc8efd31e76463daa65b1f0d0252f790d77f1824a662c";

    #[test]
    fn ige_known_answer() {
        let enc = aes_ige_impl(&plain(), &KEY, &IV, 1).unwrap();
        assert_eq!(hex::encode(&enc), EXPECTED);
        let dec = aes_ige_impl(&enc, &KEY, &IV, 0).unwrap();
        assert_eq!(dec, plain());
    }

    #[test]
    fn ige_roundtrip() {
        let key = [0u8; 32];
        let iv = [1u8; 32];
        let plain = [42u8; 64];
        let enc = aes_ige_impl(&plain, &key, &iv, 1).unwrap();
        let dec = aes_ige_impl(&enc, &key, &iv, 0).unwrap();
        assert_eq!(&dec, &plain);
    }

    #[test]
    fn prepared_and_portable_match_dispatch() {
        for len in [0, 16, 32, 256, 4096] {
            let data: Vec<u8> = (0..len).map(|index| (index * 37) as u8).collect();
            let encrypted = aes_ige_impl(&data, &KEY, &IV, 1).unwrap();
            for (input, expected, direction) in [(&data, &encrypted, 1), (&encrypted, &data, 0)] {
                let cipher = AesIge::new(input, &KEY, &IV, direction).unwrap();
                let mut prepared = vec![MaybeUninit::uninit(); len];
                cipher.write_prepared(&cipher.prepare(), &mut prepared);
                let prepared: Vec<_> = prepared
                    .into_iter()
                    .map(|byte| unsafe { byte.assume_init() })
                    .collect();
                assert_eq!(&prepared, expected);

                let mut output = vec![MaybeUninit::uninit(); len];
                cipher.write_portable(&Aes256::new((&KEY).into()), &mut output);
                let output: Vec<_> = output
                    .into_iter()
                    .map(|byte| unsafe { byte.assume_init() })
                    .collect();
                assert_eq!(&output, expected);
            }
        }
    }

    #[cfg(target_arch = "x86_64")]
    #[test]
    fn portable_schedule_matches_aesni() {
        if !std::arch::is_x86_feature_detected!("aes") {
            return;
        }
        for seed in 0u8..=255 {
            let mut key = [0u8; 32];
            for (i, b) in key.iter_mut().enumerate() {
                *b = seed.wrapping_mul(37).wrapping_add(i as u8);
            }
            let hw = unsafe { super::ige_expand_keys(&key) };
            let mut hw_bytes = [0u8; 240];
            unsafe {
                std::ptr::copy_nonoverlapping(hw.as_ptr() as *const u8, hw_bytes.as_mut_ptr(), 240)
            };
            assert_eq!(
                aes256_round_keys(&key),
                hw_bytes,
                "round keys diverged for seed {seed}"
            );
        }
    }
}
