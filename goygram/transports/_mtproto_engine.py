from __future__ import annotations

import asyncio
import os
import time
from typing import Any, cast

from goygram.dc_fetcher import get_dynamic_dc_config
from goygram.errors import ConnectionClosedError
from goygram.transports._mtproto_proxy import ProxyCfg, proxy_destination


def routes(host: str, port: int, proxy: ProxyCfg | None, preferred: int | None) -> tuple[list[tuple[str, int]], int]:
    endpoints = get_dynamic_dc_config()
    match = next((ep for group in endpoints.values() for ep in group if ep.host == host and ep.port == port), None)
    dc = match.dc_id if match else preferred or 0
    if proxy is not None:
        if proxy.scheme in {"mtproxy", "ws", "wss"}:
            return [(host, port)], dc
        host = proxy_destination(host, port)[0].strip("[]")
    targets = [(host, port)]
    if match:
        targets.extend((ep.host, ep.port) for ep in endpoints[dc] if ep.host != host)
        targets.extend((host, alternate) for alternate in (80, 5222) if alternate != port)
    return targets, dc


class NativeStream:
    def __init__(self, factory: Any, host: str, port: int, proxy: ProxyCfg | None, dc: int | None) -> None:
        self.targets, target_dc = routes(host, port, proxy, dc)
        config = (proxy.scheme, proxy.host, proxy.port, proxy.user, proxy.pwd) if proxy else None
        self.direct = proxy is None
        self.dc = target_dc
        self.link = factory(self.targets, target_dc, config)
        self.loop = asyncio.get_running_loop()
        self.readable = asyncio.Event()
        self.writable = asyncio.Event()
        self.lock = asyncio.Lock()
        self.closed = False
        self.serial = 0
        self.inflight: dict[int, tuple[int, float]] = {}
        self.files: set[int] = set()
        self.route = self.targets[0]
        self.connect_time = 0.0
        self.rtt = 0.0
        self.last_activity = time.monotonic()
        self.wake_fd: int | None = None
        self._sock_fd: int | None = None
        self._sock_watched = False
        self._waiting_read = False
        self._direct_rx = hasattr(cast(type[object], type(self.link)), "enable_direct_rx")
        self._direct_enabled = False
        wake_fd = getattr(cast(type[object], type(self.link)), "wake_fd", None)
        if wake_fd is not None:
            try:
                fd = int(self.link.wake_fd())
                self.loop.add_reader(fd, self._ready, fd, self.readable)
                self.wake_fd = fd
            except (OSError, NotImplementedError):
                pass

    @staticmethod
    def _ready(fd: int, event: asyncio.Event) -> None:
        try:
            os.read(fd, 8)
        except BlockingIOError:
            pass
        event.set()

    def _sock_ready(self) -> None:
        if self._waiting_read:
            self.readable.set()
        elif self._sock_fd is not None and self._sock_watched and not self.loop.is_closed():
            self.loop.remove_reader(self._sock_fd)
            self._sock_watched = False

    def _attach_sock(self) -> bool:
        if not self._direct_enabled or self.closed or self.loop.is_closed():
            return False
        fd = self.link.poll_direct_fd()
        if fd is None:
            return False
        if self._sock_fd is not None and self._sock_fd != fd:
            self._detach_sock()
        is_new = self._sock_fd != fd
        self._sock_fd = fd
        if not self._sock_watched:
            self.loop.add_reader(fd, self._sock_ready)
            self._sock_watched = True
        return is_new

    def _detach_sock(self) -> None:
        if self._sock_fd is not None:
            if self._sock_watched and not self.loop.is_closed():
                self.loop.remove_reader(self._sock_fd)
            self._sock_fd = None
            self._sock_watched = False
        if self._direct_enabled:
            self.link.release_direct_rx()

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self._detach_sock()
            if self.wake_fd is not None and not self.loop.is_closed():
                self.loop.remove_reader(self.wake_fd)
                self.wake_fd = None
            self.link.close()
            self.readable.set()
            self.writable.set()

    async def wait_closed(self) -> None:
        self.close()

    async def wait(self, size: int) -> None:
        event = self.writable if size else self.readable
        event.clear()
        if not size and self.wake_fd is not None:
            if (
                self._direct_enabled
                and self._sock_fd is not None
                and not self._sock_watched
                and not self.loop.is_closed()
            ):
                self.loop.add_reader(self._sock_fd, self._sock_ready)
                self._sock_watched = True
            if self.link.arm_fd():
                self._waiting_read = True
                try:
                    await event.wait()
                finally:
                    self._waiting_read = False
        elif self.link.arm(size, self.loop.call_soon_threadsafe, event.set):
            await event.wait()

    async def receive(self, key: bytes = b"", key_id: bytes = b"", session: bytes = b"") -> tuple[str, Any]:
        while not self.closed:
            result: tuple[str, Any] | None = self.link.receive(key, key_id, session, self.files)
            if result is None:
                await self.wait(0)
                continue
            kind, data = result
            if kind in {"ready", "messages", "handshake"}:
                self.last_activity = time.monotonic()
            if kind == "ready":
                index, self.connect_time = data
                self.route = self.targets[int(index)]
            return result
        raise ConnectionError("MTProto socket closed")

    async def receive_batch(self, key: bytes = b"", key_id: bytes = b"", session: bytes = b"") -> tuple[str, Any]:
        if self._direct_rx and not self._direct_enabled:
            self._direct_enabled = True
            self.link.enable_direct_rx()
        while not self.closed:
            result: tuple[str, Any] | None = self.link.receive_batch(key, key_id, session, self.files)
            if result is None:
                if self._attach_sock():
                    continue
                await self.wait(0)
                continue
            kind, data = result
            if kind == "eof":
                self._detach_sock()
                continue
            if kind == "lost":
                self._detach_sock()
            if kind in {"ready", "messages", "handshake"}:
                self.last_activity = time.monotonic()
            if kind == "ready":
                index, self.connect_time = data
                self.route = self.targets[int(index)]
                self._attach_sock()
            return result
        raise ConnectionError("MTProto socket closed")

    def sync_route(self) -> None:
        info = self.link.route()
        if info is not None:
            index, self.connect_time = info
            self.route = self.targets[int(index)]

    async def start(self) -> None:
        try:
            kind, _ = await self.receive()
            if kind != "ready":
                raise ConnectionError("MTProto connection not ready")
        except BaseException:
            self.close()
            raise

    def _track_submitted(self, serial: int, ids: tuple[int, ...], disk: bool) -> None:
        if ids:
            stamp = time.monotonic()
            inflight = self.inflight
            for msg_id in ids:
                inflight[msg_id] = serial, stamp
                if disk:
                    self.files.add(msg_id)

    def try_submit_rpc(
        self,
        auth: bytes,
        key_id: bytes,
        salt: bytes,
        session: bytes,
        msg_id: int,
        seq: int,
        method: str,
        fields: dict[str, Any],
        init: bytes,
        track_id: int | None,
        disk: bool,
    ) -> tuple[Any, int] | None:
        if self.closed:
            raise ConnectionClosedError("MTProto connection closed")
        self.serial += 1
        serial = self.serial
        frame = self.link.submit_rpc(auth, key_id, salt, session, msg_id, seq, method, fields, init, serial)
        if frame is None:
            if track_id is not None:
                self.inflight[track_id] = serial, time.monotonic()
                if disk:
                    self.files.add(track_id)
            return None
        return frame, serial

    async def enqueue_pending(self, frame: Any, serial: int, ids: tuple[int, ...] = (), disk: bool = False) -> None:
        async with self.lock:
            while not self.closed:
                size = self.link.submit(frame, serial)
                if not size:
                    self._track_submitted(serial, ids, disk)
                    return
                await self.wait(size)
            raise ConnectionClosedError("MTProto connection closed")

    async def enqueue(self, frame: Any, ids: tuple[int, ...] = (), disk: bool = False) -> None:
        async with self.lock:
            self.serial += 1
            serial = self.serial
            while not self.closed:
                size = self.link.submit(frame, serial)
                if not size:
                    self._track_submitted(serial, ids, disk)
                    return
                await self.wait(size)
            raise ConnectionClosedError("MTProto connection closed")

    def forget(self, msg_id: int, *, completed: bool = False, ping: bool = False) -> None:
        self.files.discard(msg_id)
        entry = self.inflight.pop(msg_id, None)
        if entry and completed:
            elapsed = time.monotonic() - entry[1]
            if ping and self.direct:
                self.link.observe_ping(*self.route, elapsed)
            self.rtt = self.rtt * 0.875 + elapsed * 0.125 if self.rtt else elapsed

    def timed_out(self, msg_id: int) -> None:
        entry = self.inflight.get(msg_id)
        if entry and entry[1] >= self.last_activity and not self.closed:
            self.last_activity = time.monotonic()
            self.link.reconnect()

    def lost(self, serial: int) -> list[int]:
        uncertain = [mid for mid, (index, _) in self.inflight.items() if index <= serial]
        for msg_id in uncertain:
            self.forget(msg_id)
        return uncertain
