use aws_lc_sys as ffi;
use std::{mem::MaybeUninit, ptr};
use zeroize::{zeroize_flat_type, ZeroizeOnDrop};

pub(super) fn bulk(size: usize) -> bool {
    size >= 64 * 1024
}

pub(super) fn available() -> bool {
    std::arch::is_x86_feature_detected!("vaes")
        && std::arch::is_x86_feature_detected!("vpclmulqdq")
        && std::arch::is_x86_feature_detected!("avx512f")
        && std::arch::is_x86_feature_detected!("avx512dq")
        && std::arch::is_x86_feature_detected!("avx512bw")
        && std::arch::is_x86_feature_detected!("avx512vl")
}

pub(super) struct AsmCipher(Box<MaybeUninit<ffi::EVP_AEAD_CTX>>);

unsafe impl Send for AsmCipher {}
unsafe impl Sync for AsmCipher {}
impl ZeroizeOnDrop for AsmCipher {}

impl AsmCipher {
    fn allocate() -> Self {
        let mut owned = Box::<ffi::EVP_AEAD_CTX>::new_uninit();
        unsafe { ffi::EVP_AEAD_CTX_zero(owned.as_mut_ptr()) };
        Self(owned)
    }

    fn init(&mut self, key: &[u8; 32], tag_len: usize) -> Result<(), ()> {
        let ok = unsafe {
            ffi::EVP_AEAD_CTX_init(
                self.0.as_mut_ptr(),
                ffi::EVP_aead_aes_256_gcm(),
                key.as_ptr(),
                key.len(),
                tag_len,
                ptr::null_mut(),
            )
        };
        if ok == 1 {
            Ok(())
        } else {
            Err(())
        }
    }

    pub(super) fn new(key: &[u8; 32]) -> Result<Self, ()> {
        let mut cipher = Self::allocate();
        cipher.init(key, 16)?;
        Ok(cipher)
    }

    pub(super) fn encrypt(
        &self,
        nonce: &[u8; 12],
        aad: &[u8],
        input: &[u8],
        body: &mut [u8],
        tag: &mut [u8],
    ) -> Result<(), ()> {
        if body.len() != input.len() || tag.len() != 16 {
            return Err(());
        }
        let mut written = 0;
        let ok = unsafe {
            ffi::EVP_AEAD_CTX_seal_scatter(
                self.0.as_ptr(),
                body.as_mut_ptr(),
                tag.as_mut_ptr(),
                &mut written,
                tag.len(),
                nonce.as_ptr(),
                nonce.len(),
                input.as_ptr(),
                input.len(),
                ptr::null(),
                0,
                aad.as_ptr(),
                aad.len(),
            )
        };
        if ok == 1 && written == tag.len() {
            Ok(())
        } else {
            Err(())
        }
    }

    pub(super) fn decrypt(
        &self,
        nonce: &[u8; 12],
        aad: &[u8],
        input: &[u8],
        tag: &[u8],
        output: &mut [u8],
    ) -> Result<(), ()> {
        if output.len() != input.len() || tag.len() != 16 {
            return Err(());
        }
        let ok = unsafe {
            ffi::EVP_AEAD_CTX_open_gather(
                self.0.as_ptr(),
                output.as_mut_ptr(),
                nonce.as_ptr(),
                nonce.len(),
                input.as_ptr(),
                input.len(),
                tag.as_ptr(),
                tag.len(),
                aad.as_ptr(),
                aad.len(),
            )
        };
        if ok == 1 {
            Ok(())
        } else {
            Err(())
        }
    }

    fn scrub(&mut self) {
        unsafe {
            ffi::EVP_AEAD_CTX_cleanup(self.0.as_mut_ptr());
            zeroize_flat_type(&mut *self.0);
        }
    }
}

impl Drop for AsmCipher {
    fn drop(&mut self) {
        self.scrub();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn assert_wiped(cipher: &AsmCipher) {
        let mut p = cipher.0.as_ptr().cast::<u8>();
        for _ in 0..std::mem::size_of::<ffi::EVP_AEAD_CTX>() {
            assert_eq!(unsafe { p.read_volatile() }, 0);
            p = unsafe { p.add(1) };
        }
    }

    #[test]
    fn scrubs_success_and_failed_init() {
        let mut cipher = AsmCipher::new(&[0x3c; 32]).unwrap();
        cipher.scrub();
        assert_wiped(&cipher);
        let mut cipher = AsmCipher::allocate();
        assert!(cipher.init(&[0x42; 32], 17).is_err());
        cipher.scrub();
        assert_wiped(&cipher);
    }

    #[test]
    fn threshold() {
        assert!(!bulk(65535));
        assert!(bulk(65536));
    }
}
