use aws_lc_sys::{
    BN_CTX_free, BN_CTX_new, BN_MONT_CTX_free, BN_MONT_CTX_new_for_modulus, BN_bin2bn,
    BN_bn2bin_padded, BN_clear_free, BN_mod_exp_mont_consttime_x2, BN_new, BIGNUM, BN_CTX,
    BN_MONT_CTX,
};
use std::ptr::{null_mut, NonNull};
use zeroize::Zeroizing;

const FAILURE: &str = "Native MTProto DH exponentiation failed";

struct Big(NonNull<BIGNUM>);

impl Big {
    fn from_bytes(bytes: &[u8; 256]) -> Result<Self, &'static str> {
        NonNull::new(unsafe { BN_bin2bn(bytes.as_ptr(), bytes.len(), null_mut()) })
            .map(Self)
            .ok_or(FAILURE)
    }

    fn new() -> Result<Self, &'static str> {
        NonNull::new(unsafe { BN_new() }).map(Self).ok_or(FAILURE)
    }

    fn write(&self, bytes: &mut [u8; 256]) -> Result<(), &'static str> {
        if unsafe { BN_bn2bin_padded(bytes.as_mut_ptr(), bytes.len(), self.0.as_ptr()) } != 1 {
            return Err(FAILURE);
        }
        Ok(())
    }
}

impl Drop for Big {
    fn drop(&mut self) {
        unsafe { BN_clear_free(self.0.as_ptr()) }
    }
}

struct Context(NonNull<BN_CTX>);

impl Drop for Context {
    fn drop(&mut self) {
        unsafe { BN_CTX_free(self.0.as_ptr()) }
    }
}

struct Montgomery(NonNull<BN_MONT_CTX>);

impl Drop for Montgomery {
    fn drop(&mut self) {
        unsafe { BN_MONT_CTX_free(self.0.as_ptr()) }
    }
}

pub(super) fn available() -> bool {
    std::arch::is_x86_feature_detected!("avx512ifma")
        && std::arch::is_x86_feature_detected!("avx512vl")
}

pub(super) fn pow_pair(
    modulus: &[u8; 256],
    generator: u32,
    peer: &[u8; 256],
    exponent: &[u8; 256],
) -> Result<([u8; 256], Zeroizing<[u8; 256]>), &'static str> {
    let mut base = [0; 256];
    base[252..].copy_from_slice(&generator.to_be_bytes());
    let (m, a, b, p) = (
        Big::from_bytes(modulus)?,
        Big::from_bytes(&base)?,
        Big::from_bytes(peer)?,
        Big::from_bytes(exponent)?,
    );
    let context = Context(NonNull::new(unsafe { BN_CTX_new() }).ok_or(FAILURE)?);
    let mont = Montgomery(
        NonNull::new(unsafe { BN_MONT_CTX_new_for_modulus(m.0.as_ptr(), context.0.as_ptr()) })
            .ok_or(FAILURE)?,
    );
    let public = Big::new()?;
    let secret = Big::new()?;
    let ok = unsafe {
        BN_mod_exp_mont_consttime_x2(
            public.0.as_ptr(),
            a.0.as_ptr(),
            p.0.as_ptr(),
            m.0.as_ptr(),
            mont.0.as_ptr(),
            secret.0.as_ptr(),
            b.0.as_ptr(),
            p.0.as_ptr(),
            m.0.as_ptr(),
            mont.0.as_ptr(),
            context.0.as_ptr(),
        )
    };
    if ok != 1 {
        return Err(FAILURE);
    }
    let mut encoded_public = [0; 256];
    let mut encoded_secret = Zeroizing::new([0; 256]);
    public.write(&mut encoded_public)?;
    secret.write(&mut encoded_secret)?;
    Ok((encoded_public, encoded_secret))
}
