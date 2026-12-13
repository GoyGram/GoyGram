pub mod envelope;
mod route;
pub mod rtmp;
mod web;
pub use route::{observe, Proxy, Route, Transform, Wire};
use std::{
    collections::VecDeque,
    io,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex, OnceLock,
    },
    time::{Duration, Instant},
};
use tokio::{
    io::{AsyncBufReadExt, AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt},
    runtime::{Builder, Runtime},
    sync::Notify,
    task::JoinHandle,
    time::{sleep, timeout},
};

const MAX_FRAME: usize = 1 << 24;
const MAX_QUEUED: usize = 256;
const QUEUE_BUDGET: usize = 2 << 20;
const MAX_BATCH: usize = 64 * 1024;
type Wake = Box<dyn FnOnce() + Send>;

struct State<T> {
    queue: VecDeque<(T, usize)>,
    bytes: usize,
    wake: Option<Wake>,
    closed: bool,
}
impl<T> State<T> {
    fn fits(&self, bytes: usize) -> bool {
        bytes <= MAX_FRAME
            && self.queue.len() < MAX_QUEUED
            && (self.queue.is_empty() || self.bytes + bytes <= QUEUE_BUDGET)
    }
}
struct Queue<T> {
    state: Mutex<State<T>>,
    not_empty: Notify,
    not_full: Notify,
}

impl<T> Queue<T> {
    fn new() -> Self {
        Self {
            state: Mutex::new(State {
                queue: VecDeque::new(),
                bytes: 0,
                wake: None,
                closed: false,
            }),
            not_empty: Notify::new(),
            not_full: Notify::new(),
        }
    }
    fn push(&self, item: T, bytes: usize) -> Result<(), T> {
        let mut state = self.state.lock().unwrap();
        if state.closed || !state.fits(bytes) {
            return Err(item);
        }
        state.bytes += bytes;
        state.queue.push_back((item, bytes));
        let wake = state.wake.take();
        drop(state);
        self.not_empty.notify_one();
        if let Some(wake) = wake {
            wake();
        }
        Ok(())
    }
    fn push_batch(&self, items: &mut VecDeque<(T, usize)>) -> bool {
        let mut state = self.state.lock().unwrap();
        if state.closed {
            return false;
        }
        let mut pushed = false;
        while let Some(&(_, bytes)) = items.front() {
            if !state.fits(bytes) {
                break;
            }
            let (item, bytes) = items.pop_front().unwrap();
            state.bytes += bytes;
            state.queue.push_back((item, bytes));
            pushed = true;
        }
        if !pushed {
            return false;
        }
        let wake = state.wake.take();
        drop(state);
        self.not_empty.notify_one();
        if let Some(wake) = wake {
            wake();
        }
        true
    }
    fn pop(&self) -> Option<T> {
        self.pop_fitting(usize::MAX)
    }
    fn pop_fitting(&self, limit: usize) -> Option<T> {
        let mut state = self.state.lock().unwrap();
        if state.queue.front()?.1 > limit {
            return None;
        }
        let (item, bytes) = state.queue.pop_front()?;
        state.bytes -= bytes;
        let wake = state.wake.take();
        drop(state);
        self.not_full.notify_one();
        if let Some(wake) = wake {
            wake();
        }
        Some(item)
    }
    fn clear(&self) {
        let mut state = self.state.lock().unwrap();
        if state.queue.is_empty() {
            return;
        }
        state.queue.clear();
        state.bytes = 0;
        let wake = state.wake.take();
        drop(state);
        self.not_full.notify_one();
        if let Some(wake) = wake {
            wake();
        }
    }
    fn close(&self) {
        let mut state = self.state.lock().unwrap();
        state.closed = true;
        let wake = state.wake.take();
        drop(state);
        self.not_empty.notify_waiters();
        self.not_full.notify_waiters();
        if let Some(wake) = wake {
            wake();
        }
    }
}

pub enum Event {
    Ready(usize, Duration),
    Packet(Vec<u8>),
    Lost(u64),
    Failed(io::Error),
}
pub struct Packet {
    pub data: Vec<u8>,
    pub serial: u64,
    pub deadline: Instant,
}
struct Pipes {
    lane: Mutex<FastLane>,
    tx: Queue<Packet>,
    rx: Queue<Event>,
    reconnect: Notify,
    route: Mutex<Option<(usize, Duration)>>,
    #[cfg(target_os = "linux")]
    direct_rx_enabled: AtomicBool,
    #[cfg(target_os = "linux")]
    handoff: Notify,
    #[cfg(target_os = "linux")]
    direct_rx: Mutex<Option<DirectRx>>,
}
impl Pipes {
    fn new() -> Self {
        Self {
            lane: Mutex::default(),
            tx: Queue::new(),
            rx: Queue::new(),
            reconnect: Notify::new(),
            route: Mutex::new(None),
            #[cfg(target_os = "linux")]
            direct_rx_enabled: AtomicBool::new(false),
            #[cfg(target_os = "linux")]
            handoff: Notify::new(),
            #[cfg(target_os = "linux")]
            direct_rx: Mutex::new(None),
        }
    }
    #[cfg(target_os = "linux")]
    fn wake_rx(&self) {
        let wake = self.rx.state.lock().unwrap().wake.take();
        if let Some(wake) = wake {
            wake();
        }
    }
    fn submit(&self, packet: Packet) -> Result<(), Packet> {
        let size = packet.data.len();
        let mut lane = self.lane.lock().unwrap();
        if let Some(socket) = lane.idle.take() {
            if size <= 4096 && packet.deadline > Instant::now() {
                if let Ok(n) = socket.try_write(&packet.data) {
                    if n > 0 {
                        lane.serial = packet.serial;
                        if n == size {
                            lane.idle = Some(socket);
                        } else {
                            lane.remainder = Some(packet.data[n..].to_vec());
                            self.tx.not_empty.notify_one();
                        }
                        return Ok(());
                    }
                }
            }
        }
        self.tx.push(packet, size)
    }
    async fn deliver(&self, mut event: Event) {
        let size = if let Event::Packet(data) = &event {
            data.len()
        } else {
            0
        };
        while let Err(returned) = self.rx.push(event, size) {
            if self.rx.state.lock().unwrap().closed {
                return;
            }
            event = returned;
            self.rx.not_full.notified().await;
        }
    }
    async fn deliver_batch(&self, items: &mut VecDeque<(Event, usize)>) {
        while !items.is_empty() {
            if self.rx.push_batch(items) {
                continue;
            }
            if self.rx.state.lock().unwrap().closed {
                items.clear();
                return;
            }
            self.rx.not_full.notified().await;
        }
    }
}
pub struct Link {
    pipes: Arc<Pipes>,
    worker: JoinHandle<()>,
}
static RUNTIME: OnceLock<Runtime> = OnceLock::new();

pub(crate) fn shared_runtime() -> io::Result<&'static Runtime> {
    if let Some(rt) = RUNTIME.get() {
        return Ok(rt);
    }
    let runtime = Builder::new_multi_thread()
        .worker_threads(
            std::thread::available_parallelism()
                .map_or(2, usize::from)
                .min(4),
        )
        .thread_name("goygram-net")
        .enable_all()
        .build()?;
    let _ = RUNTIME.set(runtime);
    Ok(RUNTIME.get().unwrap())
}

impl Link {
    pub fn start(routes: Vec<Route>) -> io::Result<Self> {
        if routes.is_empty() || routes.len() > 16 {
            return Err(io::Error::other("invalid MTProto route count"));
        }
        let runtime = shared_runtime()?;
        let pipes = Arc::new(Pipes::new());
        let worker = runtime.spawn(supervise(routes, pipes.clone()));
        Ok(Self { pipes, worker })
    }
    pub fn submit(&self, packet: Packet) -> Result<(), Packet> {
        self.pipes.submit(packet)
    }
    pub fn receive(&self) -> Option<Event> {
        self.pipes.rx.pop()
    }
    pub fn receive_batch(&self, max: usize, out: &mut Vec<Event>) {
        if max == 0 {
            return;
        }
        let mut state = self.pipes.rx.state.lock().unwrap();
        let Some((first, bytes)) = state.queue.pop_front() else {
            return;
        };
        state.bytes -= bytes;
        let batchable = matches!(&first, Event::Packet(data) if data.len() != 4);
        out.push(first);
        if batchable {
            while out.len() < max {
                let Some((Event::Packet(data), _)) = state.queue.front() else {
                    break;
                };
                if data.len() == 4 {
                    break;
                }
                let (item, size) = state.queue.pop_front().unwrap();
                state.bytes -= size;
                out.push(item);
            }
        }
        let wake = state.wake.take();
        drop(state);
        self.pipes.rx.not_full.notify_one();
        if let Some(wake) = wake {
            wake();
        }
    }
    pub fn route(&self) -> Option<(usize, Duration)> {
        *self.pipes.route.lock().unwrap()
    }
    #[cfg(target_os = "linux")]
    pub fn enable_direct_rx(&self) {
        if !self.pipes.direct_rx_enabled.swap(true, Ordering::AcqRel) {
            self.pipes.handoff.notify_waiters();
        }
    }
    #[cfg(target_os = "linux")]
    pub fn take_direct_rx(&self) -> Option<DirectRx> {
        self.pipes.direct_rx.lock().unwrap().take()
    }
    pub fn wait(&self, bytes: usize, wake: Wake) -> io::Result<bool> {
        if bytes > MAX_FRAME {
            return Err(io::Error::other("MTProto packet too large"));
        }
        if bytes == 0 {
            let mut state = self.pipes.rx.state.lock().unwrap();
            if !state.queue.is_empty() {
                return Ok(false);
            }
            #[cfg(target_os = "linux")]
            if self.pipes.direct_rx.lock().unwrap().is_some() {
                return Ok(false);
            }
            if state.closed {
                return Err(io::Error::other("MTProto connection closed"));
            }
            state.wake = Some(wake);
        } else {
            let mut state = self.pipes.tx.state.lock().unwrap();
            if state.closed {
                return Err(io::Error::other("MTProto connection closed"));
            }
            if state.fits(bytes) {
                return Ok(false);
            }
            state.wake = Some(wake);
        }
        Ok(true)
    }
    pub fn reconnect(&self) {
        self.pipes.reconnect.notify_waiters();
    }
    pub fn close(&self) {
        self.worker.abort();
        self.pipes.lane.lock().unwrap().idle = None;
        #[cfg(target_os = "linux")]
        {
            *self.pipes.direct_rx.lock().unwrap() = None;
        }
        self.pipes.rx.close();
        self.pipes.tx.close();
    }
}
pub struct Negotiation {
    worker: JoinHandle<()>,
}
impl Drop for Negotiation {
    fn drop(&mut self) {
        self.worker.abort();
    }
}

impl Link {
    pub fn negotiate<S, T>(
        &self,
        make: impl Fn() -> io::Result<(S, Vec<u8>)> + Send + 'static,
        advance: fn(&mut S, Vec<u8>) -> io::Result<std::ops::ControlFlow<T, Vec<u8>>>,
        complete: impl FnOnce(io::Result<T>) + Send + 'static,
    ) -> Negotiation
    where
        S: Send + 'static,
        T: Send + 'static,
    {
        let pipes = self.pipes.clone();
        let worker = RUNTIME.get().unwrap().spawn(async move {
            enum Interrupt {
                Lost,
                Ready,
                Stalled,
            }
            let exchange = async move {
                let mut last = 0u64;
                for attempt in 0..3 {
                    let (mut state, mut body) = make()?;
                    let kind = loop {
                        let elapsed = std::time::SystemTime::now()
                            .duration_since(std::time::UNIX_EPOCH)
                            .map_err(io::Error::other)?;
                        let ticks = ((elapsed.as_nanos() << 32) / 1_000_000_000) as u64;
                        last = (ticks & !3).max(last + 4);
                        if last as u32 == 0 {
                            last += 4;
                        }
                        let mut data = Vec::with_capacity(24 + body.len());
                        data.extend(((20 + body.len()) as u32).to_le_bytes());
                        data.extend([0; 8]);
                        data.extend(last.to_le_bytes());
                        data.extend((body.len() as u32).to_le_bytes());
                        data.extend(body);
                        pipes
                            .submit(Packet {
                                data,
                                serial: 0,
                                deadline: Instant::now() + Duration::from_secs(29),
                            })
                            .map_err(|_| io::Error::other("authorization queue unavailable"))?;
                        let receive = async {
                            loop {
                                match pipes.rx.pop() {
                                    Some(Event::Packet(packet)) => return Ok(Ok(packet)),
                                    Some(Event::Lost(_)) => return Ok(Err(Interrupt::Lost)),
                                    Some(Event::Ready(_, _)) => return Ok(Err(Interrupt::Ready)),
                                    Some(Event::Failed(err)) => return Err(err),
                                    None if pipes.rx.state.lock().unwrap().closed => {
                                        return Err(io::ErrorKind::BrokenPipe.into())
                                    }
                                    None => pipes.rx.not_empty.notified().await,
                                }
                            }
                        };
                        let packet = match timeout(Duration::from_secs(8), receive).await {
                            Ok(Ok(Ok(packet))) => packet,
                            Ok(Ok(Err(kind))) => break kind,
                            Ok(Err(err)) => return Err(err),
                            Err(_) => break Interrupt::Stalled,
                        };
                        let (next, step) = tokio::task::spawn_blocking(move || {
                            let outcome = advance(&mut state, packet);
                            (state, outcome)
                        })
                        .await
                        .map_err(io::Error::other)?;
                        state = next;
                        match step? {
                            std::ops::ControlFlow::Continue(request) => body = request,
                            std::ops::ControlFlow::Break(value) => return Ok(value),
                        }
                    };
                    if attempt == 2 {
                        return Err(match kind {
                            Interrupt::Stalled => io::ErrorKind::TimedOut.into(),
                            Interrupt::Lost | Interrupt::Ready => {
                                io::Error::other("connection changed during authorization")
                            }
                        });
                    }
                    pipes.tx.clear();
                    if matches!(kind, Interrupt::Ready) {
                        continue;
                    }
                    if matches!(kind, Interrupt::Stalled) {
                        pipes.reconnect.notify_waiters();
                    }
                    loop {
                        match pipes.rx.pop() {
                            Some(Event::Ready(_, _)) => break,
                            Some(Event::Failed(err)) => return Err(err),
                            Some(_) => continue,
                            None if pipes.rx.state.lock().unwrap().closed => {
                                return Err(io::ErrorKind::BrokenPipe.into())
                            }
                            None => pipes.rx.not_empty.notified().await,
                        }
                    }
                }
                Err(io::ErrorKind::TimedOut.into())
            };
            complete(
                timeout(Duration::from_secs(30), exchange)
                    .await
                    .unwrap_or_else(|_| Err(io::ErrorKind::TimedOut.into())),
            );
        });
        Negotiation { worker }
    }
}

impl Drop for Link {
    fn drop(&mut self) {
        self.close();
    }
}

async fn supervise(routes: Vec<Route>, pipes: Arc<Pipes>) {
    let mut previous = None;
    let mut delay = Duration::from_millis(100);
    let mut serial = 0;
    loop {
        match route::race(&routes, previous).await {
            Ok((socket, wire, index, rtt)) => {
                previous = Some(index);
                *pipes.route.lock().unwrap() = Some((index, rtt));
                pipes.deliver(Event::Ready(index, rtt)).await;
                let start = Instant::now();
                tokio::select! {
                    _ = pipes.reconnect.notified() => {},
                    _ = socket.run(wire, &pipes, &mut serial) => {},
                }
                let lane = std::mem::take(&mut *pipes.lane.lock().unwrap());
                serial = serial.max(lane.serial);
                drop(lane);
                #[cfg(target_os = "linux")]
                {
                    *pipes.direct_rx.lock().unwrap() = None;
                }
                pipes.deliver(Event::Lost(serial)).await;
                if start.elapsed() > Duration::from_secs(5) {
                    delay = Duration::from_millis(100);
                    continue;
                }
            }
            Err(err) if previous.is_none() => {
                pipes.deliver(Event::Failed(err)).await;
                pipes.tx.close();
                pipes.rx.close();
                return;
            }
            Err(_) => {}
        }
        sleep(delay).await;
        delay = (delay * 2).min(Duration::from_secs(5));
    }
}

#[cfg(target_os = "linux")]
pub struct DirectRx {
    socket: Arc<std::net::TcpStream>,
    buf: Vec<u8>,
    pos: usize,
    filled: usize,
    eof: bool,
}

#[cfg(target_os = "linux")]
impl DirectRx {
    pub fn raw_fd(&self) -> i32 {
        use std::os::fd::AsRawFd;
        self.socket.as_raw_fd()
    }

    pub fn read_frames<E>(
        &mut self,
        max: usize,
        mut on_frame: impl FnMut(&[u8]) -> Result<bool, E>,
    ) -> Result<(usize, bool), E> {
        use std::io::Read;
        if self.pos > 0 {
            if self.pos == self.filled {
                self.pos = 0;
                self.filled = 0;
            } else if self.pos >= 32768 || self.filled >= 65536 {
                let remaining = self.filled - self.pos;
                self.buf.copy_within(self.pos..self.filled, 0);
                self.pos = 0;
                self.filled = remaining;
            }
        }
        if !self.eof {
            loop {
                let avail = self.filled - self.pos;
                let mut need = 4096usize;
                if avail >= 4 {
                    let len =
                        u32::from_le_bytes(self.buf[self.pos..self.pos + 4].try_into().unwrap())
                            as usize;
                    if !(4..MAX_FRAME).contains(&len) {
                        self.eof = true;
                        break;
                    }
                    let frame_total = 4 + len;
                    if frame_total <= avail && avail >= 65536 {
                        break;
                    }
                    if frame_total > avail {
                        need = (frame_total - avail).min(65536).max(4096);
                    }
                }
                if self.buf.len() - self.filled < need {
                    let next_len = (self.filled + need).min(MAX_FRAME + 4);
                    if next_len > self.buf.len() {
                        self.buf.resize(next_len, 0);
                    }
                }
                if self.filled >= self.buf.len() {
                    break;
                }
                match (&*self.socket).read(&mut self.buf[self.filled..]) {
                    Ok(0) => {
                        self.eof = true;
                        break;
                    }
                    Ok(n) => {
                        self.filled += n;
                        let avail = self.filled - self.pos;
                        if avail >= 65536 {
                            let len = u32::from_le_bytes(
                                self.buf[self.pos..self.pos + 4].try_into().unwrap(),
                            ) as usize;
                            if (4..MAX_FRAME).contains(&len) && avail >= 4 + len {
                                break;
                            }
                        }
                    }
                    Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                    Err(e) if e.kind() == io::ErrorKind::WouldBlock => break,
                    Err(_) => {
                        self.eof = true;
                        break;
                    }
                }
            }
        }
        let mut count = 0;
        while count < max && self.filled - self.pos >= 4 {
            let len =
                u32::from_le_bytes(self.buf[self.pos..self.pos + 4].try_into().unwrap()) as usize;
            if !(4..MAX_FRAME).contains(&len) {
                if count == 0 {
                    self.eof = true;
                }
                break;
            }
            if len == 4 && count > 0 {
                break;
            }
            if self.filled - self.pos < 4 + len {
                break;
            }
            let frame = &self.buf[self.pos + 4..self.pos + 4 + len];
            let keep = on_frame(frame)?;
            self.pos += 4 + len;
            count += 1;
            if !keep || len == 4 {
                break;
            }
        }
        if self.pos == self.filled {
            self.pos = 0;
            self.filled = 0;
            if self.buf.len() > 256 * 1024 {
                self.buf.truncate(65536);
                self.buf.shrink_to(65536);
            }
        }
        Ok((count, self.eof && count == 0))
    }
}

enum FastSocket {
    Tokio(Arc<tokio::net::tcp::OwnedWriteHalf>),
    #[cfg(target_os = "linux")]
    Std(Arc<std::net::TcpStream>),
}

impl FastSocket {
    fn try_write(&self, data: &[u8]) -> io::Result<usize> {
        match self {
            Self::Tokio(socket) => socket.try_write(data),
            #[cfg(target_os = "linux")]
            Self::Std(socket) => {
                use std::io::Write;
                (&**socket).write(data)
            }
        }
    }
}

#[derive(Default)]
struct FastLane {
    idle: Option<FastSocket>,
    remainder: Option<Vec<u8>>,
    serial: u64,
}

struct DirectWriter<'a> {
    socket: Arc<tokio::net::tcp::OwnedWriteHalf>,
    lane: &'a Mutex<FastLane>,
}

impl BatchWriter for DirectWriter<'_> {
    fn idle(&self, tx: &Queue<Packet>) {
        let mut lane = self.lane.lock().unwrap();
        if lane.remainder.is_none() && tx.state.lock().unwrap().queue.is_empty() {
            lane.idle = Some(FastSocket::Tokio(self.socket.clone()));
        }
    }

    fn remainder(&self) -> Option<Vec<u8>> {
        let mut lane = self.lane.lock().unwrap();
        lane.idle = None;
        lane.remainder.take()
    }

    async fn send_batch(&mut self, data: &mut Vec<u8>) -> io::Result<()> {
        let mut bytes = &data[..];
        while !bytes.is_empty() {
            match self.socket.try_write(bytes) {
                Ok(0) => return Err(io::ErrorKind::WriteZero.into()),
                Ok(n) => bytes = &bytes[n..],
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                    self.socket.writable().await?;
                }
                Err(e) => return Err(e),
            }
        }
        Ok(())
    }
}

#[cfg(target_os = "linux")]
struct StdDirectWriter<'a> {
    socket: Arc<std::net::TcpStream>,
    fd: tokio::io::unix::AsyncFd<std::net::TcpStream>,
    lane: &'a Mutex<FastLane>,
}

#[cfg(target_os = "linux")]
impl BatchWriter for StdDirectWriter<'_> {
    fn idle(&self, tx: &Queue<Packet>) {
        let mut lane = self.lane.lock().unwrap();
        if lane.remainder.is_none() && tx.state.lock().unwrap().queue.is_empty() {
            lane.idle = Some(FastSocket::Std(self.socket.clone()));
        }
    }

    fn remainder(&self) -> Option<Vec<u8>> {
        let mut lane = self.lane.lock().unwrap();
        lane.idle = None;
        lane.remainder.take()
    }

    async fn send_batch(&mut self, data: &mut Vec<u8>) -> io::Result<()> {
        use std::io::Write;
        let mut bytes = &data[..];
        while !bytes.is_empty() {
            match (&*self.socket).write(bytes) {
                Ok(0) => return Err(io::ErrorKind::WriteZero.into()),
                Ok(n) => bytes = &bytes[n..],
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                    let mut guard = self.fd.writable().await?;
                    match guard.try_io(|inner| inner.get_ref().write(bytes)) {
                        Ok(Ok(0)) => return Err(io::ErrorKind::WriteZero.into()),
                        Ok(Ok(n)) => bytes = &bytes[n..],
                        Ok(Err(e)) if e.kind() == io::ErrorKind::Interrupted => continue,
                        Ok(Err(e)) => return Err(e),
                        Err(_) => continue,
                    }
                }
                Err(e) => return Err(e),
            }
        }
        Ok(())
    }
}

#[cfg(target_os = "linux")]
pub(crate) async fn pump_direct(
    mut socket: tokio::net::TcpStream,
    pipes: &Pipes,
    serial: &mut u64,
) -> io::Result<()> {
    let mut leftover = Vec::new();
    if !pipes.direct_rx_enabled.load(Ordering::Acquire) {
        let (rd, wr) = socket.into_split();
        let mut reader = tokio::io::BufReader::with_capacity(65536, rd);
        let wr = Arc::new(wr);
        {
            let stop_write = AtomicBool::new(false);
            let direct = DirectWriter {
                socket: wr.clone(),
                lane: &pipes.lane,
            };
            let read_fut = read_frames_until_handoff(&mut reader, pipes);
            let write_fut =
                write_frames_stoppable(direct, None, None, &pipes.tx, serial, Some(&stop_write));
            tokio::pin!(read_fut);
            tokio::pin!(write_fut);
            tokio::select! {
                res = &mut read_fut => res?,
                res = &mut write_fut => return res,
            }
            stop_write.store(true, Ordering::Release);
            pipes.tx.not_empty.notify_one();
            write_fut.await?;
        }
        pipes.lane.lock().unwrap().idle = None;
        leftover = reader.buffer().to_vec();
        let rd = reader.into_inner();
        let wr = Arc::try_unwrap(wr).map_err(|_| io::Error::other("direct writer busy"))?;
        socket = rd.reunite(wr).map_err(io::Error::other)?;
    }
    let std_tcp = Arc::new(socket.into_std()?);
    let writer_fd = unsafe {
        tokio::io::unix::AsyncFd::register_with_interest(
            std_tcp.try_clone()?,
            tokio::io::Interest::WRITABLE,
        )?
    };
    let mut rx_buf = vec![0u8; leftover.len().max(65536)];
    let filled = leftover.len();
    rx_buf[..filled].copy_from_slice(&leftover);
    *pipes.direct_rx.lock().unwrap() = Some(DirectRx {
        socket: std_tcp.clone(),
        buf: rx_buf,
        pos: 0,
        filled,
        eof: false,
    });
    pipes.wake_rx();
    let writer = StdDirectWriter {
        socket: std_tcp,
        fd: writer_fd,
        lane: &pipes.lane,
    };
    write_frames_stoppable(writer, None, None, &pipes.tx, serial, None).await
}

#[cfg(not(target_os = "linux"))]
pub(crate) async fn pump_direct(
    socket: tokio::net::TcpStream,
    pipes: &Pipes,
    serial: &mut u64,
) -> io::Result<()> {
    let (rd, wr) = socket.into_split();
    let direct = DirectWriter {
        socket: Arc::new(wr),
        lane: &pipes.lane,
    };
    pump(rd, direct, Wire::default(), pipes, serial).await
}

#[cfg(target_os = "linux")]
async fn read_frames_until_handoff<R: AsyncRead + Unpin>(
    reader: &mut tokio::io::BufReader<R>,
    pipes: &Pipes,
) -> io::Result<()> {
    let mut batch = VecDeque::with_capacity(64);
    loop {
        let handoff = pipes.handoff.notified();
        tokio::pin!(handoff);
        handoff.as_mut().enable();
        if pipes.direct_rx_enabled.load(Ordering::Acquire) {
            return Ok(());
        }
        let mut header = [0; 4];
        let n = tokio::select! {
            biased;
            _ = &mut handoff => continue,
            res = reader.read(&mut header) => res?,
        };
        if n == 0 {
            return Err(io::ErrorKind::UnexpectedEof.into());
        }
        if n < header.len() {
            timeout(Duration::from_secs(30), reader.read_exact(&mut header[n..])).await??;
        }
        let len = u32::from_le_bytes(header) as usize;
        if !(4..MAX_FRAME).contains(&len) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "invalid MTProto frame size",
            ));
        }
        let mut frame = vec![0; len];
        timeout(Duration::from_secs(30), reader.read_exact(&mut frame)).await??;
        let size = frame.len();
        batch.push_back((Event::Packet(frame), size));
        while batch.len() < 64 {
            let buf = reader.buffer();
            if buf.len() < 4 {
                break;
            }
            let next_len = u32::from_le_bytes(buf[..4].try_into().unwrap()) as usize;
            if !(4..MAX_FRAME).contains(&next_len) || buf.len() < 4 + next_len {
                break;
            }
            let next = buf[4..4 + next_len].to_vec();
            reader.consume(4 + next_len);
            let next_size = next.len();
            batch.push_back((Event::Packet(next), next_size));
        }
        pipes.deliver_batch(&mut batch).await;
    }
}

trait BatchWriter {
    fn idle(&self, _tx: &Queue<Packet>) {}
    fn remainder(&self) -> Option<Vec<u8>> {
        None
    }
    async fn send_batch(&mut self, data: &mut Vec<u8>) -> io::Result<()>;
}
impl<W: AsyncWrite + Unpin> BatchWriter for W {
    async fn send_batch(&mut self, data: &mut Vec<u8>) -> io::Result<()> {
        self.write_all(data).await
    }
}

async fn pump<R: AsyncRead + Unpin, W: BatchWriter>(
    reader: R,
    writer: W,
    wire: Wire,
    pipes: &Pipes,
    serial: &mut u64,
) -> io::Result<()> {
    tokio::select! {
        result=read_frames(reader,wire.decrypt,wire.padding.is_some(),pipes)=>result,
        result=write_frames(writer,wire.encrypt,wire.padding,&pipes.tx,serial)=>result,
    }
}

fn strip_padding(frame: &mut Vec<u8>) -> io::Result<()> {
    let len = frame.len();
    if len >= 20 {
        let end = if frame[..8] == [0; 8] {
            20usize.saturating_add(u32::from_le_bytes(frame[16..20].try_into().unwrap()) as usize)
        } else {
            len - (len - 8) % 16
        };
        if end > len || len - end > 15 {
            return Err(io::Error::other("invalid transport padding"));
        }
        frame.truncate(end);
    }
    Ok(())
}

async fn read_frames<R: AsyncRead + Unpin>(
    reader: R,
    mut decrypt: Option<Transform>,
    padded: bool,
    pipes: &Pipes,
) -> io::Result<()> {
    let mut reader = tokio::io::BufReader::with_capacity(65536, reader);
    let mut batch = VecDeque::with_capacity(64);
    loop {
        let mut header = [0; 4];
        let n = reader.read(&mut header).await?;
        if n == 0 {
            return Err(io::ErrorKind::UnexpectedEof.into());
        }
        if n < header.len() {
            timeout(Duration::from_secs(30), reader.read_exact(&mut header[n..])).await??;
        }
        if let Some(cipher) = &mut decrypt {
            cipher(&mut header);
        }
        let len = u32::from_le_bytes(header) as usize;
        if !(4..MAX_FRAME).contains(&len) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "invalid MTProto frame size",
            ));
        }
        let mut frame = vec![0; len];
        timeout(Duration::from_secs(30), reader.read_exact(&mut frame)).await??;
        if let Some(cipher) = &mut decrypt {
            cipher(&mut frame);
        }
        if padded {
            strip_padding(&mut frame)?;
        }
        let size = frame.len();
        batch.push_back((Event::Packet(frame), size));
        if decrypt.is_none() {
            while batch.len() < 64 {
                let buf = reader.buffer();
                if buf.len() < 4 {
                    break;
                }
                let next_len = u32::from_le_bytes(buf[..4].try_into().unwrap()) as usize;
                if !(4..MAX_FRAME).contains(&next_len) || buf.len() < 4 + next_len {
                    break;
                }
                let mut next = buf[4..4 + next_len].to_vec();
                if padded && strip_padding(&mut next).is_err() {
                    break;
                }
                reader.consume(4 + next_len);
                let next_size = next.len();
                batch.push_back((Event::Packet(next), next_size));
            }
        }
        pipes.deliver_batch(&mut batch).await;
    }
}

async fn write_frames<W: BatchWriter>(
    writer: W,
    encrypt: Option<Transform>,
    padding: Option<fn() -> io::Result<Vec<u8>>>,
    tx: &Queue<Packet>,
    serial: &mut u64,
) -> io::Result<()> {
    write_frames_stoppable(writer, encrypt, padding, tx, serial, None).await
}

async fn write_frames_stoppable<W: BatchWriter>(
    mut writer: W,
    mut encrypt: Option<Transform>,
    padding: Option<fn() -> io::Result<Vec<u8>>>,
    tx: &Queue<Packet>,
    serial: &mut u64,
    stop: Option<&AtomicBool>,
) -> io::Result<()> {
    let mut batch = Vec::new();
    loop {
        if let Some(mut tail) = writer.remainder() {
            timeout(Duration::from_secs(15), writer.send_batch(&mut tail)).await??;
        }
        if stop.is_some_and(|flag| flag.load(Ordering::Acquire)) {
            return Ok(());
        }
        let Some(mut packet) = tx.pop() else {
            writer.idle(tx);
            if stop.is_some_and(|flag| flag.load(Ordering::Acquire)) {
                return Ok(());
            }
            tx.not_empty.notified().await;
            continue;
        };
        batch.clear();
        for index in 0..64 {
            if packet.deadline > Instant::now() {
                *serial = packet.serial;
                if let Some(pad) = padding {
                    packet.data.extend(pad()?);
                    let len = (packet.data.len() - 4) as u32;
                    packet.data[..4].copy_from_slice(&len.to_le_bytes());
                }
                if batch.is_empty() && packet.data.len() >= MAX_BATCH {
                    batch = packet.data;
                } else {
                    batch.extend_from_slice(&packet.data);
                }
            }
            if batch.len() >= MAX_BATCH {
                break;
            }
            if index == 63 {
                break;
            }
            let room =
                (MAX_BATCH - batch.len()).saturating_sub(if padding.is_some() { 15 } else { 0 });
            let Some(next) = tx.pop_fitting(room) else {
                break;
            };
            packet = next;
        }
        if batch.is_empty() {
            continue;
        }
        if let Some(cipher) = &mut encrypt {
            cipher(&mut batch);
        }
        timeout(Duration::from_secs(15), writer.send_batch(&mut batch)).await??;
        if batch.capacity() > MAX_BATCH * 2 {
            batch = Vec::new();
        }
        if batch.len() >= MAX_BATCH {
            tokio::task::yield_now().await;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::duplex;
    fn packet(serial: u64, n: usize) -> Packet {
        Packet {
            serial,
            data: vec![serial as u8; n],
            deadline: Instant::now() + Duration::from_secs(10),
        }
    }
    #[tokio::test]
    async fn fragmented_and_oversize_frames() {
        let pipes = Pipes::new();
        let (a, mut b) = duplex(3);
        let (result, ()) = tokio::join!(read_frames(a, None, false, &pipes), async move {
            b.write_all(&[4, 0, 0, 0, 1, 2, 3, 4, 0, 0, 0, 1])
                .await
                .unwrap();
        });
        assert_eq!(result.unwrap_err().kind(), io::ErrorKind::InvalidData);
        assert!(matches!(pipes.rx.pop(),Some(Event::Packet(data)) if data==[1,2,3,4]));
    }
    #[test]
    fn oversized_batch_tail_stays_queued() {
        let queue = Queue::new();
        queue.push(1, MAX_BATCH).unwrap();
        queue.push(2, 4).unwrap();
        assert_eq!(queue.pop_fitting(MAX_BATCH - 1), None);
        assert_eq!(queue.pop(), Some(1));
        assert_eq!(queue.pop(), Some(2));
    }
    #[test]
    fn bounded_in_count_and_bytes() {
        let queue = Queue::new();
        for _ in 0..MAX_QUEUED {
            queue.push((), 1).unwrap();
        }
        assert!(queue.push((), 1).is_err());
        assert!(queue.pop().is_some());
        assert!(queue.push((), MAX_FRAME).is_err());
        assert!(queue.push((), 1).is_ok());
    }
    #[test]
    fn one_large_frame_does_not_deadlock_a_small_queue() {
        let queue = Queue::new();
        queue.push(1, QUEUE_BUDGET).unwrap();
        assert!(queue.push(2, 1).is_err());
        assert_eq!(queue.pop(), Some(1));
        queue.push(3, MAX_FRAME).unwrap();
        assert!(queue.push(4, 1).is_err());
        assert_eq!(queue.pop(), Some(3));
    }
    #[tokio::test]
    async fn connection_loss_preserves_unsent_queue() {
        let pipes = Pipes::new();
        assert!(pipes.tx.push(packet(1, MAX_BATCH), MAX_BATCH).is_ok());
        assert!(pipes.tx.push(packet(2, 4), 4).is_ok());
        let (socket, peer) = duplex(32);
        let (rd, wr) = tokio::io::split(socket);
        let mut serial = 0;
        let (result, ()) = tokio::join!(
            pump(rd, wr, Wire::default(), &pipes, &mut serial),
            async move {
                let mut peer = peer;
                assert_eq!(peer.read_u8().await.unwrap(), 1);
            }
        );
        assert!(result.is_err());
        assert_eq!(serial, 1);
        let (socket, mut peer) = duplex(32);
        let mut data = [0; 4];
        tokio::select! {
            _=write_frames(socket,None,None,&pipes.tx,&mut serial)=>panic!(),
            result=peer.read_exact(&mut data)=>{result.unwrap();}
        }
        assert_eq!(data, [2; 4]);
        assert_eq!(serial, 2);
    }
    #[tokio::test]
    async fn hundred_sessions_keep_order_under_load() {
        let mut workers = tokio::task::JoinSet::new();
        for _ in 0..100 {
            workers.spawn(async{
                let pipes=Pipes::new();
                for i in 1..=200{assert!(pipes.tx.push(packet(i,8),8).is_ok());}
                let (a,mut b)=duplex(128);
                let mut serial=0;
                tokio::select!{
                    _=write_frames(a,None,None,&pipes.tx,&mut serial)=>panic!(),
                    _=async{for i in 1..=200{let mut buf=[0;8];b.read_exact(&mut buf).await.unwrap();assert_eq!(buf,[i;8]);}}=>{}
                }
                assert_eq!(serial,200);
            });
        }
        while let Some(result) = workers.join_next().await {
            result.unwrap();
        }
    }
}
