use crate::web::{self, Socket};
use base64::{engine::general_purpose::STANDARD, Engine};
use std::{
    io,
    net::IpAddr,
    sync::Arc,
    time::{Duration, Instant},
};
use tokio::{
    io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt},
    net::TcpStream,
    task::JoinSet,
    time::timeout,
};

pub type Transform = Box<dyn FnMut(&mut [u8]) + Send>;
pub struct Wire {
    pub header: Vec<u8>,
    pub encrypt: Option<Transform>,
    pub decrypt: Option<Transform>,
    pub padding: Option<fn() -> io::Result<Vec<u8>>>,
}

impl Default for Wire {
    fn default() -> Self {
        Self {
            header: vec![0xee; 4],
            encrypt: None,
            decrypt: None,
            padding: None,
        }
    }
}

pub type WireFactory = Arc<dyn Fn() -> io::Result<Wire> + Send + Sync>;

#[derive(Clone)]
pub enum Proxy {
    Http(String, u16, Option<(String, String)>),
    Socks(String, u16, Option<(String, String)>),
    Telegram(String, u16, WireFactory),
    Web(String, u16, String),
}

#[derive(Clone)]
pub struct Route {
    pub host: String,
    pub port: u16,
    pub proxy: Option<Proxy>,
}

fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message)
}

async fn connect_http<S: AsyncRead + AsyncWrite + Unpin>(
    socket: &mut S,
    host: &str,
    port: u16,
    credentials: &Option<(String, String)>,
) -> io::Result<()> {
    let authority = match host.parse::<IpAddr>() {
        Ok(IpAddr::V6(ip)) => format!("[{ip}]:{port}"),
        _ if !host.is_empty()
            && host
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b".-".contains(&b)) =>
        {
            format!("{host}:{port}")
        }
        _ => return Err(invalid("invalid proxy destination")),
    };
    let auth = credentials
        .as_ref()
        .map(|(user, password)| {
            format!(
                "Proxy-Authorization: Basic {}\r\n",
                STANDARD.encode(format!("{user}:{password}"))
            )
        })
        .unwrap_or_default();
    socket
        .write_all(
            format!("CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n{auth}\r\n").as_bytes(),
        )
        .await?;
    let mut headers = Vec::with_capacity(256);
    while !headers.ends_with(b"\r\n\r\n") {
        if headers.len() >= 65536 {
            return Err(invalid("proxy response too large"));
        }
        headers.push(socket.read_u8().await?);
    }
    if !matches!(
        &headers[..],
        [
            b'H',
            b'T',
            b'T',
            b'P',
            b'/',
            b'1',
            b'.',
            b'0' | b'1',
            b' ',
            b'2',
            b'0'..=b'9',
            b'0'..=b'9',
            b' ' | b'\r',
            ..
        ]
    ) {
        return Err(invalid("HTTP CONNECT rejected"));
    }
    Ok(())
}

fn push_field(data: &mut Vec<u8>, value: &str) -> io::Result<()> {
    if value.is_empty() || value.len() > 255 {
        return Err(invalid("invalid SOCKS field length"));
    }
    data.push(value.len() as u8);
    data.extend_from_slice(value.as_bytes());
    Ok(())
}

async fn connect_socks<S: AsyncRead + AsyncWrite + Unpin>(
    socket: &mut S,
    host: &str,
    port: u16,
    credentials: &Option<(String, String)>,
) -> io::Result<()> {
    socket
        .write_all(if credentials.is_some() {
            &[5, 2, 0, 2]
        } else {
            &[5, 1, 0]
        })
        .await?;
    match (socket.read_u16().await?, credentials) {
        (0x0500, _) => {}
        (0x0502, Some((user, password))) => {
            let mut data = vec![1];
            push_field(&mut data, user)?;
            push_field(&mut data, password)?;
            socket.write_all(&data).await?;
            if socket.read_u16().await? != 0x0100 {
                return Err(invalid("SOCKS authentication failed"));
            }
        }
        _ => return Err(invalid("SOCKS method rejected")),
    }
    let mut data = vec![5, 1, 0];
    match host.parse::<IpAddr>() {
        Ok(IpAddr::V4(ip)) => {
            data.push(1);
            data.extend(ip.octets());
        }
        Ok(IpAddr::V6(ip)) => {
            data.push(4);
            data.extend(ip.octets());
        }
        Err(_) => {
            data.push(3);
            push_field(&mut data, host)?;
        }
    }
    data.extend(port.to_be_bytes());
    socket.write_all(&data).await?;
    let mut reply = [0; 4];
    socket.read_exact(&mut reply).await?;
    if reply[..3] != [5, 0, 0] {
        return Err(invalid("SOCKS connection rejected"));
    }
    let length = match reply[3] {
        1 => 4,
        4 => 16,
        3 => socket.read_u8().await? as usize,
        _ => return Err(invalid("invalid SOCKS address")),
    };
    if length == 0 {
        return Err(invalid("empty SOCKS address"));
    }
    socket.read_exact(&mut [0; 257][..length + 2]).await?;
    Ok(())
}

impl Route {
    async fn open(&self) -> io::Result<(Socket, Wire)> {
        let (host, port) = match &self.proxy {
            Some(
                Proxy::Http(host, port, _)
                | Proxy::Socks(host, port, _)
                | Proxy::Telegram(host, port, _)
                | Proxy::Web(host, port, _),
            ) => (host, *port),
            None => (&self.host, self.port),
        };
        let mut stream = TcpStream::connect((host.as_str(), port)).await?;
        stream.set_nodelay(true)?;
        let mut wire = Wire::default();
        match &self.proxy {
            Some(Proxy::Http(_, _, auth)) => {
                connect_http(&mut stream, &self.host, self.port, auth).await?
            }
            Some(Proxy::Socks(_, _, auth)) => {
                connect_socks(&mut stream, &self.host, self.port, auth).await?
            }
            Some(Proxy::Web(_, _, url)) => {
                return Ok((web::open(stream, url, &wire.header).await?, wire));
            }
            Some(Proxy::Telegram(_, _, factory)) => wire = factory()?,
            None => {}
        }
        stream.write_all(&wire.header).await?;
        Ok((Socket::Tcp(stream), wire))
    }
}

async fn first_success<T: Send + 'static>(mut attempts: JoinSet<io::Result<T>>) -> io::Result<T> {
    let mut error = invalid("no available MTProto route");
    while let Some(result) = attempts.join_next().await {
        match result {
            Ok(Ok(value)) => return Ok(value),
            Ok(Err(e)) => error = e,
            Err(e) => error = io::Error::other(e),
        }
    }
    Err(error)
}

#[derive(Clone)]
struct Timing {
    host: String,
    port: u16,
    rtt: Duration,
    updated: Instant,
}
static TIMINGS: std::sync::Mutex<Vec<Timing>> = std::sync::Mutex::new(Vec::new());

pub fn observe(host: &str, port: u16, rtt: Duration) {
    if host.len() > 253 || rtt.is_zero() || rtt > Duration::from_secs(30) {
        return;
    }
    let mut entries = TIMINGS.lock().unwrap();
    let mut value = rtt;
    if let Some(i) = entries
        .iter()
        .position(|v| v.port == port && v.host == host)
    {
        let old = entries.remove(i);
        if old.updated.elapsed() < Duration::from_secs(120) {
            value = (old.rtt * 3 + rtt) / 4;
        }
    }
    if entries.len() >= 64 {
        entries.remove(0);
    }
    entries.push(Timing {
        host: host.to_owned(),
        port,
        rtt: value,
        updated: Instant::now(),
    });
}

fn launch_delays(routes: &[Route], previous: Option<usize>, entries: &[Timing]) -> Vec<u64> {
    let measured: Vec<_> = routes
        .iter()
        .map(|route| {
            if route.proxy.is_some() {
                return None;
            }
            entries
                .iter()
                .find(|t| {
                    t.host == route.host
                        && t.port == route.port
                        && t.updated.elapsed() < Duration::from_secs(120)
                })
                .map(|t| t.rtt)
        })
        .collect();
    let fastest = measured.iter().flatten().min().copied();
    routes
        .iter()
        .enumerate()
        .map(|(i, route)| {
            if routes.len() == 1 {
                return 0;
            }
            if previous == Some(i) {
                return 100;
            }
            if previous.is_some() {
                return 0;
            }
            match (fastest, measured[i]) {
                (Some(best), Some(rtt)) => rtt.saturating_sub(best).as_millis().min(60) as u64,
                (Some(best), None) => (best.as_millis() / 2).clamp(5, 35) as u64,
                _ if route.port == routes[0].port => 0,
                _ => 150,
            }
        })
        .collect()
}

pub(crate) async fn race(
    routes: &[Route],
    previous: Option<usize>,
) -> io::Result<(Socket, Wire, usize, Duration)> {
    let mut attempts = JoinSet::new();
    let delays = launch_delays(routes, previous, &TIMINGS.lock().unwrap());
    for (index, route) in routes.iter().cloned().enumerate() {
        let delay = delays[index];
        attempts.spawn(async move {
            if delay != 0 {
                tokio::time::sleep(Duration::from_millis(delay)).await;
            }
            let start = Instant::now();
            let (stream, wire) = timeout(Duration::from_secs(10), route.open()).await??;
            Ok((stream, wire, index, start.elapsed()))
        });
    }
    first_success(attempts).await
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::duplex;
    #[test]
    fn prefer_verified_fast_path_and_demote_failed_endpoint() {
        let routes = [443, 80, 5222].map(|port| Route {
            host: "dc".into(),
            port,
            proxy: None,
        });
        let samples = [(443, 90), (5222, 30)].map(|(port, ms)| Timing {
            host: "dc".into(),
            port,
            rtt: Duration::from_millis(ms),
            updated: Instant::now(),
        });
        assert_eq!(launch_delays(&routes, None, &samples), [60, 15, 0]);
        assert_eq!(launch_delays(&routes, Some(2), &samples), [0, 0, 100]);
    }
    #[tokio::test]
    async fn reject_failure_and_cancel_slow_route() {
        let mut jobs = JoinSet::new();
        jobs.spawn(async { Err(invalid("refused")) });
        jobs.spawn(async { std::future::pending::<io::Result<i32>>().await });
        jobs.spawn(async { Ok(7) });
        assert_eq!(first_success(jobs).await.unwrap(), 7);
    }
    #[tokio::test]
    async fn http_ipv6_and_buffered_payload() {
        let (mut client, mut server) = duplex(512);
        server
            .write_all(b"HTTP/1.1 200 OK\r\n\r\nabc")
            .await
            .unwrap();
        connect_http(&mut client, "::1", 443, &Some(("a".into(), "b".into())))
            .await
            .unwrap();
        let mut data = [0; 256];
        let n = server.read(&mut data).await.unwrap();
        let sent = std::str::from_utf8(&data[..n]).unwrap();
        assert!(sent.starts_with("CONNECT [::1]:443 HTTP/1.1"));
        assert!(sent.contains("Basic YTpi"));
        assert_eq!(client.read_u8().await.unwrap(), b'a');
        assert!(connect_http(&mut client, "bad\r\nhost", 443, &None)
            .await
            .is_err());
    }
    #[tokio::test]
    async fn socks_auth_and_remote_dns() {
        let (mut client, mut server) = duplex(512);
        server
            .write_all(&[5, 2, 1, 0, 5, 0, 0, 3, 1, b'a', 0, 1, 99])
            .await
            .unwrap();
        connect_socks(&mut client, "abc", 443, &Some(("a".into(), "b".into())))
            .await
            .unwrap();
        let mut data = [0; 32];
        let n = server.read(&mut data).await.unwrap();
        assert_eq!(
            &data[..n],
            &[5, 2, 0, 2, 1, 1, b'a', 1, b'b', 5, 1, 0, 3, 3, b'a', b'b', b'c', 1, 187]
        );
        assert_eq!(client.read_u8().await.unwrap(), 99);
    }
}
