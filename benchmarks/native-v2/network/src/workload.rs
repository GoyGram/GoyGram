use crate::fixture::{frame, invalid, pattern, verify, Fixture, Gate, DROP, REPLY_XOR};
#[cfg(target_os = "linux")]
use goygram_net::DirectRx;
use goygram_net::{Event, Link, Packet, Route};
use std::{
    collections::VecDeque,
    io,
    sync::{mpsc, Arc, Barrier},
    thread,
    time::{Duration, Instant},
};

const TIMEOUT: Duration = Duration::from_secs(10);

fn timed_out() -> io::Error {
    io::Error::new(io::ErrorKind::TimedOut, "native link fixture timeout")
}

fn wait(link: &Link, bytes: usize, deadline: Instant) -> io::Result<()> {
    let (tx, rx) = mpsc::channel();
    if link.wait(
        bytes,
        Box::new(move || {
            let _ = tx.send(());
        }),
    )? {
        rx.recv_timeout(deadline.saturating_duration_since(Instant::now()))
            .map_err(|_| timed_out())?;
    } else if Instant::now() >= deadline {
        return Err(timed_out());
    }
    Ok(())
}

fn next_event(link: &Link) -> io::Result<Event> {
    let deadline = Instant::now() + TIMEOUT;
    loop {
        if let Some(event) = link.receive() {
            return Ok(event);
        }
        wait(link, 0, deadline)?;
    }
}

fn ready(link: &Link) -> io::Result<usize> {
    match next_event(link)? {
        Event::Ready(index, _) => Ok(index),
        Event::Failed(error) => Err(error),
        _ => Err(invalid("expected Ready event")),
    }
}

fn packet(id: u64, body: &[u8]) -> Packet {
    Packet {
        data: frame(id, body),
        serial: id,
        deadline: Instant::now() + TIMEOUT,
    }
}

fn send(link: &Link, mut rejected: Packet) -> io::Result<()> {
    let deadline = rejected.deadline;
    loop {
        match link.submit(rejected) {
            Ok(()) => return Ok(()),
            Err(p) => rejected = p,
        }
        wait(link, rejected.data.len(), deadline)?;
    }
}

#[derive(Clone, Copy)]
pub struct Flow {
    pub request_bytes: usize,
    pub response_bytes: usize,
    pub window: usize,
    pub connections: usize,
    pub delay_ms: u64,
    pub direct: bool,
}

pub struct Measurement {
    pub elapsed_ns: u64,
    pub operations: u64,
    pub verified_bytes: u64,
    pub latencies_ns: Vec<u64>,
    pub submit_rejections: u64,
    pub max_in_flight: usize,
    pub route_selection_ns: Option<Vec<u64>>,
}

impl Measurement {
    fn empty(operations: usize) -> Self {
        Self {
            elapsed_ns: 0,
            operations: operations as u64,
            verified_bytes: 0,
            latencies_ns: Vec::with_capacity(operations),
            submit_rejections: 0,
            max_in_flight: 0,
            route_selection_ns: None,
        }
    }
    fn roundtrip(&mut self, t: Instant, bytes: usize) {
        self.latencies_ns.push(elapsed(t));
        self.verified_bytes += bytes as u64;
    }
}

pub fn elapsed(t: Instant) -> u64 {
    t.elapsed().as_nanos().max(1).try_into().unwrap_or(u64::MAX)
}

struct Incoming {
    buffer: Vec<Event>,
    #[cfg(target_os = "linux")]
    direct: Option<DirectRx>,
}

impl Incoming {
    fn new(link: &Link, direct: bool) -> io::Result<Self> {
        #[cfg(target_os = "linux")]
        let direct = if direct {
            let deadline = Instant::now() + TIMEOUT;
            loop {
                if let Some(receiver) = link.take_direct_rx() {
                    break Some(receiver);
                }
                wait(link, 0, deadline)?;
            }
        } else {
            None
        };
        #[cfg(not(target_os = "linux"))]
        if direct {
            return Err(invalid("direct read is only available on Linux"));
        }
        Ok(Self {
            buffer: Vec::with_capacity(64),
            #[cfg(target_os = "linux")]
            direct,
        })
    }

    fn batch(&mut self, link: &Link, body: &[u8], out: &mut Vec<u64>) -> io::Result<()> {
        out.clear();
        let deadline = Instant::now() + TIMEOUT;
        #[cfg(target_os = "linux")]
        if let Some(receiver) = self.direct.as_mut() {
            loop {
                let (count, eof) = receiver.read_frames(64, |bytes| {
                    out.push(verify(bytes, body)? ^ REPLY_XOR);
                    Ok::<_, io::Error>(true)
                })?;
                if eof {
                    return Err(invalid("direct receiver reached EOF"));
                }
                if count > 0 {
                    return Ok(());
                }
                let mut poll = libc::pollfd {
                    fd: receiver.raw_fd(),
                    events: libc::POLLIN,
                    revents: 0,
                };
                let ms = deadline
                    .saturating_duration_since(Instant::now())
                    .as_millis() as i32;
                if ms == 0 {
                    return Err(timed_out());
                }
                match unsafe { libc::poll(&mut poll, 1, ms) } {
                    0 => return Err(timed_out()),
                    n if n > 0 => continue,
                    _ => {
                        let e = io::Error::last_os_error();
                        if e.kind() != io::ErrorKind::Interrupted {
                            return Err(e);
                        }
                    }
                }
            }
        }
        loop {
            link.receive_batch(64, &mut self.buffer);
            if !self.buffer.is_empty() {
                for event in self.buffer.drain(..) {
                    match event {
                        Event::Packet(bytes) => out.push(verify(&bytes, body)? ^ REPLY_XOR),
                        Event::Failed(error) => return Err(error),
                        _ => return Err(invalid("unexpected link state while receiving packets")),
                    }
                }
                return Ok(());
            }
            wait(link, 0, deadline)?;
        }
    }
}

fn transfer(
    link: &Link,
    mut incoming: Incoming,
    count: usize,
    flow: Flow,
    request: &[u8],
    response: &[u8],
) -> io::Result<Measurement> {
    let mut result = Measurement::empty(count);
    let mut expected = VecDeque::with_capacity(flow.window);
    let mut replies = Vec::with_capacity(64);
    let mut index = 0;
    let mut pending = None;
    while result.latencies_ns.len() < count {
        while index < count && expected.len() < flow.window {
            let id = index as u64 + 1;
            let (started, frame) = pending
                .take()
                .unwrap_or_else(|| (Instant::now(), packet(id, request)));
            if expected.is_empty() {
                send(link, frame)?;
            } else if let Err(rejected) = link.submit(frame) {
                result.submit_rejections += 1;
                pending = Some((started, rejected));
                break;
            }
            expected.push_back((id, started));
            index += 1;
        }
        result.max_in_flight = result.max_in_flight.max(expected.len());
        incoming.batch(link, response, &mut replies)?;
        for received in &replies {
            let (id, t) = expected
                .pop_front()
                .ok_or_else(|| invalid("unexpected response"))?;
            if id != *received {
                return Err(invalid("missing, duplicate or out-of-order response"));
            }
            result.roundtrip(t, flow.request_bytes + flow.response_bytes);
        }
    }
    Ok(result)
}

pub fn flow(fixture: &Fixture, spec: Flow, iterations: usize) -> io::Result<Measurement> {
    let route = fixture.listen(
        spec.request_bytes,
        spec.response_bytes,
        Duration::from_millis(spec.delay_ms),
        None,
    )?;
    let mut links = Vec::new();
    for _ in 0..spec.connections {
        let link = Link::start(vec![route.clone()])?;
        #[cfg(target_os = "linux")]
        if spec.direct {
            link.enable_direct_rx();
        }
        ready(&link)?;
        let incoming = Incoming::new(&link, spec.direct)?;
        links.push((link, incoming));
    }
    let req = pattern(spec.request_bytes, 37);
    let resp = pattern(spec.response_bytes, 193);
    let mut combined = Measurement::empty(iterations);
    let barrier = Barrier::new(links.len() + 1);
    thread::scope(|scope| -> io::Result<()> {
        let workers = links
            .iter_mut()
            .enumerate()
            .map(|(number, (link, incoming))| {
                let worker_count = iterations / spec.connections
                    + usize::from(number < iterations % spec.connections);
                let incoming = std::mem::replace(
                    incoming,
                    Incoming {
                        buffer: Vec::new(),
                        #[cfg(target_os = "linux")]
                        direct: None,
                    },
                );
                let (req, resp, barrier) = (&req, &resp, &barrier);
                scope.spawn(move || {
                    barrier.wait();
                    transfer(link, incoming, worker_count, spec, req, resp)
                })
            })
            .collect::<Vec<_>>();
        let started = Instant::now();
        barrier.wait();
        let rows: Vec<_> = workers
            .into_iter()
            .map(|worker| {
                worker
                    .join()
                    .map_err(|_| invalid("loopback client worker panicked"))?
            })
            .collect::<io::Result<_>>()?;
        combined.elapsed_ns = elapsed(started);
        for row in rows {
            combined.verified_bytes += row.verified_bytes;
            combined.latencies_ns.extend(row.latencies_ns);
            combined.submit_rejections += row.submit_rejections;
            combined.max_in_flight = combined.max_in_flight.max(row.max_in_flight);
        }
        Ok(())
    })?;
    Ok(combined)
}

fn fetch(link: &Link, id: u64, request: &[u8], response: &[u8]) -> io::Result<()> {
    send(link, packet(id, request))?;
    receive_id(link, id, response)
}

fn receive_id(link: &Link, id: u64, response: &[u8]) -> io::Result<()> {
    match next_event(link)? {
        Event::Packet(bytes) if verify(&bytes, response)? == id ^ REPLY_XOR => Ok(()),
        Event::Failed(error) => Err(error),
        _ => Err(invalid("wrong echo or unexpected Link event")),
    }
}

pub fn reconnect(fixture: &Fixture, iterations: usize) -> io::Result<Measurement> {
    let mut m = Measurement::empty(iterations);
    let request = pattern(64, 37);
    let response = pattern(64, 193);
    let route = fixture.listen(64, 64, Duration::ZERO, None)?;
    for _ in 0..iterations {
        let link = Link::start(vec![route.clone()])?;
        ready(&link)?;
        fetch(&link, 1, &request, &response)?;
        let t = Instant::now();
        send(&link, packet(DROP, &request))?;
        if !matches!(next_event(&link)?, Event::Lost(_)) {
            return Err(invalid("expected Lost after peer disconnect"));
        }
        ready(&link)?;
        fetch(&link, 2, &request, &response)?;
        m.roundtrip(t, 192);
    }
    m.elapsed_ns = m.latencies_ns.iter().sum();
    Ok(m)
}

pub fn pressure(fixture: &Fixture, iterations: usize, by_bytes: bool) -> io::Result<Measurement> {
    let size = if by_bytes { (256 << 10) - 4 } else { 32 };
    let bound = if by_bytes { 8 } else { 256 };
    let request = pattern(size, 37);
    let response = pattern(32, 193);
    let mut m = Measurement::empty(iterations);
    for _ in 0..iterations {
        let gate = Arc::new(Gate::default());
        let route = fixture.listen(size, 32, Duration::ZERO, Some(gate.clone()))?;
        let link = Link::start(vec![route])?;
        for i in 1..=bound {
            if link.submit(packet(i, &request)).is_err() {
                return Err(invalid("queue filled before known limit"));
            }
        }
        let rejected = link
            .submit(packet(bound + 1, &request))
            .err()
            .ok_or_else(|| invalid("queue failed to apply expected backpressure"))?;
        m.submit_rejections += 1;
        m.max_in_flight = bound as usize;
        let t = Instant::now();
        gate.open();
        ready(&link)?;
        for id in 1..=bound {
            receive_id(&link, id, &response)?;
        }
        send(&link, rejected)?;
        receive_id(&link, bound + 1, &response)?;
        m.roundtrip(t, (size + 32) * (bound as usize + 1));
    }
    m.elapsed_ns = m.latencies_ns.iter().sum();
    Ok(m)
}

pub fn race(fixture: &Fixture, iterations: usize) -> io::Result<Measurement> {
    let mut m = Measurement::empty(iterations);
    let slow = Gate::default();
    let routes: Vec<Route> = vec![
        fixture.listen(64, 64, Duration::ZERO, Some(Arc::new(slow)))?,
        fixture.listen(64, 64, Duration::ZERO, None)?,
    ];
    let request = pattern(64, 37);
    let response = pattern(64, 193);
    let mut ready_samples = Vec::with_capacity(iterations);
    for _ in 0..iterations {
        let t = Instant::now();
        let link = Link::start(routes.clone())?;
        if ready(&link)? != 1 || link.route().map(|r| r.0) != Some(1) {
            return Err(invalid(
                "expected available fallback, not stalled CONNECT proxy",
            ));
        }
        ready_samples.push(elapsed(t));
        fetch(&link, 1, &request, &response)?;
        m.roundtrip(t, 128);
    }
    m.elapsed_ns = m.latencies_ns.iter().sum();
    m.route_selection_ns = Some(ready_samples);
    Ok(m)
}
