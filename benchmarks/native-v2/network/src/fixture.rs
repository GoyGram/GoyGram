use goygram_net::{Proxy, Route};
use std::{
    io,
    net::{Ipv4Addr, SocketAddr},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    time::Duration,
};
use tokio::{
    io::{AsyncRead, AsyncReadExt, AsyncWriteExt, BufReader},
    net::{TcpListener, TcpStream},
    runtime::{Builder, Runtime},
    sync::{mpsc, Notify},
    time::{sleep_until, Instant},
};

pub const DROP: u64 = u64::MAX;
pub const REPLY_XOR: u64 = 0xa58e_d7bd_0bac_4e51;
const LIMIT: usize = 1 << 20;

pub fn invalid(s: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, s)
}

pub fn pattern(size: usize, salt: u8) -> Vec<u8> {
    (8..size)
        .map(|offset| ((offset * 23) ^ (offset >> 5)) as u8 ^ salt)
        .collect()
}

pub fn frame(id: u64, body: &[u8]) -> Vec<u8> {
    let mut bytes = Vec::with_capacity(12 + body.len());
    bytes.extend_from_slice(&((8 + body.len()) as u32).to_le_bytes());
    bytes.extend_from_slice(&id.to_le_bytes());
    bytes.extend_from_slice(body);
    bytes
}

pub fn verify(bytes: &[u8], body: &[u8]) -> io::Result<u64> {
    let id = bytes.get(..8).ok_or_else(|| invalid("missing serial"))?;
    if bytes[8..] != *body {
        return Err(invalid("fixture payload differs"));
    }
    Ok(u64::from_le_bytes(id.try_into().unwrap()))
}

#[derive(Default)]
pub struct Gate {
    open: AtomicBool,
    notify: Notify,
}

impl Gate {
    pub fn open(&self) {
        self.open.store(true, Ordering::Release);
        self.notify.notify_waiters();
    }

    async fn wait(&self) {
        loop {
            let wake = self.notify.notified();
            tokio::pin!(wake);
            wake.as_mut().enable();
            if self.open.load(Ordering::Acquire) {
                return;
            }
            wake.await;
        }
    }
}

struct Peer {
    request: Vec<u8>,
    response: Vec<u8>,
    delay: Duration,
    gate: Option<Arc<Gate>>,
}

async fn read_request(reader: &mut (impl AsyncRead + Unpin), p: &Peer) -> io::Result<Option<u64>> {
    let mut header = [0; 4];
    if reader.read(&mut header[..1]).await? == 0 {
        return Ok(None);
    }
    reader.read_exact(&mut header[1..]).await?;
    let length = u32::from_le_bytes(header) as usize;
    if length != p.request.len() + 8 || length > LIMIT {
        return Err(invalid("unexpected fixture frame length"));
    }
    let mut data = vec![0; length];
    reader.read_exact(&mut data).await?;
    verify(&data, &p.request).map(Some)
}

async fn serve(mut socket: TcpStream, p: &Peer) -> io::Result<()> {
    socket.set_nodelay(true)?;
    let mut reader = BufReader::with_capacity(65536, &mut socket);
    if let Some(gate) = &p.gate {
        let mut header = Vec::new();
        while !header.ends_with(b"\r\n\r\n") && header.len() < 1024 {
            header.push(reader.read_u8().await?);
        }
        if !header.starts_with(b"CONNECT 127.0.0.1:")
            || !header.ends_with(b"\r\n\r\n")
            || !reader.buffer().is_empty()
        {
            return Err(invalid("unexpected loopback proxy handshake"));
        }
        gate.wait().await;
        socket.write_all(b"HTTP/1.1 200 OK\r\n\r\n").await?;
    }
    let mut marker = [0; 4];
    socket.read_exact(&mut marker).await?;
    if marker != [0xee; 4] {
        return Err(invalid("expected TCP Intermediate preamble"));
    }
    let (read, mut write) = socket.into_split();
    let mut read = BufReader::with_capacity(65536, read);
    if p.delay.is_zero() {
        while let Some(id) = read_request(&mut read, p).await? {
            if id == DROP {
                return Ok(());
            }
            write.write_all(&frame(id ^ REPLY_XOR, &p.response)).await?;
        }
        return Ok(());
    }
    let (sender, mut receiver) = mpsc::channel::<(u64, Instant)>(256);
    let input = async {
        while let Some(id) = read_request(&mut read, p).await? {
            if id == DROP {
                break;
            }
            sender
                .send((id, Instant::now() + p.delay))
                .await
                .map_err(|_| invalid("response writer closed"))?;
        }
        drop(sender);
        Ok::<(), io::Error>(())
    };
    let output = async {
        while let Some((id, due)) = receiver.recv().await {
            sleep_until(due).await;
            write.write_all(&frame(id ^ REPLY_XOR, &p.response)).await?;
        }
        Ok::<(), io::Error>(())
    };
    tokio::try_join!(input, output)?;
    Ok(())
}

pub struct Fixture {
    runtime: Runtime,
}

impl Fixture {
    pub fn new() -> io::Result<Self> {
        Ok(Self {
            runtime: Builder::new_multi_thread()
                .worker_threads(2)
                .thread_name("loopback-fixture")
                .enable_all()
                .build()?,
        })
    }

    pub fn listen(
        &self,
        request_bytes: usize,
        response_bytes: usize,
        delay: Duration,
        gate: Option<Arc<Gate>>,
    ) -> io::Result<Route> {
        let peer = Arc::new(Peer {
            request: pattern(request_bytes, 37),
            response: pattern(response_bytes, 193),
            delay,
            gate,
        });
        let listener = self
            .runtime
            .block_on(TcpListener::bind((Ipv4Addr::LOCALHOST, 0)))?;
        let SocketAddr::V4(bound) = listener.local_addr()? else {
            return Err(invalid("expected IPv4 loopback"));
        };
        let proxy = peer
            .gate
            .as_ref()
            .map(|_| Proxy::Http(bound.ip().to_string(), bound.port(), None));
        self.runtime.spawn(async move {
            while let Ok((socket, address)) = listener.accept().await {
                if !address.ip().is_loopback() {
                    continue;
                }
                let peer = peer.clone();
                tokio::spawn(async move {
                    if let Err(e) = serve(socket, &peer).await {
                        if !matches!(
                            e.kind(),
                            io::ErrorKind::UnexpectedEof
                                | io::ErrorKind::ConnectionReset
                                | io::ErrorKind::BrokenPipe
                        ) {
                            eprintln!("loopback fixture: {e}");
                        }
                    }
                });
            }
        });
        Ok(Route {
            host: bound.ip().to_string(),
            port: bound.port(),
            proxy,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn framing_checks_both_serial_and_all_payload_bytes() {
        let data = pattern(4096, 37);
        let mut bytes = frame(11, &data);
        assert_eq!(&bytes[..4], &4096u32.to_le_bytes());
        assert_eq!(verify(&bytes[4..], &data).unwrap(), 11);
        bytes[100] ^= 1;
        assert!(verify(&bytes[4..], &data).is_err());
    }
}
