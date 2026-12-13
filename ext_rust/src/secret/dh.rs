use crate::handshake::TELEGRAM_GROUP_DIGEST;
use crate::secret::crypto::sha256_one;
use crypto_bigint::{
    modular::{FixedMontyForm, FixedMontyParams},
    JacobiSymbol, Odd, U2048,
};
#[cfg(not(all(
    feature = "gcm-asm",
    target_arch = "x86_64",
    target_os = "linux",
    target_env = "gnu"
)))]
use zeroize::Zeroize;
use zeroize::Zeroizing;

type Params = FixedMontyParams<{ U2048::LIMBS }>;

fn mod_small(n: &U2048, m: u64) -> u64 {
    let mut rem = 0u128;
    let m128 = u128::from(m);
    for &b in n.to_be_bytes().as_ref() {
        rem = ((rem << 8) | u128::from(b)) % m128;
    }
    rem as u64
}

fn miller_rabin_u2048(n: &U2048) -> bool {
    let Some(odd) = Option::<Odd<U2048>>::from(Odd::new(*n)) else {
        return false;
    };
    let n_minus_1 = n.wrapping_sub(&U2048::ONE);
    let shift = n_minus_1.trailing_zeros();
    let d = n_minus_1.shr_vartime(shift);
    let params = Params::new_vartime(odd);
    let one = FixedMontyForm::one(&params);
    let minus_one = FixedMontyForm::new(&n_minus_1, &params);
    let bases: [u32; 12] = [2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37];
    for base in bases {
        let mut x = FixedMontyForm::new(&U2048::from(base), &params).pow_vartime(&d);
        if x == one || x == minus_one {
            continue;
        }
        let mut passed = false;
        for _ in 1..shift {
            x = x.square();
            if x == minus_one {
                passed = true;
                break;
            }
            if x == one {
                return false;
            }
        }
        if !passed {
            return false;
        }
    }
    true
}

pub(crate) fn validate_dh_group(p_bytes: &[u8; 256], g: u32) -> Result<(), &'static str> {
    if !(2..=7).contains(&g) {
        return Err("unsupported DH generator");
    }
    let p = U2048::from_be_slice(p_bytes);
    if p.bit_width_vartime() != 2048 {
        return Err("DH prime is not 2048 bits");
    }
    let digest = sha256_one(p_bytes);
    if digest == TELEGRAM_GROUP_DIGEST && g == 3 {
        return Ok(());
    }
    let ok_g = match g {
        2 => mod_small(&p, 8) == 7,
        3 => mod_small(&p, 3) == 2,
        4 => true,
        5 => matches!(mod_small(&p, 5), 1 | 4),
        6 => matches!(mod_small(&p, 24), 19 | 23),
        7 => matches!(mod_small(&p, 7), 3 | 5 | 6),
        _ => false,
    };
    if !ok_g {
        return Err("DH generator fails quadratic residue check");
    }
    if !miller_rabin_u2048(&p) {
        return Err("DH prime failed primality test");
    }
    let q = p.wrapping_sub(&U2048::ONE).shr_vartime(1);
    if !miller_rabin_u2048(&q) {
        return Err("DH prime is not a safe prime");
    }
    Ok(())
}

pub(crate) fn validate_dh_public(p_bytes: &[u8; 256], val_bytes: &[u8; 256]) -> Result<(), &'static str> {
    let p = U2048::from_be_slice(p_bytes);
    let v = U2048::from_be_slice(val_bytes);
    let odd = Option::<Odd<U2048>>::from(Odd::new(p)).ok_or("DH prime is not odd")?;
    let upper = p.wrapping_sub(&U2048::ONE);
    let margin = U2048::ONE.shl_vartime(1984);
    if v <= U2048::ONE || v >= upper {
        return Err("DH public value out of range");
    }
    if v < margin || v > p.wrapping_sub(&margin) {
        return Err("DH public value outside safety margin");
    }
    let known = sha256_one(p_bytes) == TELEGRAM_GROUP_DIGEST;
    let valid = if known {
        v.jacobi_symbol_vartime(&odd) == JacobiSymbol::One
    } else {
        let params = Params::new_vartime(odd);
        let power = FixedMontyForm::new(&v, &params)
            .pow_vartime(&upper.shr_vartime(1))
            .retrieve();
        power == U2048::ONE || power == upper
    };
    if !valid {
        return Err("DH public value fails subgroup check");
    }
    Ok(())
}

fn mix_secret(server_random: &[u8]) -> Result<Zeroizing<[u8; 256]>, &'static str> {
    let mut secret = Zeroizing::new([0u8; 256]);
    getrandom::fill(&mut *secret).map_err(|_| "random generator failed")?;
    for (i, b) in secret.iter_mut().enumerate() {
        if i < server_random.len() {
            *b ^= server_random[i];
        }
    }
    Ok(secret)
}

#[cfg(all(
    feature = "gcm-asm",
    target_arch = "x86_64",
    target_os = "linux",
    target_env = "gnu"
))]
fn modpow_asm_one(
    modulus: &[u8; 256],
    base: &[u8; 256],
    exponent: &[u8; 256],
) -> Result<Zeroizing<[u8; 256]>, &'static str> {
    use aws_lc_sys::{
        BN_CTX_free, BN_CTX_new, BN_MONT_CTX_free, BN_MONT_CTX_new_for_modulus, BN_bin2bn,
        BN_bn2bin_padded, BN_clear_free, BN_mod_exp_mont_consttime, BN_new,
    };
    use std::ptr::null_mut;

    unsafe {
        let m = BN_bin2bn(modulus.as_ptr(), 256, null_mut());
        let b = BN_bin2bn(base.as_ptr(), 256, null_mut());
        let e = BN_bin2bn(exponent.as_ptr(), 256, null_mut());
        let r = BN_new();
        let ctx = BN_CTX_new();
        if m.is_null() || b.is_null() || e.is_null() || r.is_null() || ctx.is_null() {
            if !m.is_null() { BN_clear_free(m); }
            if !b.is_null() { BN_clear_free(b); }
            if !e.is_null() { BN_clear_free(e); }
            if !r.is_null() { BN_clear_free(r); }
            if !ctx.is_null() { BN_CTX_free(ctx); }
            return Err("DH exponentiation allocation failed");
        }
        let mont = BN_MONT_CTX_new_for_modulus(m, ctx);
        let mut out = Zeroizing::new([0u8; 256]);
        let ok = if !mont.is_null() {
            let res = BN_mod_exp_mont_consttime(r, b, e, m, ctx, mont);
            BN_MONT_CTX_free(mont);
            res == 1 && BN_bn2bin_padded(out.as_mut_ptr(), 256, r) == 1
        } else {
            false
        };
        BN_clear_free(m);
        BN_clear_free(b);
        BN_clear_free(e);
        BN_clear_free(r);
        BN_CTX_free(ctx);
        if ok {
            Ok(out)
        } else {
            Err("DH exponentiation failed")
        }
    }
}

fn modpow(
    modulus: &[u8; 256],
    base: &[u8; 256],
    exponent: &[u8; 256],
) -> Result<Zeroizing<[u8; 256]>, &'static str> {
    #[cfg(all(
        feature = "gcm-asm",
        target_arch = "x86_64",
        target_os = "linux",
        target_env = "gnu"
    ))]
    {
        return modpow_asm_one(modulus, base, exponent);
    }
    #[cfg(not(all(
        feature = "gcm-asm",
        target_arch = "x86_64",
        target_os = "linux",
        target_env = "gnu"
    )))]
    {
        let p = U2048::from_be_slice(modulus);
        let odd = Option::<Odd<U2048>>::from(Odd::new(p)).ok_or("DH prime is not odd")?;
        let params = Params::new_vartime(odd);
        let exp = Zeroizing::new(U2048::from_be_slice(exponent));
        let mut res = FixedMontyForm::new(&U2048::from_be_slice(base), &params).pow_amm(&exp);
        let mut val = res.retrieve();
        let mut encoded = val.to_be_bytes();
        let mut out = Zeroizing::new([0u8; 256]);
        out.copy_from_slice(encoded.as_ref());
        encoded.zeroize();
        val.zeroize();
        res.zeroize();
        Ok(out)
    }
}

pub(crate) fn dh_generate_keypair(
    p: &[u8; 256],
    g: u32,
    server_random: &[u8],
) -> Result<(Zeroizing<[u8; 256]>, [u8; 256]), &'static str> {
    let mut base = [0u8; 256];
    base[252..].copy_from_slice(&g.to_be_bytes());
    for _ in 0..8 {
        let secret = mix_secret(server_random)?;
        let pub_val = modpow(p, &base, &secret)?;
        if validate_dh_public(p, &pub_val).is_ok() {
            return Ok((secret, *pub_val));
        }
    }
    Err("unable to generate valid DH keypair")
}

pub(crate) fn dh_compute_shared(
    p: &[u8; 256],
    peer_pub: &[u8; 256],
    secret: &[u8; 256],
) -> Result<Zeroizing<[u8; 256]>, &'static str> {
    validate_dh_public(p, peer_pub)?;
    modpow(p, peer_pub, secret)
}

pub(crate) fn dh_accept(
    p: &[u8; 256],
    g: u32,
    peer_pub: &[u8; 256],
    server_random: &[u8],
) -> Result<([u8; 256], Zeroizing<[u8; 256]>), &'static str> {
    validate_dh_public(p, peer_pub)?;
    let (secret, g_b) = dh_generate_keypair(p, g, server_random)?;
    let shared = modpow(p, peer_pub, &secret)?;
    Ok((g_b, shared))
}
