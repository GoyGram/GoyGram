mod encrypted;
mod handshake;
mod wire;

use encrypted::PacketKey;
use flate2::read::GzDecoder;
use serde_json::json;
use sha2::{Digest, Sha256};
use sha3::{
    Shake256,
    digest::{ExtendableOutput, Update, XofReader},
};
use std::{
    collections::HashMap,
    env,
    io::{self, BufRead, Read, Write},
    net::{Ipv4Addr, Shutdown, TcpListener, TcpStream},
    sync::{
        Arc, Mutex,
        atomic::{AtomicU64, Ordering},
    },
    thread,
    time::Duration,
};
use wire::{Cursor, LIMIT, invalid, read_frame, u32s, u64s, unix, write_frame};

const CONTAINER: u32 = 0x73f1f8dc;
const PING: u32 = 0x7abe77ec;
const PING_DELAY: u32 = 0xf3427b8c;
const PONG: u32 = 0x347773c5;
const RESULT: u32 = 0xf35c6d01;
const TEXT: &str = "telegram loopback telegram loopback telegram loopback telegram loopback telegram loopback telegram loopback telegram loopback telegram loopback ";

fn vector_length(c: &mut Cursor<'_>, max: usize) -> io::Result<usize> {
    if c.u32()? != 0x1cb5c415 {
        return Err(invalid("wrong vector constructor"));
    }
    let n = c.u32()? as usize;
    if n > max {
        return Err(invalid("fixture vector is too large"));
    }
    Ok(n)
}

fn consume_json(c: &mut Cursor<'_>, depth: usize) -> io::Result<()> {
    if depth > 8 {
        return Err(invalid("initConnection JSON is too deep"));
    }
    match c.u32()? {
        0x3f6d7b68 => {}
        0xc7345e6a => {
            if !matches!(c.u32()?, 0x997275b5 | 0xbc799737) {
                return Err(invalid("wrong JSON Bool constructor"));
            }
        }
        0x2be0dfa4 => {
            c.u64()?;
        }
        0xb71e767a => {
            c.bytes()?;
        }
        0xf7444763 => {
            for _ in 0..vector_length(c, 64)? {
                consume_json(c, depth + 1)?;
            }
        }
        0x99c1d49d => {
            for _ in 0..vector_length(c, 64)? {
                if c.u32()? != 0xc0de1bd9 {
                    return Err(invalid("wrong JSON object value"));
                }
                c.bytes()?;
                consume_json(c, depth + 1)?;
            }
        }
        _ => return Err(invalid("unsupported JSONValue in initConnection")),
    }
    Ok(())
}

struct Fixture {
    count: AtomicU64,
    delay: Duration,
    prepared: Option<handshake::DhPool>,
    part: Vec<u8>,
    file: [[u8; 32]; 8],
    download: Option<Vec<u8>>,
    keys: Mutex<HashMap<[u8; 8], ([u8; 256], [u8; 8], std::time::Instant)>>,
}

impl Fixture {
    fn new(delay: Duration, prepare: Option<usize>, file_mode: bool) -> Self {
        let payload = |index, size| {
            let mut hash = Shake256::default();
            Update::update(&mut hash, &[index]);
            let mut out = vec![0; size];
            hash.finalize_xof().read(&mut out);
            out
        };
        Self {
            count: AtomicU64::new(0),
            delay,
            prepared: prepare.map(handshake::prepare_pool),
            part: payload(0, 32 << 10),
            keys: Mutex::new(HashMap::new()),
            file: std::array::from_fn(|i| Sha256::digest(payload(i as u8, 128 << 10)).into()),
            download: file_mode.then(|| (0..8).flat_map(|i| payload(i, 128 << 10)).collect()),
        }
    }
}

struct ReplyWire {
    stream: TcpStream,
    last: u64,
    seq: u32,
}

struct Client {
    key: PacketKey,
    io: Mutex<ReplyWire>,
    fixture: Arc<Fixture>,
    files: Mutex<HashMap<u64, u8>>,
}

impl Client {
    fn send(&self, session: [u8; 8], body: &[u8]) -> io::Result<()> {
        thread::sleep(self.fixture.delay);
        let mut wire = self.io.lock().unwrap();
        let seq = wire.seq;
        wire.seq = seq.wrapping_add(2);
        let answer = self.key.seal(session, body, &mut wire.last, seq);
        write_frame(&mut wire.stream, &answer)
    }

    fn item(
        self: &Arc<Self>,
        session: [u8; 8],
        id: u64,
        body: &[u8],
        depth: usize,
    ) -> io::Result<()> {
        if depth > 8 {
            return Err(invalid("TL wrapper nesting exceeds fixture limit"));
        }
        let mut c = Cursor::new(body);
        let ctor = c.u32()?;
        match ctor {
            CONTAINER => {
                let n = c.u32()? as usize;
                if n > 64 {
                    return Err(invalid("too many requests in fixture container"));
                }
                for _ in 0..n {
                    let msg = c.u64()?;
                    c.u32()?;
                    let length = c.u32()? as usize;
                    self.queue(session, msg, c.take(length)?.to_vec(), depth + 1);
                }
                if !c.rest.is_empty() {
                    return Err(invalid("extra container data"));
                }
                return Ok(());
            }
            0x62d6b459 => return Ok(()),
            PING | PING_DELAY => {
                let value = c.u64()?;
                if ctor == PING && value > 0 && self.fixture.download.is_some() {
                    self.fixture.count.fetch_add(1, Ordering::Relaxed);
                }
                let mut out = PONG.to_le_bytes().to_vec();
                u64s(&mut out, &[id, value]);
                return self.send(session, &out);
            }
            0xb921bd04 => {
                let count = c.u32()?;
                if !(1..=64).contains(&count) {
                    return Err(invalid("invalid future salt count"));
                }
                let now = unix() as u32;
                let mut out = Vec::new();
                u32s(&mut out, &[0xae500895]);
                u64s(&mut out, &[id]);
                u32s(&mut out, &[now, count]);
                for i in 0..count {
                    u32s(&mut out, &[now + 1800 * i, now + 1800 * (i + 1)]);
                    out.extend_from_slice(&self.key.salt);
                }
                return self.send(session, &out);
            }
            0x3072cfa1 => {
                let mut uncompressed = Vec::new();
                GzDecoder::new(c.bytes()?)
                    .take((LIMIT + 1) as u64)
                    .read_to_end(&mut uncompressed)?;
                if uncompressed.len() > LIMIT {
                    return Err(invalid("gzip packet exceeds fixture limit"));
                }
                return self.item(session, id, &uncompressed, depth + 1);
            }
            0xda9b0d0d => {
                c.u32()?;
                return self.item(session, id, c.rest, depth + 1);
            }
            0xc1cd5ea9 => {
                let flags = c.u32()?;
                c.u32()?;
                for _ in 0..6 {
                    c.bytes()?;
                }
                if flags & !3 != 0 {
                    return Err(invalid("unknown initConnection flags"));
                }
                if flags & 1 != 0 {
                    if c.u32()? != 0x75588b3f {
                        return Err(invalid("invalid InputClientProxy"));
                    }
                    c.bytes()?;
                    c.u32()?;
                }
                if flags & 2 != 0 {
                    consume_json(&mut c, 0)?;
                }
                return self.item(session, id, c.rest, depth + 1);
            }
            0xcb9f372d => {
                c.u64()?;
                return self.item(session, id, c.rest, depth + 1);
            }
            0x3dc4b4f0 => {
                let n = vector_length(&mut c, 64)?;
                c.take(n * 8)?;
                return self.item(session, id, c.rest, depth + 1);
            }
            0xbf9459b7 => return self.item(session, id, c.rest, depth + 1),
            _ => {}
        }
        let mut reply = Vec::new();
        u32s(&mut reply, &[RESULT]);
        u64s(&mut reply, &[id]);
        match ctor {
            0xedd4882a => u32s(&mut reply, &[0xa56c2a3e, 12, 4, 1797000000, 5, 0]),
            0xfef48f62 | 0x545cd15a | 0x1cc20387 | 0x983f9745 => {
                let flags = c.u32()?;
                let peer = c.u32()?;
                let text = c.bytes()?;
                let random_id = c.u64()?;
                if flags != 0
                    || peer != 0x7da07ec9
                    || text != TEXT.as_bytes()
                    || !(1..=4).contains(&random_id)
                {
                    return Err(invalid("unexpected messages.sendMessage fixture request"));
                }
                let n = random_id as u32;
                u32s(&mut reply, &[0x9015e101, 2, n, n, 1, 1797000000]);
            }
            0xb304a621 => {
                let file = c.u64()?;
                let index = c.u32()? as usize;
                let data = c.bytes()?;
                if file == 123 {
                    if index != 0 || data != self.fixture.part {
                        return Err(invalid("incorrect upload part payload"));
                    }
                } else {
                    if file as i64 <= 123
                        || index >= 8
                        || data.len() != 128 << 10
                        || Sha256::digest(data).as_slice() != self.fixture.file[index]
                    {
                        return Err(invalid("incorrect multipart upload fixture payload"));
                    }
                    let mut files = self.files.lock().unwrap();
                    let seen = files.entry(file).or_insert(0);
                    if (*seen & (1 << index)) != 0 {
                        return Err(invalid("duplicate part in multipart upload"));
                    }
                    *seen |= 1 << index;
                }
                u32s(&mut reply, &[0x997275b5]);
            }
            0xbe5335be if self.fixture.download.is_some() => {
                let flags = c.u32()?;
                if flags & !1 != 0
                    || c.u32()? != 0xbad07584
                    || c.u64()? != 12345
                    || c.u64()? != 789
                    || c.bytes()? != b"loopback"
                    || !c.bytes()?.is_empty()
                {
                    return Err(invalid("unexpected loopback file location"));
                }
                let offset =
                    usize::try_from(c.u64()?).map_err(|_| invalid("invalid download offset"))?;
                let limit = c.u32()? as usize;
                let file = self.fixture.download.as_ref().unwrap();
                if limit != 128 << 10 || offset > file.len() || offset % limit != 0 {
                    return Err(invalid("unexpected loopback file range"));
                }
                let data = &file[offset..(offset + limit).min(file.len())];
                u32s(&mut reply, &[0x096a18d5, 0xaa963b05, 0]);
                wire::put_bytes(&mut reply, data);
            }
            _ => {
                eprintln!("unsupported fixture RPC constructor {ctor:08x}");
                return Err(invalid("unsupported fixture RPC"));
            }
        }
        if !c.rest.is_empty() {
            return Err(invalid("extra data in fixture RPC"));
        }
        self.fixture.count.fetch_add(1, Ordering::Relaxed);
        self.send(session, &reply)
    }

    fn queue(self: &Arc<Self>, session: [u8; 8], message: u64, body: Vec<u8>, depth: usize) {
        let client = self.clone();
        thread::spawn(move || {
            if let Err(e) = client.item(session, message, &body, depth) {
                eprintln!("fixture RPC: {e}");
                let _ = client.io.lock().unwrap().stream.shutdown(Shutdown::Both);
            }
        });
    }
}

fn handle(
    mut stream: TcpStream,
    identity: &handshake::Identity,
    fixture: Arc<Fixture>,
) -> io::Result<()> {
    if !stream.peer_addr()?.ip().is_loopback() {
        return Err(invalid("fixture must use loopback"));
    }
    stream.set_nodelay(true)?;
    stream.set_read_timeout(Some(Duration::from_secs(30)))?;
    stream.set_write_timeout(Some(Duration::from_secs(10)))?;
    let mut marker = [0; 4];
    stream.read_exact(&mut marker)?;
    if marker != [0xee; 4] {
        return Err(invalid("fixture requires TCP Intermediate"));
    }
    let first = read_frame(&mut stream)?;
    let first_id: [u8; 8] = first
        .get(..8)
        .ok_or_else(|| invalid("missing auth selector"))?
        .try_into()
        .unwrap();
    let (key, salt, first) = if first_id == [0; 8] {
        let (raw, salt) = handshake::negotiate(
            &mut stream,
            identity,
            fixture.delay,
            fixture.prepared.as_ref(),
            first,
            |raw, salt| {
                let mut guard = fixture.keys.lock().unwrap();
                guard.retain(|_, (_, _, timestamp)| timestamp.elapsed() < Duration::from_secs(30));
                if guard.len() < 512 {
                    let id = grammers_crypto::AuthKey::from_bytes(raw).key_id();
                    guard.insert(id, (raw, salt, std::time::Instant::now()));
                }
            },
        )?;
        (raw, salt, None)
    } else {
        let mut keys = fixture.keys.lock().unwrap();
        let reused = if fixture.download.is_some() {
            keys.get(&first_id).copied()
        } else {
            keys.remove(&first_id)
        };
        drop(keys);
        let (raw, salt, timestamp) =
            reused.ok_or_else(|| invalid("fixture does not recognize authorization key"))?;
        if timestamp.elapsed() >= Duration::from_secs(30) {
            return Err(invalid("fixture authorization key expired"));
        }
        (raw, salt, Some(first))
    };
    let reply = stream.try_clone()?;
    let client = Arc::new(Client {
        key: PacketKey::new(key, salt),
        io: Mutex::new(ReplyWire {
            stream: reply,
            last: 0,
            seq: 1,
        }),
        fixture,
        files: Mutex::new(HashMap::new()),
    });
    let mut active_session = None;
    let mut first = first;
    loop {
        let p = match first.take().map_or_else(|| read_frame(&mut stream), Ok) {
            Ok(p) => p,
            Err(e)
                if matches!(
                    e.kind(),
                    io::ErrorKind::UnexpectedEof
                        | io::ErrorKind::ConnectionReset
                        | io::ErrorKind::BrokenPipe
                ) =>
            {
                return Ok(());
            }
            Err(e) => return Err(e),
        };
        let message = client.key.open(p)?;
        if active_session.is_some_and(|v| v != message.session) {
            return Err(invalid("fixture session changed on one connection"));
        }
        if active_session.is_none() && client.fixture.download.is_none() {
            let id = grammers_crypto::AuthKey::from_bytes(key).key_id();
            client.fixture.keys.lock().unwrap().remove(&id);
        }
        active_session = Some(message.session);
        client.queue(message.session, message.message, message.body, 0);
    }
}

fn serve(delay: Duration, prepare: Option<usize>, file_mode: bool) -> io::Result<()> {
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0))?;
    let identity = Arc::new(handshake::identity()?);
    let fixture = Arc::new(Fixture::new(delay, prepare, file_mode));
    let addr = listener.local_addr()?;
    let result = json!({
        "address": addr.to_string(),
        "fingerprint": identity.fingerprint,
        "modulus": identity.modulus,
        "fixture_dh": if prepare.is_some() { "one_time_server_public_precomputed" } else { "live" },
        "exponent": identity.exponent,
    });
    println!("{result}");
    io::stdout().flush()?;
    let service = fixture.clone();
    thread::spawn(move || {
        for conn in listener.incoming() {
            let Ok(stream) = conn else { break };
            let fixture = service.clone();
            let identity = identity.clone();
            thread::spawn(move || {
                if let Err(e) = handle(stream, &identity, fixture) {
                    eprintln!("fixture connection: {e}");
                }
            });
        }
    });
    for command in io::stdin().lock().lines() {
        match command?.as_str() {
            "stop" => break,
            "stats" => {
                println!("{}", fixture.count.load(Ordering::Relaxed));
                io::stdout().flush()?;
            }
            _ => return Err(invalid("expected stats or stop command")),
        }
    }
    Ok(())
}

fn main() -> io::Result<()> {
    let args: Vec<_> = env::args().skip(1).collect();
    if let [mode, value, rest @ ..] = &args[..] {
        let file_mode = mode == "file-server" && rest.is_empty();
        if (mode == "server" && rest.len() <= 1) || file_mode {
            let delay = value
                .parse::<u64>()
                .ok()
                .filter(|&n| n <= 10_000)
                .ok_or_else(|| invalid("fixture delay must be 0..=10000 ms"))?;
            let prepared = rest
                .first()
                .map(|s| {
                    s.parse::<usize>()
                        .ok()
                        .filter(|n| (1..=10_000).contains(n))
                        .ok_or_else(|| {
                            invalid("fixture DH pool must contain 1..=10000 one-time pairs")
                        })
                })
                .transpose()?;
            return serve(Duration::from_millis(delay), prepared, file_mode);
        }
    }
    Err(invalid(
        "usage: goygram-bench-dc server DELAY_MS [SERVER_DH_POOL_SIZE] or file-server DELAY_MS",
    ))
}
