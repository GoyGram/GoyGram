use crate::{bulk_crypto, mtproto_packet, mtproxy, tl_decode, tl_encode};
use goygram_net::{
    envelope::{self, Payload},
    Event, Link, Packet, Proxy, Route,
};
use md5::{Digest, Md5};
use pyo3::{
    exceptions::{PyConnectionError, PyValueError},
    prelude::*,
    types::{PyBytes, PyDict, PyList},
    IntoPyObjectExt,
};
use std::{
    fs::{File, OpenOptions},
    io::{Read, Write},
    path::PathBuf,
    sync::Arc,
    time::{Duration, Instant},
};
use zeroize::Zeroizing;

#[pyclass(module = "goygram.ext")]
struct _MTConnection {
    link: Link,
    #[cfg(target_os = "linux")]
    signal: std::sync::OnceLock<Arc<File>>,
    #[cfg(target_os = "linux")]
    direct_rx: std::sync::Mutex<Option<goygram_net::DirectRx>>,
}

#[pyclass(module = "goygram.ext")]
struct _Frame {
    data: Vec<u8>,
}

#[pyclass(module = "goygram.ext")]
struct _FileBlock {
    data: Payload,
}

#[pymethods]
impl _FileBlock {
    fn __len__(&self) -> usize {
        self.data.bytes().len()
    }
    fn __bytes__(&self, py: Python<'_>) -> Py<PyBytes> {
        PyBytes::new(py, self.data.bytes()).unbind()
    }
}

#[pyclass(module = "goygram.ext")]
struct _DiskFile {
    file: Option<File>,
    checksum: Md5,
}

#[pymethods]
impl _DiskFile {
    #[new]
    fn new(py: Python<'_>, path: PathBuf, write: bool) -> PyResult<Self> {
        let file = py.allow_threads(move || {
            if write {
                let mut options = OpenOptions::new();
                options.create_new(true).write(true);
                #[cfg(unix)]
                {
                    use std::os::unix::fs::OpenOptionsExt;
                    options.mode(0o600);
                }
                options.open(path)
            } else {
                File::open(path)
            }
        })?;
        Ok(Self {
            file: Some(file),
            checksum: Md5::new(),
        })
    }
    fn size(&self) -> PyResult<u64> {
        Ok(self.handle()?.metadata()?.len())
    }
    fn md5_hex(&self) -> String {
        hex::encode(self.checksum.clone().finalize())
    }
    #[pyo3(signature=(size, checksum=false))]
    fn read(&mut self, py: Python<'_>, size: usize, checksum: bool) -> PyResult<_FileBlock> {
        if !(1..=524288).contains(&size) {
            return Err(PyValueError::new_err("invalid file block size"));
        }
        let mut buf = vec![0; size];
        let mut file = self.handle()?;
        py.allow_threads(|| file.read_exact(&mut buf))?;
        if checksum {
            py.allow_threads(|| self.checksum.update(&buf));
        }
        Ok(_FileBlock {
            data: Payload::new(buf),
        })
    }
    fn write(&mut self, py: Python<'_>, block: &_FileBlock) -> PyResult<()> {
        let mut file = self.handle()?;
        py.allow_threads(|| file.write_all(block.data.bytes()))?;
        Ok(())
    }
    fn close(&mut self, py: Python<'_>) {
        let file = self.file.take();
        py.allow_threads(move || drop(file));
    }
}
impl _DiskFile {
    fn handle(&self) -> PyResult<&File> {
        self.file
            .as_ref()
            .ok_or_else(|| PyValueError::new_err("closed file"))
    }
}

type ProxyArgs = (String, String, u16, Option<String>, Option<String>);
fn proxy(config: ProxyArgs, dc: i16) -> PyResult<Proxy> {
    let (kind, host, port, user, password) = config;
    let credentials = match (user, password) {
        (None, None) => None,
        (name, pwd) => Some((name.unwrap_or_default(), pwd.unwrap_or_default())),
    };
    match kind.as_str() {
        "ws" | "wss" => Ok(Proxy::Web(host, port, credentials.unwrap_or_default().0)),
        "http" => Ok(Proxy::Http(host, port, credentials)),
        "socks5" | "socks5h" => Ok(Proxy::Socks(host, port, credentials)),
        "mtproxy" => {
            let raw = credentials.unwrap_or_default().0;
            let secret = Zeroizing::new(
                hex::decode(raw).map_err(|_| PyValueError::new_err("invalid MTProxy secret"))?,
            );
            if dc == 0 || !(secret.len() == 16 || (secret.len() == 17 && secret[0] == 0xdd)) {
                return Err(PyValueError::new_err(
                    "MTProxy requires a DC and a standard or dd secret",
                ));
            }
            Ok(Proxy::Telegram(
                host,
                port,
                Arc::new(move || mtproxy::wire(&secret, dc)),
            ))
        }
        _ => Err(PyValueError::new_err("unsupported proxy scheme")),
    }
}

fn decode_rpc_body(py: Python<'_>, cid: u32, data: &[u8]) -> PyResult<PyObject> {
    let raw = || PyBytes::new(py, data).into_any().unbind();
    match cid {
        0x44747e9a | 0x2ea2c0d4 | 0x957b50fb | 0xf8827ebf | 0xd7cef980 | 0x5e002502
        | 0x629f1980 | 0x068e9916 | 0x390d5c5e => Ok(raw()),
        0x2144ca19 if data.len() >= 12 => {
            let tail = &data[8..];
            let (start, size) = match tail.first() {
                Some(254) if tail.len() >= 4 => (
                    4,
                    u32::from_le_bytes([tail[1], tail[2], tail[3], 0]) as usize,
                ),
                Some(&n) if n < 254 => (1, n as usize),
                _ => return Err(PyValueError::new_err("invalid MTProto envelope")),
            };
            if (start + size).next_multiple_of(4) != tail.len() {
                return Err(PyValueError::new_err("invalid MTProto envelope"));
            }
            (
                i32::from_le_bytes(data[4..8].try_into().unwrap()),
                String::from_utf8_lossy(&tail[start..start + size]).into_owned(),
            )
                .into_py_any(py)
        }
        _ => Ok(tl_decode::deserialize_constructor(py, data).unwrap_or_else(|_| raw())),
    }
}

fn decode_into(
    py: Python<'_>,
    packet: &[u8],
    auth: &[u8],
    key_id: &[u8],
    session: &[u8],
    file_ids: &Bound<'_, PyAny>,
    list: &Bound<'_, PyList>,
) -> PyResult<()> {
    let (id, seq, plain) = mtproto_packet::decrypt(py, packet, auth, key_id, session)?;
    let bytes = plain.bytes();
    if bytes.len() >= 16 && u32::from_le_bytes(bytes[..4].try_into().unwrap()) == envelope::RPC {
        let req = i64::from_le_bytes(bytes[4..12].try_into().unwrap());
        let data = &bytes[12..];
        let cid = u32::from_le_bytes(data[..4].try_into().unwrap());
        if cid != 0x3072cfa1 && !(cid == 0x096a18d5 && file_ids.contains(req)?) {
            let value = decode_rpc_body(py, cid, data)?;
            let qr = cid == 0x564fe691
                || (data.len() < 65536
                    && data.windows(4).any(|w| w == [0x91, 0xe6, 0x4f, 0x56]));
            list.append((id, seq, Some(req), cid, qr, value))?;
            return Ok(());
        }
    } else if bytes.len() == 20 && u32::from_le_bytes(bytes[..4].try_into().unwrap()) == 0x347773c5
    {
        let result = PyDict::new(py);
        result.set_item("_", "pong")?;
        result.set_item(
            "msg_id",
            i64::from_le_bytes(bytes[4..12].try_into().unwrap()),
        )?;
        result.set_item(
            "ping_id",
            i64::from_le_bytes(bytes[12..20].try_into().unwrap()),
        )?;
        list.append((id, seq, None::<i64>, 0x347773c5u32, false, result))?;
        return Ok(());
    }
    let events = if packet.len() < 4096 {
        envelope::decode(id, seq, plain.payload())?
    } else {
        py.allow_threads(move || envelope::decode(id, seq, plain.payload()))?
    };
    for event in events {
        let data = event.body.bytes();
        let raw = || PyBytes::new(py, data).into_any().unbind();
        let cid = event.cid;
        let value = match (event.request, cid) {
            (None, envelope::CONTAINER) => py.None(),
            (Some(req), 0x096a18d5) if file_ids.contains(req)? => {
                let block = _FileBlock {
                    data: event.body.field(12)?,
                };
                let result = PyDict::new(py);
                result.set_item("_", "upload.file")?;
                result.set_item("bytes", Py::new(py, block)?)?;
                result.into_any().unbind()
            }
            (
                Some(_),
                0x44747e9a | 0x2ea2c0d4 | 0x957b50fb | 0xf8827ebf | 0xd7cef980 | 0x5e002502
                | 0x629f1980 | 0x068e9916 | 0x390d5c5e,
            ) => raw(),
            (None, 0x347773c5) if data.len() == 20 => {
                let result = PyDict::new(py);
                result.set_item("_", "pong")?;
                result.set_item(
                    "msg_id",
                    i64::from_le_bytes(data[4..12].try_into().unwrap()),
                )?;
                result.set_item(
                    "ping_id",
                    i64::from_le_bytes(data[12..20].try_into().unwrap()),
                )?;
                result.into_any().unbind()
            }
            (None, 0xedab447b | 0xa7eff811) => {
                let expected = if cid == 0xedab447b { 28 } else { 20 };
                if data.len() != expected {
                    return Err(PyValueError::new_err("invalid bad message notification"));
                }
                let salt = (expected == 28).then(|| PyBytes::new(py, &data[20..]));
                (
                    i64::from_le_bytes(data[4..12].try_into().unwrap()),
                    i32::from_le_bytes(data[16..20].try_into().unwrap()),
                    salt,
                )
                    .into_py_any(py)?
            }
            (None, 0x9ec20908) if data.len() == 28 => {
                u64::from_le_bytes(data[20..].try_into().unwrap()).into_py_any(py)?
            }
            (Some(_), 0x2144ca19) if data.len() >= 12 => {
                let text = event.body.field(8)?;
                (
                    i32::from_le_bytes(data[4..8].try_into().unwrap()),
                    String::from_utf8_lossy(text.bytes()).into_owned(),
                )
                    .into_py_any(py)?
            }
            (None, 0x62d6b459) => py.None(),
            _ => tl_decode::deserialize_constructor(py, data).unwrap_or_else(|_| raw()),
        };
        let qr = cid == 0x564fe691
            || (data.len() < 65536 && data.windows(4).any(|w| w == [0x91, 0xe6, 0x4f, 0x56]));
        list.append((event.id, event.seq, event.request, cid, qr, value))?;
    }
    Ok(())
}

fn decode(
    py: Python<'_>,
    packet: &[u8],
    auth: &[u8],
    key_id: &[u8],
    session: &[u8],
    file_ids: &Bound<'_, PyAny>,
) -> PyResult<PyObject> {
    let list = PyList::empty(py);
    decode_into(py, packet, auth, key_id, session, file_ids, &list)?;
    Ok(list.into_any().unbind())
}

type AuthResult = (Zeroizing<[u8; 256]>, [u8; 8], u64);
type AuthSlot = Arc<std::sync::Mutex<Option<std::io::Result<AuthResult>>>>;

#[pyclass(module = "goygram.ext")]
struct _Exchange {
    _worker: goygram_net::Negotiation,
    result: AuthSlot,
}

#[pymethods]
impl _Exchange {
    fn finish(&self, py: Python<'_>) -> PyResult<(Py<PyBytes>, Py<PyBytes>, u64)> {
        let (key, salt, stamp) = self
            .result
            .lock()
            .unwrap()
            .take()
            .ok_or_else(|| PyValueError::new_err("authorization is not complete"))?
            .map_err(|err| PyConnectionError::new_err(err.to_string()))?;
        Ok((
            PyBytes::new(py, &*key).unbind(),
            PyBytes::new(py, &salt).unbind(),
            stamp,
        ))
    }
}

#[pymethods]
impl _MTConnection {
    fn authorize(
        &self,
        keys: std::collections::HashMap<i64, Vec<u8>>,
        dc: i16,
        schedule: PyObject,
        notify: PyObject,
    ) -> PyResult<_Exchange> {
        use crate::auth_exchange::{Exchange, Step};
        use std::{io, ops::ControlFlow};
        let keys = Arc::new(keys);
        let result = AuthSlot::default();
        let target = result.clone();
        let worker = self.link.negotiate(
            move || {
                let state = Exchange::new(keys.clone(), dc).map_err(io::Error::other)?;
                let first = state.first();
                Ok((state, first))
            },
            |exchange, packet| {
                if packet.len() == 4 {
                    let code = i32::from_le_bytes(packet.try_into().unwrap());
                    return Err(io::Error::other(format!(
                        "MTProto authorization transport error {code} during {}",
                        exchange.phase()
                    )));
                }
                match exchange.advance(&packet).map_err(io::Error::other)? {
                    Step::Send(body) => Ok(ControlFlow::Continue(body)),
                    Step::Done(key, salt, time) => Ok(ControlFlow::Break((key, salt, time))),
                }
            },
            move |outcome| {
                *target.lock().unwrap() = Some(outcome);
                Python::with_gil(|py| {
                    let _ = schedule.call1(py, (notify,));
                });
            },
        );
        Ok(_Exchange {
            _worker: worker,
            result,
        })
    }
    fn route(&self) -> Option<(usize, f64)> {
        self.link.route().map(|(index, rtt)| (index, rtt.as_secs_f64()))
    }
    #[new]
    #[pyo3(signature=(targets,dc,config=None))]
    fn new(targets: Vec<(String, u16)>, dc: i16, config: Option<ProxyArgs>) -> PyResult<Self> {
        let via = config.map(|cfg| proxy(cfg, dc)).transpose()?;
        let routes = targets
            .into_iter()
            .map(|(host, port)| Route {
                host,
                port,
                proxy: via.clone(),
            })
            .collect();
        Ok(Self {
            link: Link::start(routes)?,
            #[cfg(target_os = "linux")]
            signal: Default::default(),
            #[cfg(target_os = "linux")]
            direct_rx: std::sync::Mutex::new(None),
        })
    }
    fn observe_ping(&self, host: &str, port: u16, seconds: f64) {
        if let Ok(duration) = Duration::try_from_secs_f64(seconds) {
            goygram_net::observe(host, port, duration);
        }
    }
    fn reconnect(&self) {
        self.link.reconnect();
    }
    fn close(&self) {
        #[cfg(target_os = "linux")]
        {
            *self.direct_rx.lock().unwrap() = None;
        }
        self.link.close();
    }
    #[cfg(target_os = "linux")]
    fn enable_direct_rx(&self) {
        self.link.enable_direct_rx();
    }
    #[cfg(target_os = "linux")]
    fn poll_direct_fd(&self) -> Option<i32> {
        let mut slot = self.direct_rx.lock().unwrap();
        if let Some(rx) = slot.as_ref() {
            return Some(rx.raw_fd());
        }
        let rx = self.link.take_direct_rx()?;
        let fd = rx.raw_fd();
        *slot = Some(rx);
        Some(fd)
    }
    #[cfg(target_os = "linux")]
    fn release_direct_rx(&self) {
        *self.direct_rx.lock().unwrap() = None;
    }
    #[cfg(target_os = "linux")]
    fn wake_fd(&self) -> PyResult<i32> {
        use std::os::fd::{AsRawFd, FromRawFd};
        if let Some(fd) = self.signal.get() {
            return Ok(fd.as_raw_fd());
        }
        let raw = unsafe { libc::eventfd(0, libc::EFD_CLOEXEC | libc::EFD_NONBLOCK) };
        if raw < 0 {
            return Err(std::io::Error::last_os_error().into());
        }
        let fd = Arc::new(unsafe { File::from_raw_fd(raw) });
        Ok(self.signal.get_or_init(|| fd).as_raw_fd())
    }
    #[cfg(target_os = "linux")]
    fn arm_fd(&self) -> PyResult<bool> {
        let signal = self
            .signal
            .get()
            .ok_or_else(|| PyValueError::new_err("wake fd not initialized"))?
            .clone();
        self.link
            .wait(
                0,
                Box::new(move || {
                    let _ = (&*signal).write_all(&1u64.to_ne_bytes());
                }),
            )
            .map_err(|e| PyConnectionError::new_err(e.to_string()))
    }
    fn arm(&self, size: usize, schedule: PyObject, notify: PyObject) -> PyResult<bool> {
        self.link
            .wait(
                size,
                Box::new(move || {
                    Python::with_gil(|py| {
                        let _ = schedule.call1(py, (notify,));
                    });
                }),
            )
            .map_err(|e| PyConnectionError::new_err(e.to_string()))
    }
    fn receive(
        &self,
        py: Python<'_>,
        auth: &[u8],
        key_id: &[u8],
        session: &[u8],
        file_ids: &Bound<'_, PyAny>,
    ) -> PyResult<Option<(&'static str, PyObject)>> {
        let Some(event) = self.link.receive() else {
            return Ok(None);
        };
        let value = match event {
            Event::Ready(index, duration) => {
                ("ready", (index, duration.as_secs_f64()).into_py_any(py)?)
            }
            Event::Lost(serial) => ("lost", serial.into_py_any(py)?),
            Event::Failed(e) => return Err(PyConnectionError::new_err(e.to_string())),
            Event::Packet(data) if auth.is_empty() => {
                ("handshake", PyBytes::new(py, &data).into_any().unbind())
            }
            Event::Packet(data) if data.len() == 4 => (
                "error",
                i32::from_le_bytes(data.try_into().unwrap()).into_py_any(py)?,
            ),
            Event::Packet(data) => match decode(py, &data, auth, key_id, session, file_ids) {
                Ok(events) => ("messages", events),
                Err(_) => ("rejected", py.None()),
            },
        };
        Ok(Some(value))
    }
    fn receive_batch(
        &self,
        py: Python<'_>,
        auth: &[u8],
        key_id: &[u8],
        session: &[u8],
        file_ids: &Bound<'_, PyAny>,
    ) -> PyResult<Option<(&'static str, PyObject)>> {
        let mut events = Vec::new();
        self.link.receive_batch(128, &mut events);
        if events.is_empty() {
            #[cfg(target_os = "linux")]
            if !auth.is_empty() {
                let mut slot = self.direct_rx.lock().unwrap();
                if slot.is_none() {
                    if let Some(rx) = self.link.take_direct_rx() {
                        *slot = Some(rx);
                    }
                }
                if let Some(rx) = slot.as_mut() {
                    let list = PyList::empty(py);
                    let mut rejected = 0usize;
                    let mut err_code = None;
                    let (count, dead) = rx.read_frames(128, |frame| -> PyResult<bool> {
                        if frame.len() == 4 {
                            err_code = Some(i32::from_le_bytes(frame.try_into().unwrap()));
                            return Ok(false);
                        }
                        if decode_into(py, frame, auth, key_id, session, file_ids, &list).is_err() {
                            rejected += 1;
                        }
                        Ok(true)
                    })?;
                    drop(slot);
                    if let Some(code) = err_code {
                        return Ok(Some(("error", code.into_py_any(py)?)));
                    }
                    if count > 0 {
                        if list.is_empty() && rejected > 0 {
                            return Ok(Some(("rejected", rejected.into_py_any(py)?)));
                        }
                        return Ok(Some(("messages", (list, rejected).into_py_any(py)?)));
                    }
                    if dead {
                        self.link.reconnect();
                        return Ok(Some(("eof", py.None())));
                    }
                }
            }
            return Ok(None);
        }
        if events.len() == 1 {
            let value = match events.pop().unwrap() {
                Event::Ready(index, duration) => {
                    ("ready", (index, duration.as_secs_f64()).into_py_any(py)?)
                }
                Event::Lost(serial) => ("lost", serial.into_py_any(py)?),
                Event::Failed(e) => return Err(PyConnectionError::new_err(e.to_string())),
                Event::Packet(data) if auth.is_empty() => {
                    ("handshake", PyBytes::new(py, &data).into_any().unbind())
                }
                Event::Packet(data) if data.len() == 4 => (
                    "error",
                    i32::from_le_bytes(data.try_into().unwrap()).into_py_any(py)?,
                ),
                Event::Packet(data) => {
                    let list = PyList::empty(py);
                    match decode_into(py, &data, auth, key_id, session, file_ids, &list) {
                        Ok(()) => ("messages", (list, 0usize).into_py_any(py)?),
                        Err(_) => ("rejected", 1usize.into_py_any(py)?),
                    }
                }
            };
            return Ok(Some(value));
        }
        let list = PyList::empty(py);
        let mut rejected = 0usize;
        for event in events {
            if let Event::Packet(data) = event {
                if decode_into(py, &data, auth, key_id, session, file_ids, &list).is_err() {
                    rejected += 1;
                }
            }
        }
        if list.is_empty() && rejected > 0 {
            return Ok(Some(("rejected", rejected.into_py_any(py)?)));
        }
        Ok(Some(("messages", (list, rejected).into_py_any(py)?)))
    }
    fn submit(&self, frame: &mut _Frame, serial: u64) -> PyResult<usize> {
        let size = frame.data.len();
        if !(8..=1 << 24).contains(&size)
            || u32::from_le_bytes(frame.data[..4].try_into().unwrap()) as usize != size - 4
        {
            return Err(PyValueError::new_err("invalid MTProto packet length"));
        }
        let packet = Packet {
            data: std::mem::take(&mut frame.data),
            serial,
            deadline: Instant::now() + Duration::from_secs(29),
        };
        if let Err(packet) = self.link.submit(packet) {
            frame.data = packet.data;
            return Ok(size);
        }
        Ok(0)
    }
    fn frame(&self, data: &[u8]) -> _Frame {
        _Frame {
            data: data.to_vec(),
        }
    }
    #[allow(clippy::too_many_arguments)]
    fn rpc(
        &self,
        py: Python<'_>,
        auth: &[u8],
        key_id: &[u8],
        salt: &[u8],
        session: &[u8],
        msg_id: i64,
        seq: i32,
        method: &str,
        args: &Bound<'_, PyDict>,
        init: &[u8],
    ) -> PyResult<_Frame> {
        build_rpc_frame(py, auth, key_id, salt, session, msg_id, seq, method, args, init)
    }

    #[allow(clippy::too_many_arguments)]
    fn submit_rpc(
        &self,
        py: Python<'_>,
        auth: &[u8],
        key_id: &[u8],
        salt: &[u8],
        session: &[u8],
        msg_id: i64,
        seq: i32,
        method: &str,
        args: &Bound<'_, PyDict>,
        init: &[u8],
        serial: u64,
    ) -> PyResult<Option<_Frame>> {
        let frame =
            build_rpc_frame(py, auth, key_id, salt, session, msg_id, seq, method, args, init)?;
        let packet = Packet {
            data: frame.data,
            serial,
            deadline: Instant::now() + Duration::from_secs(29),
        };
        if let Err(packet) = self.link.submit(packet) {
            return Ok(Some(_Frame { data: packet.data }));
        }
        Ok(None)
    }

    #[allow(clippy::too_many_arguments)]
    fn container(
        &self,
        py: Python<'_>,
        auth: &[u8],
        key_id: &[u8],
        salt: &[u8],
        session: &[u8],
        msg_id: i64,
        start: i32,
        calls: Vec<(i64, String, Bound<'_, PyDict>)>,
        init: &[u8],
    ) -> PyResult<_Frame> {
        if !(1..=1024).contains(&calls.len()) || start < 0 || start > i32::MAX / 2 - 1024 {
            return Err(PyValueError::new_err("invalid MTProto container"));
        }
        let count = calls.len() as i32;
        let mut body = 0x73f1f8dcu32.to_le_bytes().to_vec();
        body.extend(count.to_le_bytes());
        for (i, (id, method, fields)) in calls.into_iter().enumerate() {
            let prefix = if i == 0 { init } else { &[] };
            let encoded = tl_encode::encode_rpc_method(&method, &fields)?;
            let length = prefix.len() + encoded.len();
            if length % 4 != 0 || body.len() + 16 + length > 1 << 24 {
                return Err(PyValueError::new_err("invalid MTProto container size"));
            }
            body.extend(id.to_le_bytes());
            body.extend(((start + i as i32) * 2 + 1).to_le_bytes());
            body.extend((length as i32).to_le_bytes());
            body.extend(prefix);
            body.extend(encoded);
        }
        seal_frame(
            py,
            auth,
            key_id,
            salt,
            session,
            msg_id,
            (start + count) * 2,
            &body,
            &[],
        )
    }
}

#[allow(clippy::too_many_arguments)]
fn build_rpc_frame(
    py: Python<'_>,
    auth: &[u8],
    key_id: &[u8],
    salt: &[u8],
    session: &[u8],
    msg_id: i64,
    seq: i32,
    method: &str,
    args: &Bound<'_, PyDict>,
    init: &[u8],
) -> PyResult<_Frame> {
    let mut body = init.to_vec();
    let mut payload = None;
    if method == "msgs_ack" {
        let ids = args
            .get_item("msg_ids")?
            .ok_or_else(|| PyValueError::new_err("missing acknowledgement ids"))?
            .extract::<Vec<i64>>()?;
        if ids.len() > 8192 {
            return Err(PyValueError::new_err("too many acknowledgements"));
        }
        body.reserve(12 + ids.len() * 8);
        body.extend(0x62d6b459u32.to_le_bytes());
        body.extend(0x1cb5c415u32.to_le_bytes());
        body.extend((ids.len() as u32).to_le_bytes());
        for id in ids {
            body.extend(id.to_le_bytes());
        }
    } else if method == "ping" {
        let id = args
            .get_item("ping_id")?
            .ok_or_else(|| PyValueError::new_err("missing ping id"))?
            .extract::<i64>()?;
        body.extend(0x7abe77ecu32.to_le_bytes());
        body.extend(id.to_le_bytes());
    } else if matches!(method, "upload.saveBigFilePart" | "upload.saveFilePart")
        && args
            .get_item("bytes")?
            .is_some_and(|v| v.is_instance_of::<_FileBlock>())
    {
        let fields = args.copy()?;
        let block = fields.get_item("bytes")?.unwrap();
        let block = block.extract::<PyRef<'_, _FileBlock>>()?;
        fields.set_item("bytes", PyBytes::new(py, &[]))?;
        let encoded = tl_encode::encode_rpc_method(method, &fields)?;
        let offset = if method == "upload.saveBigFilePart" {
            20
        } else {
            16
        };
        if encoded.len() != offset + 4 || encoded[offset..] != [0; 4] {
            return Err(PyValueError::new_err("unexpected upload layout"));
        }
        let chunk = block.data.bytes();
        body.reserve(offset + 4);
        body.extend_from_slice(&encoded[..offset]);
        if chunk.len() < 254 {
            body.push(chunk.len() as u8);
        } else {
            body.push(254);
            body.extend_from_slice(&(chunk.len() as u32).to_le_bytes()[..3]);
        }
        payload = Some(block.data.clone());
    } else {
        let encoded = tl_encode::encode_rpc_method(method, args)?;
        if body.is_empty() {
            body = encoded;
        } else {
            body.extend(encoded);
        }
    }
    seal_frame(
        py,
        auth,
        key_id,
        salt,
        session,
        msg_id,
        seq,
        &body,
        payload.as_ref().map_or(&[][..], Payload::bytes),
    )
}

#[allow(clippy::too_many_arguments)]
fn seal_frame(
    py: Python<'_>,
    auth: &[u8],
    key_id: &[u8],
    salt: &[u8],
    session: &[u8],
    msg_id: i64,
    seq: i32,
    body: &[u8],
    chunk: &[u8],
) -> PyResult<_Frame> {
    let mut padding = [0; 27];
    let length = body.len() + chunk.len();
    let aligned = length.next_multiple_of(4);
    let parts = [body, chunk, &[0; 3][..aligned - length]];
    let n = 12 + (16 - (44 + aligned) % 16) % 16;
    getrandom::fill(&mut padding[..n])
        .map_err(|_| PyValueError::new_err("random padding unavailable"))?;
    let data = bulk_crypto(py, aligned, || {
        mtproto_packet::seal_into(
            auth,
            key_id,
            salt,
            session,
            msg_id,
            seq,
            &parts,
            &padding[..n],
            |size, prefix, cipher| {
                let mut data = Vec::with_capacity(size + prefix.len());
                data.extend_from_slice(prefix);
                cipher.write(&mut data.spare_capacity_mut()[..size]);
                unsafe {
                    data.set_len(size + prefix.len());
                }
                Ok(data)
            },
        )
    })?;
    Ok(_Frame { data })
}

#[pyfunction]
fn probe_dc(py: Python<'_>, host: String, port: u16, seconds: f64) -> PyResult<bool> {
    use std::net::{TcpStream, ToSocketAddrs};
    let timeout = Duration::try_from_secs_f64(seconds)
        .map_err(|_| PyValueError::new_err("invalid DC timeout"))?;
    Ok(py.allow_threads(move || {
        let start = Instant::now();
        (host.as_str(), port)
            .to_socket_addrs()
            .is_ok_and(|mut addresses| {
                addresses.any(|addr| {
                    TcpStream::connect_timeout(&addr, timeout.saturating_sub(start.elapsed()))
                        .is_ok()
                })
            })
    }))
}

pub fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(probe_dc, module)?)?;
    module.add_class::<_MTConnection>()?;
    module.add_class::<_DiskFile>()?;
    module.add_class::<_FileBlock>()?;
    Ok(())
}
