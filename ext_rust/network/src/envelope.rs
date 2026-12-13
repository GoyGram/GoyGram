use flate2::bufread::GzDecoder;
use std::{
    io::{self, Read},
    ops::Range,
    sync::Arc,
};

pub const CONTAINER: u32 = 0x73f1f8dc;
pub const RPC: u32 = 0xf35c6d01;
const GZIP: u32 = 0x3072cfa1;

#[derive(Clone)]
pub struct Payload {
    data: Arc<Vec<u8>>,
    range: Range<usize>,
}
impl Payload {
    pub fn new(data: Vec<u8>) -> Self {
        Self {
            range: 0..data.len(),
            data: Arc::new(data),
        }
    }
    pub fn bytes(&self) -> &[u8] {
        &self.data[self.range.clone()]
    }
    pub fn slice(&self, range: Range<usize>) -> io::Result<Self> {
        self.bytes().get(range.clone()).ok_or_else(invalid)?;
        Ok(Self {
            data: self.data.clone(),
            range: self.range.start + range.start..self.range.start + range.end,
        })
    }
    pub fn field(&self, offset: usize) -> io::Result<Self> {
        let data = self.bytes().get(offset..).ok_or_else(invalid)?;
        let (start, size) = match data.first() {
            Some(254) if data.len() >= 4 => (
                4,
                u32::from_le_bytes([data[1], data[2], data[3], 0]) as usize,
            ),
            Some(&n) if n < 254 => (1, n as usize),
            _ => return Err(invalid()),
        };
        if (start + size).next_multiple_of(4) != data.len() {
            return Err(invalid());
        }
        self.slice(offset + start..offset + start + size)
    }
}

pub struct Message {
    pub id: i64,
    pub seq: i32,
    pub request: Option<i64>,
    pub cid: u32,
    pub body: Payload,
}

fn invalid() -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, "invalid MTProto envelope")
}
fn unpack(mut data: &[u8], budget: &mut usize) -> io::Result<Payload> {
    let mut output = Vec::new();
    for _ in 0..64 {
        let mut decoder = GzDecoder::new(data);
        decoder
            .by_ref()
            .take((*budget + 1) as u64)
            .read_to_end(&mut output)?;
        if output.len() > *budget {
            return Err(invalid());
        }
        data = decoder.into_inner();
        if data.is_empty() || (data[0] == 0 && data.iter().all(|b| *b == 0)) {
            *budget -= output.len();
            return Ok(Payload::new(output));
        }
    }
    Err(invalid())
}

pub fn decode(id: i64, seq: i32, body: Payload) -> io::Result<Vec<Message>> {
    let mut messages = Vec::new();
    visit(id, seq, None, body, 0, &mut (1 << 24), &mut messages)?;
    Ok(messages)
}
fn visit(
    id: i64,
    seq: i32,
    request: Option<i64>,
    body: Payload,
    depth: u8,
    budget: &mut usize,
    out: &mut Vec<Message>,
) -> io::Result<()> {
    let bytes = body.bytes();
    if depth > 32 || out.len() >= 4096 || bytes.len() < 4 || !bytes.len().is_multiple_of(4) {
        return Err(invalid());
    }
    let cid = u32::from_le_bytes(bytes[..4].try_into().unwrap());
    match cid {
        GZIP => {
            let packed = body.field(4)?;
            let next = unpack(packed.bytes(), budget)?;
            visit(id, seq, request, next, depth + 1, budget, out)?;
        }
        RPC if request.is_none() => {
            if bytes.len() < 16 {
                return Err(invalid());
            }
            let req = i64::from_le_bytes(bytes[4..12].try_into().unwrap());
            visit(
                id,
                seq,
                Some(req),
                body.slice(12..bytes.len())?,
                depth + 1,
                budget,
                out,
            )?;
        }
        CONTAINER if request.is_none() => {
            if bytes.len() < 8 {
                return Err(invalid());
            }
            let count = u32::from_le_bytes(bytes[4..8].try_into().unwrap()) as usize;
            if count > 1024 || count > (bytes.len() - 8) / 20 {
                return Err(invalid());
            }
            out.push(Message {
                id,
                seq,
                request,
                cid,
                body: body.slice(0..8)?,
            });
            let mut pos = 8;
            for _ in 0..count {
                let header = bytes.get(pos..pos + 16).ok_or_else(invalid)?;
                let child = i64::from_le_bytes(header[..8].try_into().unwrap());
                let child_seq = i32::from_le_bytes(header[8..12].try_into().unwrap());
                let size = u32::from_le_bytes(header[12..16].try_into().unwrap()) as usize;
                if child <= 0 || child & 1 == 0 || child >= id || size > bytes.len() {
                    return Err(invalid());
                }
                pos += 16;
                visit(
                    child,
                    child_seq,
                    None,
                    body.slice(pos..pos + size)?,
                    depth + 1,
                    budget,
                    out,
                )?;
                pos += size;
            }
            if pos != bytes.len() {
                return Err(invalid());
            }
        }
        _ => out.push(Message {
            id,
            seq,
            request,
            cid,
            body,
        }),
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    fn gzip(data: &[u8]) -> Vec<u8> {
        let mut encoder = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
        encoder.write_all(data).unwrap();
        encoder.finish().unwrap()
    }
    #[test]
    fn unwrap_container_rpc_gzip() {
        let mut payload = RPC.to_le_bytes().to_vec();
        payload.extend(8i64.to_le_bytes());
        payload.extend(GZIP.to_le_bytes());
        let packed = gzip(&0x997275b5u32.to_le_bytes());
        payload.push(packed.len() as u8);
        payload.extend(packed);
        payload.resize(payload.len().next_multiple_of(4), 0);
        let mut body = CONTAINER.to_le_bytes().to_vec();
        body.extend(1u32.to_le_bytes());
        body.extend(11i64.to_le_bytes());
        body.extend(1i32.to_le_bytes());
        body.extend((payload.len() as i32).to_le_bytes());
        body.extend(payload);
        assert!(decode(11, 0, Payload::new(body.clone())).is_err());
        let events = decode(13, 0, Payload::new(body)).unwrap();
        assert_eq!(events.len(), 2);
        assert_eq!(events[1].request, Some(8));
        assert_eq!(events[1].cid, 0x997275b5);
    }
    #[test]
    fn enforce_aggregate_and_member_limits() {
        assert!(unpack(&gzip(&[1; 128]), &mut 127).is_err());
        assert!(unpack(&gzip(&[1]).repeat(65), &mut 1024).is_err());
        let mut budget = 16;
        assert!(unpack(&gzip(&[1; 12]), &mut budget).is_ok());
        assert!(unpack(&gzip(&[1; 8]), &mut budget).is_err());
    }
    #[test]
    fn file_part_is_a_slice_of_the_original_buffer() {
        let data = Payload::new(vec![3, 1, 2, 3]);
        let field = data.field(0).unwrap();
        assert_eq!(field.bytes().as_ptr(), data.bytes()[1..].as_ptr());
        assert_eq!(field.bytes(), [1, 2, 3]);
    }
}
