from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import time
from collections.abc import AsyncIterator
from typing import Any, TypeGuard

from goygram import ext


def _is_obj(x: object) -> TypeGuard[dict[str, Any]]:
    return isinstance(x, dict)


def _is_list(x: object) -> TypeGuard[list[Any]]:
    return isinstance(x, list)


_CALL_PROTOCOL: dict[str, Any] = {
    "_": "phoneCallProtocol",
    "udp_p2p": True,
    "udp_reflector": True,
    "min_layer": 92,
    "max_layer": 92,
    "library_versions": ["11.0.0", "10.0.0", "9.0.0", "8.0.0"],
}

_DISCARD_REASONS: dict[str, str] = {
    "missed": "phoneCallDiscardReasonMissed",
    "disconnect": "phoneCallDiscardReasonDisconnect",
    "hangup": "phoneCallDiscardReasonHangup",
    "busy": "phoneCallDiscardReasonBusy",
}


def _rand_i32() -> int:
    return int.from_bytes(os.urandom(4), "little", signed=True) & 0x7FFF_FFFF or 1


def _rand_ssrc() -> int:
    return int.from_bytes(os.urandom(4), "big", signed=False) or 1


def _rand_token(nbytes: int) -> str:
    return secrets.token_hex(nbytes)


def _extract_result(raw: Any) -> dict[str, Any]:
    if _is_obj(raw):
        inner = raw.get("result")
        if _is_obj(inner):
            return inner
        return raw
    return {}


def _decode_peer(encoded: bytes) -> dict[str, Any]:
    peer = ext.deserialize_constructor(encoded)
    if not _is_obj(peer):
        raise ValueError("invalid resolved peer")
    return peer


def _as_input_user(peer: dict[str, Any]) -> dict[str, Any]:
    ctor = peer.get("_")
    if ctor == "inputPeerUser":
        return {"_": "inputUser", "user_id": int(peer["user_id"]), "access_hash": int(peer.get("access_hash", 0))}
    if ctor == "inputPeerSelf":
        return {"_": "inputUserSelf"}
    if ctor == "inputUser":
        return peer
    raise ValueError("phone calls require a user peer")


def _extract_group_call_ref(obj: Any) -> tuple[int, int] | None:
    if not _is_obj(obj):
        return None
    ctor = obj.get("_")
    if ctor in ("inputGroupCall", "groupCall"):
        cid = obj.get("id")
        ah = obj.get("access_hash")
        if isinstance(cid, int) and isinstance(ah, int):
            return cid, ah
    for key in ("call", "full_chat", "result"):
        sub = obj.get(key)
        found = _extract_group_call_ref(sub)
        if found is not None:
            return found
    updates = obj.get("updates")
    if _is_list(updates):
        for item in updates:
            found = _extract_group_call_ref(item)
            if found is not None:
                return found
    return None


def _build_group_call_join_params(
    ufrag: str,
    pwd: str,
    fingerprint: str,
    audio_ssrc: int,
    video_ssrc: int,
    *,
    video: bool,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ufrag": ufrag,
        "pwd": pwd,
        "fingerprints": [
            {
                "hash": "sha-256",
                "setup": "active",
                "fingerprint": fingerprint,
            }
        ],
        "ssrc": audio_ssrc,
    }
    if video:
        payload["ssrc-groups"] = [{"semantics": "FID", "sources": [video_ssrc, video_ssrc + 1]}]
    return {"_": "dataJSON", "data": json.dumps(payload, separators=(",", ":"))}


def _apply_transport_json(session: ext._CallSession, raw_json: str) -> None:
    try:
        data = json.loads(raw_json)
    except (TypeError, ValueError):
        return
    if not _is_obj(data):
        return
    transport = data.get("transport") if isinstance(data.get("transport"), dict) else data
    if not _is_obj(transport):
        return
    ufrag = transport.get("ufrag")
    pwd = transport.get("pwd")
    if isinstance(ufrag, str) and isinstance(pwd, str):
        session.set_remote_ice(ufrag, pwd)
    candidates = transport.get("candidates")
    if _is_list(candidates):
        for cand in candidates:
            if not _is_obj(cand):
                continue
            ip = cand.get("ip")
            port = cand.get("port")
            proto = str(cand.get("protocol", "udp")).lower()
            if proto == "udp" and isinstance(ip, str) and port is not None:
                try:
                    session.set_remote(ip, int(port))
                    break
                except (TypeError, ValueError):
                    continue


class _MediaSessionBase:
    def __init__(self, session: ext._CallSession) -> None:
        self.session = session
        self._rx_queue: asyncio.Queue[tuple[str, int, int, bytes]] = asyncio.Queue(maxsize=512)
        self._ready_ev = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._fd: int | None = None
        self._closed = False
        self._audio_ts = 0
        self._video_ts = 0

    def start_io(self) -> None:
        if self._closed or self._fd is not None:
            return
        loop = asyncio.get_running_loop()
        fd = self.session.fd()
        self._loop = loop
        if fd >= 0:
            self._fd = fd
            loop.add_reader(fd, self._on_readable)

    def _on_readable(self) -> None:
        if self._closed:
            return
        try:
            frames = self.session.poll()
        except Exception:
            return
        if self.session.is_ready():
            self._ready_ev.set()
        for item in frames:
            if self._rx_queue.full():
                try:
                    self._rx_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                self._rx_queue.put_nowait(item)
            except asyncio.QueueFull:
                pass

    async def wait_ready(self, timeout: float = 15.0) -> None:
        if self.session.is_ready():
            self._ready_ev.set()
            return
        self.start_io()
        deadline = time.monotonic() + timeout
        delay = 0.05
        while not self._closed:
            self._on_readable()
            if self.session.is_ready():
                self._ready_ev.set()
                return
            try:
                self.session.start_handshake()
            except Exception:
                pass
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("DTLS/SRTP handshake timed out")
            try:
                await asyncio.wait_for(self._ready_ev.wait(), timeout=min(delay, remaining))
                return
            except TimeoutError:
                delay = min(delay * 1.5, 0.5)
        raise RuntimeError("call session closed")

    def send_opus(self, frame: bytes, timestamp: int | None = None, *, marker: bool = False) -> int:
        ts = self._audio_ts if timestamp is None else timestamp
        seq = self.session.send_opus(frame, ts, marker=marker)
        self._audio_ts = (ts + 960) & 0xFFFF_FFFF
        return seq

    def send_h264(self, annex_b: bytes, timestamp: int | None = None) -> int:
        ts = self._video_ts if timestamp is None else timestamp
        count = self.session.send_h264(annex_b, ts)
        self._video_ts = (ts + 3000) & 0xFFFF_FFFF
        return count

    def send_vp8(self, frame: bytes, timestamp: int | None = None) -> int:
        ts = self._video_ts if timestamp is None else timestamp
        count = self.session.send_vp8(frame, ts)
        self._video_ts = (ts + 3000) & 0xFFFF_FFFF
        return count

    def send_vp9(self, frame: bytes, timestamp: int | None = None) -> int:
        ts = self._video_ts if timestamp is None else timestamp
        count = self.session.send_vp9(frame, ts)
        self._video_ts = (ts + 3000) & 0xFFFF_FFFF
        return count

    async def play_ogg_opus(
        self,
        source: str | os.PathLike[str] | bytes,
        *,
        frame_ms: int = 20,
        realtime: bool = True,
    ) -> int:
        reader = (
            ext._OggOpusReader.from_bytes(source)
            if isinstance(source, (bytes, bytearray))
            else ext._OggOpusReader.open(os.fspath(source))
        )
        sent = 0
        step_s = frame_ms / 1000.0
        step_ts = int(48 * frame_ms)
        t0 = time.monotonic()
        while not self._closed:
            pkt = reader.next_packet()
            if pkt is None:
                break
            ts = self._audio_ts
            self.session.send_opus(pkt, ts, marker=(sent == 0))
            self._audio_ts = (ts + step_ts) & 0xFFFF_FFFF
            sent += 1
            if realtime:
                target = t0 + sent * step_s
                wait = target - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
        return sent

    async def play_ivf(
        self,
        source: str | os.PathLike[str] | bytes,
        *,
        fps: float = 30.0,
        realtime: bool = True,
    ) -> int:
        reader = (
            ext._IvfReader.from_bytes(source)
            if isinstance(source, (bytes, bytearray))
            else ext._IvfReader.open(os.fspath(source))
        )
        codec = reader.codec().upper()
        use_vp9 = codec.startswith("VP9")
        sent = 0
        step_s = 1.0 / max(fps, 1.0)
        step_ts = int(90000.0 / max(fps, 1.0))
        t0 = time.monotonic()
        while not self._closed:
            item = reader.next_frame()
            if item is None:
                break
            _, frame = item
            ts = self._video_ts
            if use_vp9:
                self.session.send_vp9(frame, ts)
            else:
                self.session.send_vp8(frame, ts)
            self._video_ts = (ts + step_ts) & 0xFFFF_FFFF
            sent += 1
            if realtime:
                target = t0 + sent * step_s
                wait = target - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
        return sent

    async def iter_frames(self) -> AsyncIterator[tuple[str, int, int, bytes]]:
        self.start_io()
        while not self._closed or not self._rx_queue.empty():
            try:
                yield await asyncio.wait_for(self._rx_queue.get(), timeout=0.25)
            except TimeoutError:
                if self._closed:
                    break

    async def iter_audio(self) -> AsyncIterator[tuple[int, int, bytes]]:
        async for codec, ssrc, ts, payload in self.iter_frames():
            if codec == "opus":
                yield ssrc, ts, payload

    async def iter_video(self) -> AsyncIterator[tuple[str, int, int, bytes]]:
        async for codec, ssrc, ts, payload in self.iter_frames():
            if codec in ("h264", "vp8", "vp9"):
                yield codec, ssrc, ts, payload

    def request_keyframe(self, media_ssrc: int) -> None:
        self.session.request_keyframe(media_ssrc)

    def stats(self) -> dict[str, Any]:
        return self.session.stats()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._loop is not None and self._fd is not None:
            try:
                self._loop.remove_reader(self._fd)
            except Exception:
                pass
            self._fd = None
        self.session.close()


class Call(_MediaSessionBase):
    def __init__(
        self,
        manager: CallManager,
        *,
        call_id: int,
        access_hash: int,
        peer_id: int,
        video: bool,
        is_originator: bool,
        state: str,
        session: ext._CallSession,
        local_ufrag: str,
        local_pwd: str,
        secret: bytes | None = None,
        g_a: bytes | None = None,
        g_a_hash: bytes | None = None,
    ) -> None:
        super().__init__(session)
        self._manager = manager
        self.call_id = call_id
        self.access_hash = access_hash
        self.peer_id = peer_id
        self.video = video
        self.is_originator = is_originator
        self.state = state
        self.local_ufrag = local_ufrag
        self.local_pwd = local_pwd
        self.shared_key: bytes | None = None
        self.key_fingerprint: int = 0
        self.emoji_fingerprint: list[str] = []
        self.secret_value = secret
        self.g_a = g_a
        self.g_a_hash = g_a_hash
        self._signaling_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=128)

    def input_peer(self) -> dict[str, Any]:
        return {"_": "inputPhoneCall", "id": self.call_id, "access_hash": self.access_hash}

    async def send_signaling(self, payload: dict[str, Any]) -> None:
        if self.shared_key is None:
            raise RuntimeError("call E2E key not established")
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        enc = ext.call_signaling_encrypt(self.shared_key, self.is_originator, raw)
        await self._manager.mt.call("phone.sendSignalingData", peer=self.input_peer(), data=enc)

    def handle_signaling(self, packet: bytes) -> dict[str, Any] | None:
        if self.shared_key is None:
            return None
        plain = ext.call_signaling_decrypt(self.shared_key, not self.is_originator, packet)
        try:
            data = json.loads(plain.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            data = {"raw": plain}
        if _is_obj(data):
            ufrag = data.get("ufrag")
            pwd = data.get("pwd")
            if isinstance(ufrag, str) and isinstance(pwd, str):
                self.session.set_remote_ice(ufrag, pwd)
            host = data.get("ip")
            port = data.get("port")
            if isinstance(host, str) and port is not None:
                try:
                    self.session.set_remote(host, int(port))
                except (TypeError, ValueError):
                    pass
            if self._signaling_queue.full():
                try:
                    self._signaling_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                self._signaling_queue.put_nowait(data)
            except asyncio.QueueFull:
                pass
            return data
        return None

    async def recv_signaling(self, timeout: float | None = None) -> dict[str, Any]:
        if timeout is None:
            return await self._signaling_queue.get()
        return await asyncio.wait_for(self._signaling_queue.get(), timeout=timeout)

    async def discard(self, *, reason: str = "hangup", duration: int = 0) -> None:
        await self._manager.discard_call(self.call_id, reason=reason, duration=duration)


class GroupCall(_MediaSessionBase):
    def __init__(
        self,
        manager: CallManager,
        *,
        chat_id: int | str,
        call_id: int,
        access_hash: int,
        ssrc: int,
        video_ssrc: int,
        session: ext._CallSession,
    ) -> None:
        super().__init__(session)
        self._manager = manager
        self.chat_id = chat_id
        self.call_id = call_id
        self.access_hash = access_hash
        self.ssrc = ssrc
        self.video_ssrc = video_ssrc
        self.participants: dict[int, dict[str, Any]] = {}
        self.e2e_epoch: int = 0

    def input_call(self) -> dict[str, Any]:
        return {"_": "inputGroupCall", "id": self.call_id, "access_hash": self.access_hash}

    def enable_e2e(self, group_secret: bytes) -> None:
        self.session.enable_conference_e2e(group_secret)
        self.e2e_epoch = 0

    def apply_chain_block(self, sub_chain_id: int, block_bytes: bytes) -> int:
        epoch = self.session.apply_chain_block(sub_chain_id, block_bytes)
        self.e2e_epoch = epoch
        return epoch

    async def join_presentation(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        ufrag = _rand_token(4)
        pwd = _rand_token(12)
        join_params = params or _build_group_call_join_params(
            ufrag,
            pwd,
            self.session.local_fingerprint(),
            self.ssrc,
            self.video_ssrc,
            video=True,
        )
        raw = await self._manager.mt.call(
            "phone.joinGroupCallPresentation",
            call=self.input_call(),
            params=join_params,
        )
        return _extract_result(raw)

    async def leave_presentation(self) -> dict[str, Any]:
        raw = await self._manager.mt.call("phone.leaveGroupCallPresentation", call=self.input_call())
        return _extract_result(raw)

    async def leave(self) -> None:
        await self._manager.leave_group_call(self.chat_id)

    async def discard(self) -> None:
        await self._manager.discard_group_call(self.chat_id)


class RtmpStream:
    def __init__(self, publisher: ext._RtmpPublisher, *, url: str, stream_key: str) -> None:
        self._publisher = publisher
        self.url = url
        self.stream_key = stream_key
        self._closed = False

    @classmethod
    async def connect(cls, url: str, stream_key: str) -> RtmpStream:
        pub = await asyncio.to_thread(ext._RtmpPublisher.connect, url, stream_key)
        return cls(pub, url=url, stream_key=stream_key)

    async def send_metadata(
        self,
        width: int = 1280,
        height: int = 720,
        fps: float = 30.0,
        audio_rate: int = 48000,
    ) -> None:
        await asyncio.to_thread(self._publisher.send_metadata, width, height, fps, audio_rate)

    async def send_h264_config(self, sps: bytes, pps: bytes) -> None:
        await asyncio.to_thread(self._publisher.send_h264_config, sps, pps)

    async def send_h264_frame(self, timestamp_ms: int, keyframe: bool, annex_b: bytes) -> None:
        await asyncio.to_thread(self._publisher.send_h264_frame, timestamp_ms, keyframe, annex_b)

    async def send_aac_config(self, config: bytes) -> None:
        await asyncio.to_thread(self._publisher.send_aac_config, config)

    async def send_aac_frame(self, timestamp_ms: int, data: bytes) -> None:
        await asyncio.to_thread(self._publisher.send_aac_frame, timestamp_ms, data)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await asyncio.to_thread(self._publisher.close)

    async def __aenter__(self) -> RtmpStream:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()


class CallManager:
    def __init__(self, mt: Any, bus: Any) -> None:
        self.mt = mt
        self.bus = bus
        self._dh_config: tuple[int, bytes, int] | None = None
        self.calls: dict[int, Call] = {}
        self.group_calls: dict[int | str, GroupCall] = {}
        self._group_calls_by_id: dict[int, GroupCall] = {}
        self._tasks: set[asyncio.Task[Any]] = set()

    def _spawn(self, coro: Any) -> None:
        task: asyncio.Task[Any] = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _emit(self, event: dict[str, Any]) -> None:
        if hasattr(self.mt, "emit_update"):
            self.mt.emit_update(event)
        elif hasattr(self.bus, "put"):
            self.bus.put(event)

    async def _ensure_dh_config(self) -> tuple[bytes, int, bytes]:
        version = self._dh_config[0] if self._dh_config is not None else 0
        raw = await self.mt.call("messages.getDhConfig", version=version, random_length=256)
        res = _extract_result(raw)
        ctor = res.get("_")
        if ctor == "messages.dhConfig":
            ver = int(res["version"])
            p = bytes(res["p"])
            g = int(res["g"])
            rnd = bytes(res.get("random", b""))
            self._dh_config = (ver, p, g)
            return p, g, rnd
        if ctor == "messages.dhConfigNotModified" and self._dh_config is not None:
            _, p, g = self._dh_config
            return p, g, bytes(res.get("random", b""))
        raise RuntimeError(f"unexpected DH config response: {ctor!r}")

    async def _resolve_group_call_ref(self, chat_id: int | str) -> tuple[int, int]:
        existing = self.group_calls.get(chat_id)
        if existing is not None:
            return existing.call_id, existing.access_hash
        peer = _decode_peer(await self.mt.resolve_peer(chat_id))
        ctor = peer.get("_")
        if ctor == "inputPeerChannel":
            raw = await self.mt.call(
                "channels.getFullChannel",
                channel={"_": "inputChannel", "channel_id": peer["channel_id"], "access_hash": peer["access_hash"]},
            )
        elif ctor == "inputPeerChat":
            raw = await self.mt.call("messages.getFullChat", chat_id=peer["chat_id"])
        else:
            raise ValueError("group calls require a chat or channel peer")
        ref = _extract_group_call_ref(raw)
        if ref is None:
            raise RuntimeError("no active group call found in chat")
        return ref

    async def start_call(
        self,
        user: int | str | dict[str, Any],
        *,
        video: bool = False,
    ) -> Call:
        p, g, rnd = await self._ensure_dh_config()
        secret, g_a, g_a_hash = ext.call_dh_prepare(p, g, rnd)
        peer = user if _is_obj(user) else _decode_peer(await self.mt.resolve_peer(user))
        input_user = _as_input_user(peer)
        raw = await self.mt.call(
            "phone.requestCall",
            user_id=input_user,
            random_id=_rand_i32(),
            g_a_hash=g_a_hash,
            protocol=_CALL_PROTOCOL,
            video=video,
        )
        res = _extract_result(raw)
        nested = res.get("phone_call")
        phone_call = nested if _is_obj(nested) else res
        call_id = int(phone_call["id"])
        access_hash = int(phone_call.get("access_hash", 0))
        peer_id = int(phone_call.get("participant_id", input_user.get("user_id", 0)))
        ufrag = _rand_token(4)
        pwd = _rand_token(12)
        session = ext._CallSession.new_client(
            local_ufrag=ufrag,
            local_pwd=pwd,
            audio_ssrc=_rand_ssrc(),
            video_ssrc=_rand_ssrc(),
        )
        call = Call(
            self,
            call_id=call_id,
            access_hash=access_hash,
            peer_id=peer_id,
            video=video,
            is_originator=True,
            state="waiting",
            session=session,
            local_ufrag=ufrag,
            local_pwd=pwd,
            secret=secret,
            g_a=g_a,
            g_a_hash=g_a_hash,
        )
        self.calls[call_id] = call
        return call

    async def accept_call(
        self,
        call_id: int,
        *,
        video: bool = False,
    ) -> Call:
        call = self.calls.get(call_id)
        if call is None:
            raise KeyError(f"unknown call_id {call_id}")
        p, g, rnd = await self._ensure_dh_config()
        secret, g_b, _ = ext.call_dh_prepare(p, g, rnd)
        call.secret_value = secret
        call.video = video or call.video
        await self.mt.call(
            "phone.acceptCall",
            peer=call.input_peer(),
            g_b=g_b,
            protocol=_CALL_PROTOCOL,
        )
        call.state = "accepted"
        return call

    async def _confirm_call(self, call: Call, g_b: bytes) -> None:
        if call.secret_value is None or call.g_a is None:
            return
        if self._dh_config is None:
            p, _, _ = await self._ensure_dh_config()
        else:
            p = self._dh_config[1]
        shared_key, fp, emojis = ext.call_dh_confirm(p, g_b, call.secret_value, call.g_a)
        call.shared_key = shared_key
        call.key_fingerprint = fp
        call.emoji_fingerprint = emojis
        raw = await self.mt.call(
            "phone.confirmCall",
            peer=call.input_peer(),
            g_a=call.g_a,
            key_fingerprint=fp,
            protocol=_CALL_PROTOCOL,
        )
        res = _extract_result(raw)
        phone_call = res.get("phone_call")
        if _is_obj(phone_call):
            self._activate_phone_call(call, phone_call)

    def _activate_phone_call(self, call: Call, phone_call: dict[str, Any]) -> None:
        if not call.is_originator and call.shared_key is None:
            g_a = bytes(phone_call.get("g_a_or_b", b""))
            if call.g_a_hash is not None and hashlib.sha256(g_a).digest() != call.g_a_hash:
                raise ValueError("phone call g_a_hash mismatch")
            if call.secret_value is not None and self._dh_config is not None:
                p = self._dh_config[1]
                shared_key, fp, emojis = ext.call_dh_confirm(p, g_a, call.secret_value, g_a)
                expected_fp = int(phone_call.get("key_fingerprint", fp))
                if fp != expected_fp:
                    raise ValueError("phone call key_fingerprint mismatch")
                call.shared_key = shared_key
                call.key_fingerprint = fp
                call.emoji_fingerprint = emojis
        connections = phone_call.get("connections")
        if _is_list(connections):
            for conn in connections:
                if not _is_obj(conn):
                    continue
                ip = conn.get("ip")
                port = conn.get("port")
                if isinstance(ip, str) and port is not None:
                    try:
                        call.session.set_remote(ip, int(port))
                        break
                    except (TypeError, ValueError):
                        continue
        call.state = "active"
        try:
            call.start_io()
            call.session.start_handshake()
        except Exception:
            pass

    async def discard_call(
        self,
        call_id: int,
        *,
        reason: str = "hangup",
        duration: int = 0,
    ) -> None:
        call = self.calls.pop(call_id, None)
        if call is None:
            return
        reason_ctor = _DISCARD_REASONS.get(reason, "phoneCallDiscardReasonHangup")
        try:
            await self.mt.call(
                "phone.discardCall",
                peer=call.input_peer(),
                duration=duration,
                reason={"_": reason_ctor},
                connection_id=0,
                video=call.video,
            )
        finally:
            call.state = "discarded"
            call.close()

    async def create_group_call(
        self,
        chat_id: int | str,
        *,
        title: str | None = None,
        rtmp_stream: bool = False,
    ) -> dict[str, Any]:
        peer = await self.mt.resolve_peer(chat_id)
        args: dict[str, Any] = {
            "peer": peer,
            "random_id": _rand_i32(),
            "rtmp_stream": rtmp_stream,
        }
        if title is not None:
            args["title"] = title
        raw = await self.mt.call("phone.createGroupCall", **args)
        return _extract_result(raw)

    async def join_group_call(
        self,
        chat_id: int | str,
        *,
        mute: bool = False,
        video: bool = False,
        join_as: int | str | None = None,
        invite_hash: str | None = None,
    ) -> GroupCall:
        call_id, access_hash = await self._resolve_group_call_ref(chat_id)
        join_peer = await self.mt.resolve_peer(join_as) if join_as is not None else {"_": "inputPeerSelf"}
        ufrag = _rand_token(4)
        pwd = _rand_token(12)
        audio_ssrc = _rand_ssrc()
        video_ssrc = _rand_ssrc()
        session = ext._CallSession.new_client(
            local_ufrag=ufrag,
            local_pwd=pwd,
            audio_ssrc=audio_ssrc,
            video_ssrc=video_ssrc,
        )
        params = _build_group_call_join_params(
            ufrag,
            pwd,
            session.local_fingerprint(),
            audio_ssrc,
            video_ssrc,
            video=video,
        )
        args: dict[str, Any] = {
            "call": {"_": "inputGroupCall", "id": call_id, "access_hash": access_hash},
            "join_as": join_peer,
            "params": params,
            "muted": mute,
            "video_stopped": not video,
        }
        if invite_hash is not None:
            args["invite_hash"] = invite_hash
        raw = await self.mt.call("phone.joinGroupCall", **args)
        res = _extract_result(raw)
        updates = res.get("updates")
        if _is_list(updates):
            for upd in updates:
                if _is_obj(upd) and upd.get("_") == "updateGroupCallConnection":
                    p_obj = upd.get("params")
                    if _is_obj(p_obj) and isinstance(p_obj.get("data"), str):
                        _apply_transport_json(session, p_obj["data"])
        group_call = GroupCall(
            self,
            chat_id=chat_id,
            call_id=call_id,
            access_hash=access_hash,
            ssrc=audio_ssrc,
            video_ssrc=video_ssrc,
            session=session,
        )
        self.group_calls[chat_id] = group_call
        self._group_calls_by_id[call_id] = group_call
        group_call.start_io()
        try:
            group_call.session.start_handshake()
        except Exception:
            pass
        return group_call

    async def leave_group_call(self, chat_id: int | str) -> None:
        group_call = self.group_calls.pop(chat_id, None)
        if group_call is None:
            return
        self._group_calls_by_id.pop(group_call.call_id, None)
        try:
            await self.mt.call("phone.leaveGroupCall", call=group_call.input_call(), source=group_call.ssrc)
        finally:
            group_call.close()

    async def discard_group_call(self, chat_id: int | str) -> None:
        group_call = self.group_calls.pop(chat_id, None)
        if group_call is not None:
            self._group_calls_by_id.pop(group_call.call_id, None)
            call_ref = group_call.input_call()
            group_call.close()
        else:
            call_id, access_hash = await self._resolve_group_call_ref(chat_id)
            call_ref = {"_": "inputGroupCall", "id": call_id, "access_hash": access_hash}
        await self.mt.call("phone.discardGroupCall", call=call_ref)

    async def start_rtmp_stream(
        self,
        chat_id: int | str,
        *,
        width: int = 1280,
        height: int = 720,
        fps: float = 30.0,
        audio_rate: int = 48000,
    ) -> RtmpStream:
        peer = await self.mt.resolve_peer(chat_id)
        raw = await self.mt.call("phone.getGroupCallStreamRtmpUrl", peer=peer, revoke=False)
        res = _extract_result(raw)
        url = str(res["url"])
        key = str(res["key"])
        stream = await RtmpStream.connect(url, key)
        await stream.send_metadata(width=width, height=height, fps=fps, audio_rate=audio_rate)
        return stream

    async def iter_live_stream(
        self,
        chat_id: int | str,
        *,
        channel: int = 1,
        scale: int = 0,
    ) -> AsyncIterator[tuple[int, bytes]]:
        call_id, access_hash = await self._resolve_group_call_ref(chat_id)
        input_call = {"_": "inputGroupCall", "id": call_id, "access_hash": access_hash}
        raw = await self.mt.call("phone.getGroupCallStreamChannels", call=input_call)
        res = _extract_result(raw)
        channels = res.get("channels")
        if not _is_list(channels) or not channels:
            return
        selected = next((c for c in channels if _is_obj(c) and int(c.get("channel", -1)) == channel), None)
        if selected is None:
            selected = channels[0] if _is_obj(channels[0]) else None
        if selected is None:
            return
        ch_id = int(selected["channel"])
        ch_scale = scale if scale > 0 else int(selected.get("scale", 0))
        ts_ms = int(selected["last_timestamp_ms"])
        step_ms = 1000 >> ch_scale if ch_scale < 10 else 1
        while True:
            loc = {
                "_": "inputGroupCallStream",
                "call": input_call,
                "time_ms": ts_ms,
                "scale": ch_scale,
                "video_channel": ch_id,
                "video_quality": 0,
            }
            part_raw = await self.mt.call("upload.getFile", location=loc, offset=0, limit=524288)
            part = _extract_result(part_raw)
            data = part.get("bytes")
            if not isinstance(data, (bytes, bytearray)) or not data:
                break
            yield ts_ms, bytes(data)
            ts_ms += step_ms

    def handle_update(self, update: dict[str, Any]) -> bool:
        kind = update.get("_")
        if kind == "updatePhoneCall":
            phone_call = update.get("phone_call")
            if not _is_obj(phone_call):
                return True
            pkind = phone_call.get("_")
            call_id = int(phone_call.get("id", 0))
            if pkind == "phoneCallRequested":
                ufrag = _rand_token(4)
                pwd = _rand_token(12)
                session = ext._CallSession.new_server(
                    local_ufrag=ufrag,
                    local_pwd=pwd,
                    audio_ssrc=_rand_ssrc(),
                    video_ssrc=_rand_ssrc(),
                )
                call = Call(
                    self,
                    call_id=call_id,
                    access_hash=int(phone_call.get("access_hash", 0)),
                    peer_id=int(phone_call.get("admin_id", 0)),
                    video=bool(phone_call.get("video", False)),
                    is_originator=False,
                    state="requested",
                    session=session,
                    local_ufrag=ufrag,
                    local_pwd=pwd,
                    g_a_hash=bytes(phone_call.get("g_a_hash", b"")),
                )
                self.calls[call_id] = call
                self._emit(
                    {
                        "type": "call_request",
                        "call_id": call_id,
                        "peer_id": call.peer_id,
                        "video": call.video,
                        "call": call,
                        "raw": update,
                    }
                )
                return True
            call = self.calls.get(call_id)
            if pkind == "phoneCallWaiting" and call is not None:
                call.state = "waiting"
            elif pkind == "phoneCallAccepted" and call is not None:
                call.state = "accepted"
                g_b = bytes(phone_call.get("g_b", b""))
                if call.is_originator and g_b:
                    self._spawn(self._confirm_call(call, g_b))
            elif pkind == "phoneCall" and call is not None:
                self._activate_phone_call(call, phone_call)
            elif pkind == "phoneCallDiscarded":
                if call is not None:
                    call.state = "discarded"
                    call.close()
                    self.calls.pop(call_id, None)
            self._emit(
                {
                    "type": "call_update",
                    "call_id": call_id,
                    "state": pkind,
                    "call": call,
                    "raw": update,
                }
            )
            return True

        if kind == "updatePhoneCallSignalingData":
            call_id = int(update.get("phone_call_id", 0))
            call = self.calls.get(call_id)
            decoded = None
            data = update.get("data")
            if call is not None and isinstance(data, (bytes, bytearray)):
                decoded = call.handle_signaling(bytes(data))
            self._emit(
                {
                    "type": "call_update",
                    "call_id": call_id,
                    "state": "signaling",
                    "call": call,
                    "signaling": decoded,
                    "raw": update,
                }
            )
            return True

        if kind == "updateGroupCall":
            gc_obj = update.get("call")
            gc_id = int(gc_obj.get("id", 0)) if _is_obj(gc_obj) else 0
            gc = self._group_calls_by_id.get(gc_id)
            if _is_obj(gc_obj) and gc_obj.get("_") == "groupCallDiscarded" and gc is not None:
                gc.close()
                self._group_calls_by_id.pop(gc_id, None)
                self.group_calls.pop(gc.chat_id, None)
            self._emit({"type": "group_call_update", "call_id": gc_id, "group_call": gc, "raw": update})
            return True

        if kind == "updateGroupCallParticipants":
            call_ref = update.get("call")
            gc_id = int(call_ref.get("id", 0)) if _is_obj(call_ref) else 0
            gc = self._group_calls_by_id.get(gc_id)
            participants = update.get("participants")
            if gc is not None and _is_list(participants):
                for part in participants:
                    if not _is_obj(part):
                        continue
                    src = int(part.get("source", 0))
                    if part.get("left"):
                        gc.participants.pop(src, None)
                    else:
                        gc.participants[src] = part
            self._emit(
                {
                    "type": "group_call_participant",
                    "call_id": gc_id,
                    "group_call": gc,
                    "participants": participants if _is_list(participants) else [],
                    "raw": update,
                }
            )
            return True

        if kind == "updateGroupCallConnection":
            p_obj = update.get("params")
            if _is_obj(p_obj) and isinstance(p_obj.get("data"), str):
                for gc in self._group_calls_by_id.values():
                    _apply_transport_json(gc.session, p_obj["data"])
            self._emit({"type": "group_call_update", "state": "connection", "raw": update})
            return True

        if kind == "updateGroupCallChainBlocks":
            call_ref = update.get("call")
            gc_id = int(call_ref.get("id", 0)) if _is_obj(call_ref) else 0
            gc = self._group_calls_by_id.get(gc_id)
            sub_chain_id = int(update.get("sub_chain_id", 0))
            blocks = update.get("blocks")
            if gc is not None and _is_list(blocks):
                for blk in blocks:
                    if isinstance(blk, (bytes, bytearray)):
                        try:
                            gc.apply_chain_block(sub_chain_id, bytes(blk))
                        except Exception:
                            pass
            self._emit({"type": "group_call_update", "call_id": gc_id, "group_call": gc, "raw": update})
            return True

        if kind == "updateGroupCallEncryptedMessage":
            call_ref = update.get("call")
            gc_id = int(call_ref.get("id", 0)) if _is_obj(call_ref) else 0
            gc = self._group_calls_by_id.get(gc_id)
            self._emit({"type": "group_call_update", "call_id": gc_id, "group_call": gc, "raw": update})
            return True

        return False

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            self._tasks.clear()
        for call in list(self.calls.values()):
            call.close()
        self.calls.clear()
        for gc in list(self._group_calls_by_id.values()):
            gc.close()
        self._group_calls_by_id.clear()
        self.group_calls.clear()
