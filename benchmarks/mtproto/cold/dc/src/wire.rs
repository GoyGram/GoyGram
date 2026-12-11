use std::io::{self, Read, Write};
use std::time::{SystemTime, UNIX_EPOCH};

pub const LIMIT: usize = (1 << 20) + 2048;

pub fn invalid(s: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, s)
}

pub fn read_frame(r: &mut impl Read) -> io::Result<Vec<u8>> {
    let mut header = [0; 4];
    r.read_exact(&mut header)?;
    let n = u32::from_le_bytes(header) as usize;
    if n == 0 || n > LIMIT || n % 4 != 0 {
        return Err(invalid("invalid intermediate frame length"));
    }
    let mut out = vec![0; n];
    r.read_exact(&mut out)?;
    Ok(out)
}

pub fn write_frame(w: &mut impl Write, payload: &[u8]) -> io::Result<()> {
    if payload.is_empty() || payload.len() > LIMIT || payload.len() % 4 != 0 {
        return Err(invalid("invalid outgoing frame length"));
    }
    let mut frame = Vec::with_capacity(4 + payload.len());
    frame.extend_from_slice(&(payload.len() as u32).to_le_bytes());
    frame.extend_from_slice(payload);
    w.write_all(&frame)
}

pub fn unix() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs()
}

pub fn message_id(last: &mut u64) -> u64 {
    let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap();
    let id = ((now.as_secs() << 32) | ((u64::from(now.subsec_nanos()) << 32) / 1_000_000_000)) & !3;
    *last = id.max(*last + 4);
    *last | 1
}

pub fn u32s(out: &mut Vec<u8>, values: &[u32]) {
    values
        .iter()
        .for_each(|v| out.extend_from_slice(&v.to_le_bytes()));
}

pub fn u64s(out: &mut Vec<u8>, values: &[u64]) {
    values
        .iter()
        .for_each(|v| out.extend_from_slice(&v.to_le_bytes()));
}

pub fn put_bytes(out: &mut Vec<u8>, data: &[u8]) {
    let prefix = if data.len() < 254 {
        out.push(data.len() as u8);
        1
    } else {
        out.push(254);
        out.extend_from_slice(&(data.len() as u32).to_le_bytes()[..3]);
        4
    };
    out.extend_from_slice(data);
    out.resize(out.len() + (4 - ((prefix + data.len()) % 4)) % 4, 0);
}

pub struct Cursor<'a> {
    pub rest: &'a [u8],
}

impl<'a> Cursor<'a> {
    pub fn new(rest: &'a [u8]) -> Self {
        Self { rest }
    }
    pub fn take(&mut self, n: usize) -> io::Result<&'a [u8]> {
        if n > self.rest.len() {
            return Err(invalid("truncated TL field"));
        }
        let (field, rest) = self.rest.split_at(n);
        self.rest = rest;
        Ok(field)
    }
    pub fn u32(&mut self) -> io::Result<u32> {
        Ok(u32::from_le_bytes(self.take(4)?.try_into().unwrap()))
    }
    pub fn u64(&mut self) -> io::Result<u64> {
        Ok(u64::from_le_bytes(self.take(8)?.try_into().unwrap()))
    }
    pub fn bytes(&mut self) -> io::Result<&'a [u8]> {
        let b = self.take(1)?[0];
        let (length, width) = match b {
            255 => return Err(invalid("invalid TL byte-string prefix")),
            254 => {
                let p = self.take(3)?;
                let n = u32::from_le_bytes([p[0], p[1], p[2], 0]) as usize;
                if n < 254 {
                    return Err(invalid("noncanonical TL byte-string prefix"));
                }
                (n, 4)
            }
            _ => (b as usize, 1),
        };
        let data = self.take(length)?;
        self.take((4 - ((length + width) % 4)) % 4)?;
        Ok(data)
    }
}
