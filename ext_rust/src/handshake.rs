use crypto_bigint::{
    modular::{FixedMontyForm, FixedMontyParams},
    JacobiSymbol, Odd, U2048,
};
use pyo3::{
    exceptions::{PyRuntimeError, PyValueError},
    prelude::*,
    types::PyBytes,
};
use sha2::{Digest, Sha256};
use zeroize::{Zeroize, Zeroizing};

type Params = FixedMontyParams<{ U2048::LIMBS }>;

pub(crate) const TELEGRAM_GROUP_DIGEST: [u8; 32] = [
    0x02, 0xf8, 0x5e, 0x76, 0x87, 0xfc, 0x6f, 0x33, 0xba, 0x67, 0x82, 0x26, 0xa9, 0x63, 0xb3, 0xc8,
    0xa1, 0x91, 0xb4, 0x7c, 0x89, 0x0c, 0xf3, 0x0d, 0xeb, 0xe1, 0x7c, 0x1d, 0x62, 0x3b, 0x5a, 0xf1,
];

fn public_value(
    params: &Params,
    modulus: &Odd<U2048>,
    known: bool,
    value: &U2048,
) -> Result<(), &'static str> {
    let upper = modulus.wrapping_sub(&U2048::ONE);
    let margin = U2048::ONE.shl_vartime(1984);
    if *value <= U2048::ONE || *value >= upper {
        return Err("g_a is not within (1, dh_prime - 1)");
    }
    if *value < margin || *value > modulus.wrapping_sub(&margin) {
        return Err("g_a is outside the recommended safety range");
    }
    let valid = if known {
        value.jacobi_symbol_vartime(modulus) == JacobiSymbol::One
    } else {
        let power = FixedMontyForm::new(value, params)
            .pow_vartime(&upper.shr_vartime(1))
            .retrieve();
        power == U2048::ONE || power == upper
    };
    if !valid {
        return Err("g_a fails the subgroup check");
    }
    Ok(())
}

pub(crate) fn exchange(
    modulus: U2048,
    peer: U2048,
    generator: u32,
) -> Result<([u8; 256], Zeroizing<[u8; 256]>), &'static str> {
    if modulus.bit_width_vartime() != 2048 {
        return Err("dh_prime is not a 2048-bit number");
    }
    let odd = Option::from(Odd::new(modulus)).ok_or("dh_prime is not odd")?;
    let digest: [u8; 32] = Sha256::digest(modulus.to_be_bytes()).into();
    let known = digest == TELEGRAM_GROUP_DIGEST;
    let params = Params::new_vartime(odd);
    public_value(&params, &odd, known, &peer)?;
    let mut random = Zeroizing::new([0u8; 256]);
    getrandom::fill(&mut *random).map_err(|_| "Unable to generate an MTProto DH exponent")?;
    #[cfg(all(
        feature = "gcm-asm",
        target_arch = "x86_64",
        target_os = "linux",
        target_env = "gnu"
    ))]
    if known && crate::handshake_asm::available() {
        let (own, shared) = crate::handshake_asm::pow_pair(
            &modulus.to_be_bytes().into(),
            generator,
            &peer.to_be_bytes().into(),
            &random,
        )?;
        public_value(&params, &odd, known, &U2048::from_be_slice(&own))?;
        return Ok((own, shared));
    }
    let exponent = Zeroizing::new(U2048::from_be_slice(&*random));
    let own = FixedMontyForm::new(&U2048::from(generator), &params)
        .pow_amm(&exponent)
        .retrieve();
    public_value(&params, &odd, known, &own)?;
    let mut secret = FixedMontyForm::new(&peer, &params).pow_amm(&exponent);
    let mut shared = secret.retrieve();
    let mut encoded = shared.to_be_bytes();
    let mut shared_bytes = Zeroizing::new([0u8; 256]);
    shared_bytes.copy_from_slice(encoded.as_ref());
    encoded.zeroize();
    shared.zeroize();
    secret.zeroize();
    Ok((own.to_be_bytes().into(), shared_bytes))
}

#[pyfunction]
pub(crate) fn mtproto_dh_exchange(
    py: Python<'_>,
    modulus: &[u8],
    peer: &[u8],
    generator: u32,
) -> PyResult<(Py<PyBytes>, Py<PyBytes>)> {
    if modulus.len() != 256 || peer.len() != 256 || !(2..=7).contains(&generator) {
        return Err(PyValueError::new_err("Invalid MTProto DH input"));
    }
    let modulus = U2048::from_be_slice(modulus);
    let peer = U2048::from_be_slice(peer);
    let (public, shared) = py
        .allow_threads(move || exchange(modulus, peer, generator))
        .map_err(PyRuntimeError::new_err)?;
    Ok((
        PyBytes::new(py, &public).unbind(),
        PyBytes::new(py, &*shared).unbind(),
    ))
}

fn mul_mod(a: u64, b: u64, modulus: u64) -> u64 {
    (u128::from(a) * u128::from(b) % u128::from(modulus)) as u64
}

fn gcd(mut a: u64, mut b: u64) -> u64 {
    while b != 0 {
        (a, b) = (b, a % b);
    }
    a
}

fn is_prime(n: u64) -> bool {
    if n < 2 {
        return false;
    }
    for p in [2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37] {
        if n % p == 0 {
            return n == p;
        }
    }
    let shift = (n - 1).trailing_zeros();
    for base in [2, 325, 9375, 28178, 450775, 9780504, 1795265022] {
        let mut base = base % n;
        if base == 0 {
            continue;
        }
        let mut exp = (n - 1) >> shift;
        let mut x = 1;
        while exp != 0 {
            if exp & 1 == 1 {
                x = mul_mod(x, base, n);
            }
            base = mul_mod(base, base, n);
            exp >>= 1;
        }
        if x != 1
            && x != n - 1
            && !(1..shift).any(|_| {
                x = mul_mod(x, x, n);
                x == n - 1
            })
        {
            return false;
        }
    }
    true
}

fn mix(mut x: u64) -> u64 {
    x = (x ^ (x >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
    x = (x ^ (x >> 27)).wrapping_mul(0x94d049bb133111eb);
    x ^ (x >> 31)
}

fn brent(n: u64, seed: u64) -> Option<u64> {
    const LIMIT: usize = 1 << 19;
    let c = 1 + mix(seed) % (n - 1);
    let step = |value: u64| {
        ((u128::from(value) * u128::from(value) + u128::from(c)) % u128::from(n)) as u64
    };
    let mut y = 1 + mix(seed.wrapping_add(1)) % (n - 1);
    let mut span = 1;
    let mut used = 0;
    while used + 2 * span <= LIMIT {
        let x = y;
        for _ in 0..span {
            y = step(y);
        }
        let mut done = 0;
        while done < span {
            let batch = (span - done).min(64);
            let backup = y;
            let mut product = 1;
            for _ in 0..batch {
                y = step(y);
                product = mul_mod(product, x.abs_diff(y), n);
            }
            let factor = gcd(product, n);
            if factor == n {
                let mut back = backup;
                for _ in 0..batch {
                    back = step(back);
                    let candidate = gcd(x.abs_diff(back), n);
                    if candidate > 1 && candidate < n {
                        return Some(candidate);
                    }
                }
                return None;
            }
            if factor > 1 {
                return Some(factor);
            }
            done += batch;
        }
        used += 2 * span;
        span *= 2;
    }
    None
}

pub(crate) fn factor(n: u64) -> Option<(u32, u32)> {
    if n < 4 || is_prime(n) {
        return None;
    }
    let p = if n % 2 == 0 {
        2
    } else {
        (0u64..12).find_map(|i| brent(n, mix(n.wrapping_add(i))))?
    };
    let q = n / p;
    if !is_prime(p) || !is_prime(q) {
        return None;
    }
    Some((p.min(q).try_into().ok()?, p.max(q).try_into().ok()?))
}

#[pyfunction]
pub(crate) fn mtproto_factor_pq(py: Python<'_>, pq: u64) -> PyResult<(u32, u32)> {
    py.allow_threads(move || factor(pq))
        .ok_or_else(|| PyValueError::new_err("Invalid or unfactorable MTProto pq"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn factors_generic_pairs_and_rejects_malformed_values() {
        for (a, b) in [
            (17u32, 43u32),
            (65521, 104729),
            (1229739323, 1402015859),
            (4294967279, 4294967291),
        ] {
            assert_eq!(factor(u64::from(a) * u64::from(b)), Some((a, b)));
        }
        assert_eq!(factor(27), None);
        assert_eq!(factor(4294967291), None);
        assert_eq!(factor(0), None);
    }
}
