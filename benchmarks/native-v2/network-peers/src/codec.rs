use grammers_mtproto::{
    transport::{Intermediate, Tagged, Transport},
    DequeBuffer,
};
use mtproto_core::{
    crypto::OsRandom,
    transport::{encode_frame, FrameDecoder, Framing, Incoming, InputBuffer},
};
use std::io;

#[derive(Clone, Copy)]
pub enum Peer {
    Telegram,
    Grammers,
}

impl Peer {
    pub fn parse(name: &str) -> io::Result<Self> {
        match name {
            "telegram-core" => Ok(Self::Telegram),
            "grammers" => Ok(Self::Grammers),
            _ => Err(io::Error::other("unknown TCP peer")),
        }
    }

    pub fn writer(self, frame_capacity: usize) -> Writer {
        match self {
            Self::Telegram => {
                Writer::Telegram(OsRandom::new(), Vec::with_capacity(frame_capacity + 4))
            }
            Self::Grammers => Writer::Grammers(
                Intermediate::new(),
                DequeBuffer::with_capacity(frame_capacity, 4),
            ),
        }
    }

    pub fn reader(self) -> Reader {
        match self {
            Self::Telegram => Reader::Telegram(
                FrameDecoder::with_max_len(Framing::Intermediate, 1 << 20),
                InputBuffer::new(),
            ),
            Self::Grammers => Reader::Grammers(Intermediate::new(), GrammersBuffer::default()),
        }
    }
}

pub enum Writer {
    Telegram(OsRandom, Vec<u8>),
    Grammers(Intermediate, DequeBuffer<u8>),
}

impl Writer {
    pub fn init_tag(&mut self) -> [u8; 4] {
        match self {
            Self::Telegram(..) => Framing::Intermediate.plain_prefix().try_into().unwrap(),
            Self::Grammers(codec, _) => codec.init_tag(),
        }
    }

    pub fn encode(&mut self, payload: &[u8]) -> &[u8] {
        match self {
            Self::Telegram(rng, boxed) => {
                boxed.clear();
                encode_frame(Framing::Intermediate, payload, false, rng, boxed);
                boxed
            }
            Self::Grammers(codec, boxed) => {
                boxed.clear();
                boxed.extend_back(payload);
                codec.pack(boxed);
                &boxed[..]
            }
        }
    }
}

#[derive(Default)]
pub struct GrammersBuffer {
    input: Vec<u8>,
    used: usize,
}

pub enum Reader {
    Telegram(FrameDecoder, InputBuffer),
    Grammers(Intermediate, GrammersBuffer),
}

impl Reader {
    pub fn append(&mut self, bytes: &[u8]) {
        match self {
            Self::Telegram(_, input) => input.extend(bytes),
            Self::Grammers(_, input) => {
                if input.used != 0 && input.used >= input.input.len() / 2 {
                    let len = input.input.len() - input.used;
                    input.input.copy_within(input.used.., 0);
                    input.input.truncate(len);
                    input.used = 0;
                }
                input.input.extend_from_slice(bytes);
            }
        }
    }

    pub fn decode(&mut self, expected: &[u8]) -> io::Result<Option<u64>> {
        match self {
            Self::Telegram(codec, input) => match codec.decode(input).map_err(io::Error::other)? {
                Some(Incoming::Packet(packet)) => {
                    super::fixture::verify(&packet, expected).map(Some)
                }
                None => Ok(None),
                _ => Err(io::Error::other("unexpected Telegram transport frame")),
            },
            Self::Grammers(codec, input) => {
                let bytes = &mut input.input[input.used..];
                if bytes.len() < 8 {
                    return Ok(None);
                }
                let len = u32::from_le_bytes(bytes[..4].try_into().unwrap()) as usize;
                if len != expected.len() + 8 {
                    return Err(io::Error::other(
                        "unexpected Grammers transport frame length",
                    ));
                }
                if bytes.len() < len + 4 {
                    return Ok(None);
                }
                let offset = codec
                    .unpack(&mut bytes[..len + 4])
                    .map_err(io::Error::other)?;
                if offset.next_offset != len + 4 {
                    return Err(io::Error::other("unexpected Grammers frame boundary"));
                }
                let id = super::fixture::verify(&bytes[offset.data_range], expected)?;
                input.used += offset.next_offset;
                Ok(Some(id))
            }
        }
    }

    pub fn is_empty(&self) -> bool {
        match self {
            Self::Telegram(_, input) => input.is_empty(),
            Self::Grammers(_, input) => input.used == input.input.len(),
        }
    }
}
