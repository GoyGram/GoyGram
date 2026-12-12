# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations
import asyncio, json, os, secrets, struct, time, logging
from collections import deque
from contextlib import suppress
from hashlib import sha1
from pathlib import Path
from collections.abc import Coroutine, Sequence
from typing import Any, Literal, Protocol, TYPE_CHECKING, TypedDict, cast
from weakref import WeakSet
from goygram.errors import ChannelNotFoundError, ConnectionClosedError, FileReferenceExpiredError as FileReferenceExpiredError, FloodWaitError, GoyGramError, RPCError
from goygram.api.types import mtname
from goygram.core.bus import Bus
from goygram.protocol.srp import compute_password_check
from goygram.transports._mtproto_auth import TELEGRAM_RSA_KEYS as TELEGRAM_RSA_KEYS, AuthCrypto, exchange_auth_key
from goygram.transports import _mtproto_envelopes, _mtproto_files
from goygram.transports._mtproto_tl_fallback import parse_user_obj as _parse_user_obj
from goygram.transports.upload import read_upload_part, validate_upload_part_size
import re as _re

log = logging.getLogger("goygram.mtproto")
_RPC_TIMEOUT = 30.0
_TCP_CONNECT_TIMEOUT = 10.0
_PROXY_NEGOTIATION_TIMEOUT = 10.0
_SOCKET_CLOSE_TIMEOUT = 1.0
_SERVER_MESSAGE_WINDOW = 4096


def _expire_rpc(future: asyncio.Future[dict[str, Any]]) -> None:
    if not future.done():
        future.set_exception(TimeoutError())


def _inline_dc(obj: Any) -> int | None:
    if isinstance(obj, dict):
        obj = cast(dict[str, Any], obj)
        if isinstance(obj.get("dc_id"), int) and "InlineMessageID" in str(obj.get("_") or ""):
            return int(obj["dc_id"])
        for value in obj.values():
            if not isinstance(value, (dict, list, tuple)):
                continue
            found = _inline_dc(value)
            if found is not None:
                return found
    elif isinstance(obj, (list, tuple)):
        for value in cast(Sequence[object], obj):
            if not isinstance(value, (dict, list, tuple)):
                continue
            found = _inline_dc(value)
            if found is not None:
                return found
    return None


_INPUT_PEER_CHANNEL = 0x27BCBBFC


def _peer_channel_id(peer: Any) -> int | None:
    if isinstance(peer, int) and peer < -1000000000000:
        return peer
    if isinstance(peer, (bytes, bytearray, memoryview)):
        raw = bytes(cast(Sequence[int], peer))
        if len(raw) >= 12 and int.from_bytes(raw[:4], "little") == _INPUT_PEER_CHANNEL:
            return -1000000000000 - int.from_bytes(raw[4:12], "little", signed=True)
    return None


def _parse_migrate(exc: BaseException) -> tuple[str, int] | None:
    text = str(exc).upper()
    match = _re.search(r"(USER|PHONE|NETWORK)_MIGRATE_(\d+)", text)
    if match:
        return ("home", int(match.group(2)))
    match = _re.search(r"(FILE|STATS)_MIGRATE_(\d+)", text)
    if match:
        return ("export", int(match.group(2)))
    return None

from goygram.protocol.tl_core import IntermediateTransport, MTMessage, MsgIdGen, Reader, build_msg_container


_MAX_FRAME_PAYLOAD = 1 << 24


def _frame_payload_length(data: bytes | bytearray | memoryview, offset: int = 0) -> int:
    size = struct.unpack_from("<I", data, offset)[0]
    if size >= _MAX_FRAME_PAYLOAD:
        raise ConnectionError("MTProto frame length limit exceeded")
    return size

try:
    from goygram import ext as rx
except Exception:
    rx = None


class _Rx(AuthCrypto, Protocol):
    def serialize_method(self, method: str, args: dict[str, Any]) -> bytes: ...
    def serialize_constructor(self, name: str, args: dict[str, Any]) -> bytes: ...
    def deserialize_constructor(self, data: bytes) -> dict[str, Any] | list[object]: ...
    def mtproto_seal(self, auth: bytes, auth_key_id: bytes, salt: bytes, session_id: bytes, msg_id: int, seq: int, body: bytes, padding: bytes) -> bytes: ...
    def mtproto_seal_rpc(self, auth: bytes, auth_key_id: bytes, salt: bytes, session_id: bytes, msg_id: int, seq: int, method: str, args: dict[str, Any], random_padding: bytes) -> bytes: ...
    def mtproto_open_frames(self, data: bytes, auth: bytes, auth_key_id: bytes, session_id: bytes) -> tuple[int, list[tuple[int, int, int | None, bool, bytes]], int]: ...


class _PendingContainer(TypedDict):
    type: Literal["container"]
    msg_ids: list[int]


if TYPE_CHECKING:
    _RpcFuture = asyncio.Future[dict[str, Any]]
    _PendingRequest = tuple[_RpcFuture, dict[str, Any]] | tuple[_RpcFuture, dict[str, Any], int | str | None, str | None]
    _PendingEntry = _PendingRequest | _PendingContainer
    _Cursor = dict[str, int | dict[int, int]]
else:
    _RpcFuture = object
    _PendingRequest = object
    _PendingEntry = object
    _Cursor = object


def _require_rx() -> _Rx:
    if rx is None:
        raise RuntimeError('rx (goygram.ext) is not available')
    return cast(_Rx, rx)


def _proxy_destination(host: str, port: int) -> tuple[str, int, bytes]:
    from ipaddress import ip_address

    if not 1 <= port <= 65535:
        raise ValueError("invalid proxy destination port")
    bracketed = host.startswith("[") and host.endswith("]")
    bare = host[1:-1] if bracketed else host
    if "%" in bare:
        raise ValueError("invalid proxy destination host")
    try:
        address = ip_address(bare)
    except ValueError:
        if bracketed:
            raise ValueError("invalid proxy destination host") from None
        try:
            domain = bare.encode("idna")
        except UnicodeError:
            raise ValueError("invalid proxy destination host") from None
        if len(domain) > 253 + domain.endswith(b".") or not _re.fullmatch(
            rb"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.?",
            domain,
        ):
            raise ValueError("invalid proxy destination host")
        return domain.decode("ascii"), 3, bytes([len(domain)]) + domain
    if address.version == 6:
        return f"[{address}]", 4, address.packed
    if bracketed:
        raise ValueError("invalid proxy destination host")
    return str(address), 1, address.packed


async def _close_failed_socket(writer: asyncio.StreamWriter) -> None:
    writer.close()
    try:
        async with asyncio.timeout(_SOCKET_CLOSE_TIMEOUT):
            await writer.wait_closed()
    except asyncio.CancelledError:
        writer.transport.abort()
        raise
    except Exception:
        writer.transport.abort()


class ProxyCfg:
    def __init__(self, scheme:str, host:str, port:int, user:str|None=None, pwd:str|None=None)->None:
        self.scheme, self.host, self.port, self.user, self.pwd = scheme, host, port, user, pwd

class MTNet:
    def __init__(
        self,
        host:str,
        port:int,
        bus:Any,
        key:bytes|None=None,
        iv:bytes|None=None,
        *,
        proxy:str|None=None,
        app_name:str|None=None,
        app_version:str|None=None,
        device_model:str|None=None,
        system_version:str|None=None,
        system_lang_code:str="en",
        lang_pack:str="",
        lang_code:str="en",
        cursor_path: str | Path | None = None,
    )->None:
        self.host=host; self.port=port; self.bus=bus; self.key=key; self.iv=iv
        self.proxy_url = proxy
        self.app_name = app_name
        self.app_version = app_version
        self.device_model = device_model
        self.system_version = system_version
        self.system_lang_code = system_lang_code
        self.lang_pack = lang_pack
        self.lang_code = lang_code
        self.rd: asyncio.StreamReader | None = None; self.wr: asyncio.StreamWriter | None = None; self.buf=bytearray(); self.stop_ev=asyncio.Event(); self.seq=0
        self.pending: dict[int, _PendingEntry] = {}
        self._pending_containers: set[int] = set()
        self._retry_msg_ids: dict[asyncio.Future[dict[str, Any]], int] = {}
        self._clock_retried: WeakSet[asyncio.Future[dict[str, Any]]] = WeakSet()
        self._key_id_source: bytes | None = None
        self._key_id_value = b""
        self.transport=IntermediateTransport(); self.msg_ids=MsgIdGen(); self.wrote_tag=False
        self.auth_key:bytes|None=None; self.server_salt:bytes=b'\x00'*8; self.session_id=secrets.token_bytes(8)
        self._seen_server_msg_ids: set[int] = set()
        self._server_msg_order: deque[int] = deque()
        self._pending_acks: set[int] = set()
        self._rx_events: list[dict[str, Any]] | None = None
        self.entities: dict[tuple[str, int], dict[str, Any]] = {}
        self.entity_usernames: dict[str, dict[str, Any]] = {}
        self.dc_auth_keys: dict[int, dict[str, bytes]] = {}
        self.entity_flush_hook: Any | None = None
        self.entity_cache_dirty = False
        self._entity_atime: dict[tuple[str, int], float] = {}
        self._entity_weights: dict[tuple[str, int], float] = {}
        self._user_limit = 3000
        self._chat_limit = 1500
        self._entity_bytes_limit = 512 * 1024
        self.cursor_path = Path(cursor_path) if cursor_path is not None else None
        self.cursor: _Cursor = {}
        self._cursor_dirty = False
        self._cursor_save: asyncio.TimerHandle | None = None
        self._difference_lock = asyncio.Lock()
        if self.cursor_path is not None:
            try:
                loaded = json.loads(self.cursor_path.read_text())
                if isinstance(loaded, dict):
                    self.cursor = {key: int(value) for key, value in cast(dict[str, int], loaded).items() if key in {"pts", "qts", "date", "seq"}}
                    channels = cast(dict[str, Any], loaded).get("channels")
                    if isinstance(channels, dict):
                        self.cursor["channels"] = {int(key): int(value) for key, value in cast(dict[str, int], channels).items()}
            except (OSError, TypeError, ValueError):
                self.cursor = {}
        self.auth_ready=asyncio.Event()
        self.qr_update_ev=asyncio.Event()
        self._init_done=False
        self.api_id:int|None=None
        self.api_hash:str|None=None
        self.bot_token:str|None=None
        self.session:Any|None=None
        try:
            from goygram.schema_manager import cached_schema_layer, CURRENT_LAYER_FLOOR
            self.layer = cached_schema_layer() or CURRENT_LAYER_FLOOR
        except Exception:
            from goygram.schema_manager import CURRENT_LAYER_FLOOR
            self.layer = CURRENT_LAYER_FLOOR
        self._preferred_dc: int | None = None
        self.reader_task: asyncio.Task[None] | None = None
        self._keepalive_task: asyncio.Task[None] | None = None
        self._reader_lock = asyncio.Lock()
        self._auth_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._background_tasks: set[asyncio.Task[None]] = set()

    def update_layer(self, layer: int) -> None:
        self.layer = int(layer)
        self._init_done = False

    def get_cursor(self) -> _Cursor:
        return dict(self.cursor)

    def update_cursor(self, cursor: dict[str, Any]) -> None:
        changed = False
        for key in ("pts", "qts", "date", "seq"):
            value = cursor.get(key)
            current = self.cursor.get(key, -1)
            if isinstance(value, int) and isinstance(current, int) and value > current:
                self.cursor[key] = value
                changed = True
        incoming = cursor.get("channels")
        if isinstance(incoming, dict):
            current_channels = self.cursor.get("channels")
            channels = dict(current_channels) if isinstance(current_channels, dict) else {}
            for channel_id, pts in cast(dict[int | str, Any], incoming).items():
                channel_id = int(channel_id)
                if isinstance(pts, int) and pts > channels.get(channel_id, 0):
                    channels[channel_id] = pts
                    changed = True
            self.cursor["channels"] = channels
        if not changed or self.cursor_path is None:
            return
        self._cursor_dirty = True
        if self._cursor_save is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                self._flush_cursor()
            else:
                self._cursor_save = loop.call_later(0.05, self._flush_cursor)

    def _flush_cursor(self) -> None:
        if self._cursor_save is not None:
            self._cursor_save.cancel()
            self._cursor_save = None
        path = self.cursor_path
        if not self._cursor_dirty or path is None:
            return
        from tempfile import NamedTemporaryFile

        temp_path: Path | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
                temp_path = Path(handle.name)
                json.dump(self.cursor, handle, separators=(",", ":"))
            os.chmod(temp_path, 0o600)
            os.replace(temp_path, path)
            self._cursor_dirty = False
        except OSError:
            log.warning("Could not save the MTProto update cursor", exc_info=True)
        finally:
            if temp_path is not None and self._cursor_dirty:
                with suppress(OSError):
                    temp_path.unlink()

    def pick(self,obj:dict[str,Any],*keys:str)->Any:
        for k in keys:
            if k in obj: return obj[k]
        return None

    def pack(self, raw:bytes)->bytes: return self.transport.pack(raw)

    def proxy_cfg(self)->ProxyCfg|None:
        if self.proxy_url:
            raw = self.proxy_url
        else:
            raw = (
                os.getenv("ALL_PROXY") or os.getenv("all_proxy")
                or os.getenv("HTTPS_PROXY") or os.getenv("https_proxy")
                or os.getenv("HTTP_PROXY") or os.getenv("http_proxy")
            )
        if not raw:
            return None
        from urllib.parse import unquote, urlparse

        p = urlparse(raw)
        scheme = p.scheme.lower()
        if scheme not in {"socks5", "socks5h", "http"}:
            return None
        if not p.hostname or not p.port:
            return None
        user = unquote(p.username) if p.username else None
        pwd = unquote(p.password) if p.password else None
        return ProxyCfg(scheme, p.hostname, p.port, user, pwd)

    async def open_via_proxy(self, px: ProxyCfg) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        async with asyncio.timeout(_TCP_CONNECT_TIMEOUT):
            rd, wr = await asyncio.open_connection(px.host, px.port)
        try:
            async with asyncio.timeout(_PROXY_NEGOTIATION_TIMEOUT):
                if px.scheme in {"socks5", "socks5h"}:
                    await self.socks5_handshake(rd, wr, px, self.host, self.port)
                elif px.scheme == "http":
                    await self.http_connect_handshake(rd, wr, px, self.host, self.port)
                else:
                    raise ConnectionError("unsupported MTProto proxy scheme")
        except BaseException:
            await _close_failed_socket(wr)
            raise
        return rd, wr

    async def _read_http_headers(self, rd: asyncio.StreamReader, limit: int = 65536) -> bytes:
        try:
            headers = await rd.readuntil(b"\r\n\r\n")
        except asyncio.LimitOverrunError:
            raise ConnectionError("HTTP proxy response headers are too large") from None
        except asyncio.IncompleteReadError:
            raise ConnectionError("HTTP proxy closed connection during CONNECT") from None
        if len(headers) > limit:
            raise ConnectionError("HTTP proxy response headers are too large")
        return headers

    async def http_connect_handshake(self, rd:asyncio.StreamReader, wr:asyncio.StreamWriter, px:ProxyCfg, dst_host:str, dst_port:int)->None:
        host, _, _ = _proxy_destination(dst_host, dst_port)
        authority = f"{host}:{dst_port}"
        auth = ""
        if px.user is not None or px.pwd is not None:
            import base64

            token = f"{px.user or ''}:{px.pwd or ''}".encode("utf-8")
            auth = f"Proxy-Authorization: Basic {base64.b64encode(token).decode('ascii')}\r\n"
        req = (
            f"CONNECT {authority} HTTP/1.1\r\n"
            f"Host: {authority}\r\n"
            f"{auth}"
            "Proxy-Connection: Keep-Alive\r\n\r\n"
        ).encode("ascii")
        wr.write(req)
        await wr.drain()
        resp = await self._read_http_headers(rd)
        head = resp.split(b"\r\n", 1)[0]
        match = _re.fullmatch(rb"HTTP/1\.[01] ([0-9]{3})(?: [^\r\n]*)?", head)
        if match is None:
            raise ConnectionError("malformed HTTP proxy status line")
        status = int(match[1])
        if not 200 <= status < 300:
            raise ConnectionError(f"HTTP proxy CONNECT failed with status {status}")

    async def socks5_handshake(self, rd:asyncio.StreamReader, wr:asyncio.StreamWriter, px:ProxyCfg, dst_host:str, dst_port:int)->None:
        _, atyp, address = _proxy_destination(dst_host, dst_port)
        methods = [0]
        if px.user is not None or px.pwd is not None:
            methods.append(2)
        wr.write(bytes([5, len(methods), *methods])); await wr.drain()
        rsp = await rd.readexactly(2)
        if rsp[0] != 5 or rsp[1] not in methods:
            raise ConnectionError(f"SOCKS5 auth method negotiation failed: {rsp.hex()}")
        if rsp[1] == 2:
            u = (px.user or "").encode()
            pw = (px.pwd or "").encode()
            if not 1 <= len(u) <= 255 or not 1 <= len(pw) <= 255:
                raise ValueError("SOCKS5 username/password must be 1 to 255 bytes")
            wr.write(bytes([1, len(u)]) + u + bytes([len(pw)]) + pw); await wr.drain()
            ar = await rd.readexactly(2)
            if ar[0] != 1 or ar[1] != 0:
                raise ConnectionError(f"SOCKS5 auth failed: {ar.hex()}")
        req = bytes([5, 1, 0, atyp]) + address + dst_port.to_bytes(2, "big")
        wr.write(req); await wr.drain()
        head = await rd.readexactly(4)
        if head[:3] != b"\x05\x00\x00":
            raise ConnectionError(f"SOCKS5 connect failed: {head.hex()}")
        atyp = head[3]
        if atyp == 1:
            await rd.readexactly(4 + 2)
        elif atyp == 3:
            ln = await rd.readexactly(1)
            if not ln[0]:
                raise ConnectionError("SOCKS5 reply has an empty domain")
            await rd.readexactly(ln[0] + 2)
        elif atyp == 4:
            await rd.readexactly(16 + 2)
        else:
            raise ConnectionError(f"SOCKS5 reply has unknown ATYP={atyp}")

    async def boot(self) -> None:
        if self.rd and self.wr and not self.wr.is_closing():
            return
        px = self.proxy_cfg()
        if px is None:
            async with asyncio.timeout(_TCP_CONNECT_TIMEOUT):
                rd, wr = await asyncio.open_connection(self.host, self.port)
        else:
            rd, wr = await self.open_via_proxy(px)
        try:
            async with asyncio.timeout(_TCP_CONNECT_TIMEOUT):
                wr.write(b"\xee\xee\xee\xee")
                await wr.drain()
        except BaseException:
            await _close_failed_socket(wr)
            raise
        self.rd, self.wr = rd, wr
        self.wrote_tag = True

    def cut(self, limit:int|None=None)->list[bytes]:
        out: list[bytes] = []
        pos = 0
        with memoryview(self.buf) as view:
            while pos + 4 <= len(view):
                size = _frame_payload_length(view, pos)
                end = pos + 4 + size
                if end > len(view):
                    break
                out.append(bytes(view[pos + 4:end]))
                pos = end
                if limit is not None and len(out) >= limit:
                    break
        if pos:
            del self.buf[:pos]
        return out

    def _authorization_key_id(self, key: bytes) -> bytes:
        if key is not self._key_id_source:
            self._key_id_value = sha1(key).digest()[-8:]
            self._key_id_source = key
        return self._key_id_value

    def _log_socket_close(self)->None:
        if self.buf:
            log.debug(f"[RX] Socket closed. Left in buffer: {len(self.buf)} bytes")
            if len(self.buf) >= 4:
                err = int.from_bytes(self.buf[:4], 'little', signed=True)
                log.debug(f"[RX] Possible Telegram int32 error: {err}")

    async def read_packet(self)->bytes:
        reader = self.rd
        if reader is None:
            raise ConnectionError('mt socket is not open')
        while True:
            if self.buf:
                for p in self.cut(1): return p
            raw=await reader.read(65536)
            if not raw:
                self._log_socket_close()
                raise ConnectionError('mt socket closed')
            log.debug("[RX] <<< %s bytes", len(raw))
            if not self.buf and len(raw) >= 4 and _frame_payload_length(raw) == len(raw) - 4:
                return raw[4:]
            self.buf.extend(raw)

    async def invoke_unencrypted(self, body:bytes)->bytes:
        await self.boot(); assert self.wr
        pkt=self.pack(MTMessage.unencrypted(self.msg_ids.next(), body))
        log.debug("[TX] >>> %s bytes", len(pkt))
        self.wr.write(pkt); await self.wr.drain()
        resp=await self.read_packet(); return resp

    async def ensure_auth_key(self)->None:
        if self.auth_key is not None and self.auth_ready.is_set():
            self.auth_ready.set()
            return
        async with self._auth_lock:
            if self.auth_key is not None and self.auth_ready.is_set():
                return
            paused = await self._pause_reader()
            try:
                await self._ensure_auth_key_inner()
            finally:
                if paused:
                    await self.ensure_reader()
            self.auth_ready.set()

    @staticmethod
    async def _cancel_tasks(*tasks: asyncio.Task[None] | None) -> None:
        current = asyncio.current_task()
        pending = [task for task in tasks if task is not None and task is not current and not task.done()]
        if pending:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    @staticmethod
    def _observe_task(task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            if isinstance(error, asyncio.QueueShutDown) and task.get_name() == "goygram-mt-bus":
                return
            log.warning("MTProto task %s failed: %s", task.get_name(), type(error).__name__)

    def _finish_background(self, task: asyncio.Task[None]) -> None:
        self._background_tasks.discard(task)
        self._observe_task(task)

    def _spawn_background(self, work: Coroutine[Any, Any, None], name: str) -> None:
        if self.stop_ev.is_set():
            work.close()
            return
        task = asyncio.create_task(work, name=name)
        self._background_tasks.add(task)
        task.add_done_callback(self._finish_background)

    async def _pause_reader(self) -> bool:
        async with self._reader_lock:
            task = self.reader_task
            if task is None or task.done() or task is asyncio.current_task():
                return False
            keepalive = self._keepalive_task
            self.reader_task = None
            self._keepalive_task = None
        await self._cancel_tasks(task, keepalive)
        return True

    async def _ensure_auth_key_inner(self) -> None:
        await self.boot()
        if self.auth_key is not None:
            return
        def seed_message_clock(server_time: int) -> None:
            self.msg_ids.synchronize(server_time)
            self.msg_ids.new_session()

        self.auth_key, self.server_salt = await exchange_auth_key(
            self.invoke_unencrypted, _require_rx(), TELEGRAM_RSA_KEYS, on_server_time=seed_message_clock,
        )
        self._init_done = False

    def _emit_update(self, event: dict[str, Any]) -> None:
        events = self._rx_events
        if events is not None:
            events.append(event)
        else:
            self._spawn_background(self.bus.push("mt", event), "goygram-mt-bus")

    def _dispatch_update(self, update: Any) -> None:
        if not isinstance(update, dict):
            return
        update = cast(dict[str, Any], update)
        peer: dict[str, Any] | None
        update_type = str(update.get("_", "unknown"))
        if update_type == "updateChannelTooLong":
            channel_id = update.get("channel_id")
            if isinstance(channel_id, int):
                if isinstance(update.get("pts"), int):
                    self._update_channel_pts(channel_id, update["pts"])
                self._spawn_background(self._recover_channel_difference(channel_id), "goygram-mt-channel-recovery")
            return
        if update_type in {"updateNewChannelMessage", "updateEditChannelMessage", "updateDeleteChannelMessages", "updateReadChannelInbox", "updatePinnedChannelMessages", "updateChannelMessageViews"} and isinstance(update.get("channel_id"), int):
            if isinstance(update.get("pts"), int):
                self._update_channel_pts(update["channel_id"], update["pts"])
        raw = update.get("raw")
        if isinstance(raw, str):
            try:
                raw = bytes.fromhex(raw)
            except ValueError:
                raw = None
        if update_type in {"updateChatParticipant", "updateChannelParticipant"}:
            chat_id = update.get("chat_id")
            if update_type == "updateChannelParticipant" and chat_id is None:
                channel_id = update.get("channel_id")
                chat_id = -1000000000000 - int(channel_id) if channel_id is not None else None
            member = {
                "kind": "member",
                "chat_id": chat_id,
                "from_id": update.get("actor_id"),
                "user_id": update.get("user_id"),
                "old_status": update.get("prev_participant"),
                "new_status": update.get("new_participant"),
                "invite": update.get("invite"),
                "date": update.get("date"),
                "qts": update.get("qts"),
                "via_chatlist": update.get("via_chatlist", False),
                "update_type": update_type,
                "raw_update": update,
            }
            self._emit_update(member)
            return
        if update_type in {"updateBotCallbackQuery", "updateInlineBotCallbackQuery"}:
            peer = update.get("peer") or {}
            if not isinstance(peer, dict):
                peer = {}
            peer_kind = peer.get("_")
            chat_id = peer.get("user_id") if peer_kind == "peerUser" else -(peer.get("chat_id") or 0) if peer_kind == "peerChat" else -1000000000000 - peer.get("channel_id", 0) if peer_kind == "peerChannel" else None
            payload = update.get("data")
            if isinstance(payload, str):
                try:
                    payload = bytes.fromhex(payload)
                except ValueError:
                    payload = payload.encode()
            if isinstance(payload, (bytes, bytearray)):
                payload = payload.decode("utf-8", "replace")
            cb = {
                "kind": "cb",
                "src": "mt",
                "update_type": update_type,
                "query_id": update.get("query_id"),
                "msg_id": update.get("msg_id"),
                "chat_id": chat_id,
                "from_id": update.get("user_id"),
                "data": payload,
                "chat_instance": update.get("chat_instance"),
                "raw_update": update,
            }
            self._emit_update(cb)
            return
        if update_type == "updateBotInlineQuery":
            inline = {
                "kind": "inline",
                "src": "mt",
                "update_type": update_type,
                "query_id": update.get("query_id"),
                "from_id": update.get("user_id"),
                "query": update.get("query", ""),
                "offset": update.get("offset", ""),
                "raw_update": update,
            }
            self._emit_update(inline)
            return
        if update_type == "updateBotInlineSend":
            sent = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "result_id": update.get("id"),
                "from_id": update.get("user_id"),
                "query": update.get("query", ""),
                "msg_id": update.get("msg_id"),
                "raw_update": update,
            }
            self._emit_update(sent)
            return
        if update_type in {"updateNewMessage", "updateNewChannelMessage", "updateEditMessage", "updateEditChannelMessage", "updateShortMessage", "updateShortChatMessage", "updateShortSentMessage"}:
            message: dict[str, Any] | str | None = update.get("message")
            if update_type in {"updateShortMessage", "updateShortChatMessage", "updateShortSentMessage"}:
                parsed = self._parse_new_message(update)
            elif isinstance(message, dict):
                parsed = self._parse_new_message(message)
            else:
                parsed = None
            if parsed:
                parsed["kind"] = "edit" if update_type.startswith("updateEdit") else "msg"
                parsed["update_type"] = update_type
                parsed["raw_update"] = update
                self._emit_update(parsed)
                return
        if update_type in {"updateUserTyping", "updateChatUserTyping", "updateChannelUserTyping", "updateEncryptedChatTyping"}:
            action: dict[str, object] | None = update.get("action")
            typing_kind = "typing"
            if isinstance(action, dict):
                typing_kind = "cancel" if action.get("_") == "sendMessageCancelAction" else "typing"
            chat_id = update.get("chat_id") or update.get("channel_id") or update.get("user_id")
            if update_type == "updateChannelUserTyping" and isinstance(update.get("channel_id"), int):
                chat_id = -1000000000000 - update["channel_id"]
            elif update_type == "updateChatUserTyping" and isinstance(chat_id, int):
                chat_id = -chat_id
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "typing": typing_kind,
                "chat_id": chat_id,
                "from_id": update.get("user_id") or update.get("from_id"),
                "action": action,
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type in {"updateStory", "updateReadStories", "updateStoryID", "updateStoriesStealthMode", "updateSentStoryReaction"}:
            story: dict[str, object] | None = update.get("story")
            peer = update.get("peer") or {}
            if not isinstance(peer, dict):
                peer = {}
            peer_kind = peer.get("_")
            peer_user_id = peer.get("user_id")
            peer_channel_id = peer.get("channel_id")
            owner_id = peer_user_id if peer_kind == "peerUser" else -peer_channel_id if peer_kind == "peerChannel" and isinstance(peer_channel_id, int) else update.get("user_id")
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "owner_id": owner_id,
                "story_id": (story.get("id") if isinstance(story, dict) else None) or update.get("story_id") or update.get("max_id"),
                "story": story,
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type in {"updateFolderPeers", "updateDialogFilter", "updateDialogFilterOrder", "updateDialogFilters"}:
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "folder_id": update.get("folder_id") or update.get("id"),
                "order": update.get("order"),
                "peers": update.get("peers"),
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type == "updateBotChatBoost":
            boost = update.get("boost")
            channel_id = update.get("channel_id")
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "boost": boost,
                "chat_id": -1000000000000 - channel_id if isinstance(channel_id, int) else None,
                "from_id": update.get("user_id"),
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type in {"updateMessageReactions", "updateBotMessageReaction", "updateBotMessageReactions"}:
            reactor = update.get("actor_id") or update.get("user_id") or update.get("from_id")
            channel_id = update.get("channel_id")
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "chat_id": -1000000000000 - channel_id if isinstance(channel_id, int) else update.get("chat_id"),
                "msg_id": update.get("msg_id") or update.get("message_id") or update.get("id"),
                "reactions": update.get("reactions") or update.get("new_reactions"),
                "from_id": reactor,
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type in {"updatePendingJoinRequests", "updateBotChatInviteRequester"}:
            peer = update.get("peer") or {}
            if not isinstance(peer, dict):
                peer = {}
            peer_kind = peer.get("_")
            peer_chat_id = peer.get("chat_id")
            peer_channel_id = peer.get("channel_id")
            chat_id = peer_chat_id if peer_kind == "peerChat" else -1000000000000 - peer_channel_id if peer_kind == "peerChannel" and isinstance(peer_channel_id, int) else None
            if isinstance(chat_id, int) and peer_kind == "peerChat":
                chat_id = -chat_id
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "chat_id": chat_id,
                "from_id": update.get("user_id") or update.get("actor_id"),
                "invite": update.get("invite") or update.get("invite_about"),
                "recent_requesters": update.get("recent_requesters"),
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type == "updateDraftMessage":
            peer = update.get("peer") or {}
            if not isinstance(peer, dict):
                peer = {}
            peer_kind = peer.get("_")
            peer_user_id = peer.get("user_id")
            peer_chat_id = peer.get("chat_id")
            peer_channel_id = peer.get("channel_id")
            draft_chat = peer_user_id if peer_kind == "peerUser" else -peer_chat_id if peer_kind == "peerChat" and isinstance(peer_chat_id, int) else -1000000000000 - peer_channel_id if peer_kind == "peerChannel" and isinstance(peer_channel_id, int) else None
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "chat_id": draft_chat,
                "draft": update.get("draft"),
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type in {"updatePinnedMessages", "updatePinnedChannelMessages"}:
            channel_id = update.get("channel_id")
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "chat_id": -1000000000000 - channel_id if isinstance(channel_id, int) else update.get("chat_id"),
                "msg_ids": update.get("messages"),
                "pinned": bool(update.get("pinned", True)),
                "pts": update.get("pts"),
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type in {"updateReadHistoryInbox", "updateReadHistoryOutbox", "updateReadChannelInbox", "updateReadChannelOutbox", "updateReadMessagesContents", "updateReadChannelDiscussionInbox", "updateReadChannelDiscussionOutbox"}:
            peer = update.get("peer") or {}
            if not isinstance(peer, dict):
                peer = {}
            peer_kind = peer.get("_")
            peer_user_id = peer.get("user_id")
            peer_chat_id = peer.get("chat_id")
            peer_channel_id = peer.get("channel_id")
            read_chat = peer_user_id if peer_kind == "peerUser" else -peer_chat_id if peer_kind == "peerChat" and isinstance(peer_chat_id, int) else -1000000000000 - peer_channel_id if peer_kind == "peerChannel" and isinstance(peer_channel_id, int) else None
            channel_id = update.get("channel_id")
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "chat_id": -1000000000000 - channel_id if isinstance(channel_id, int) else read_chat,
                "max_id": update.get("max_id") or update.get("max_read_id"),
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type in {"updateUserStatus", "updateUserName", "updateUserPhone", "updateUserEmojiStatus", "updatePeerBlocked", "updatePrivacy", "updateUser"}:
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "user_id": update.get("user_id") or update.get("user") if not isinstance(update.get("user"), dict) else cast(dict[str, object], update.get("user") or {}).get("id"),
                "status": update.get("status"),
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type == "updateServiceNotification":
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "type": update.get("type"),
                "text": update.get("message", {}).get("message", "") if isinstance(update.get("message"), dict) else update.get("message", ""),
                "msg": update.get("message"),
                "inbox_date": update.get("inbox_date"),
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        if update_type in {"updateDeleteMessages", "updateDeleteChannelMessages"}:
            channel_id = update.get("channel_id")
            evt = {
                "kind": "update",
                "src": "mt",
                "update_type": update_type,
                "chat_id": -1000000000000 - channel_id if isinstance(channel_id, int) else None,
                "msg_ids": update.get("messages"),
                "pts": update.get("pts"),
                "raw_update": update,
            }
            self._emit_update(evt)
            return
        self._emit_update({"kind": "update", "update_type": update_type, "raw": update})

    def _dispatch_updates(self, result: Any) -> None:
        if not isinstance(result, dict):
            return
        result = cast(dict[str, Any], result)
        self.update_cursor(result)
        state: dict[str, Any] | None = result.get("state")
        if isinstance(state, dict):
            self.update_cursor(state)
        self._ingest_entities(result)
        recovered: list[dict[str, Any] | None] | None = result.get("new_messages")
        if isinstance(recovered, list):
            for message in recovered:
                if not isinstance(message, dict):
                    continue
                parsed = self._parse_new_message(message)
                if parsed is None:
                    continue
                parsed["update_type"] = "updateNewMessage"
                parsed["raw_update"] = message
                self._emit_update(parsed)
        other: list[object] | None = result.get("other_updates")
        if isinstance(other, list):
            for update in other:
                self._dispatch_update(update)
        if result.get("_") == "updatesTooLong":
            self._spawn_background(self._recover_difference(), "goygram-mt-update-recovery")
            return
        nested = result.get("result")
        if isinstance(nested, dict):
            self._dispatch_updates(nested)
            return
        updates: list[object] | None = result.get("updates")
        if isinstance(updates, list):
            for update in updates:
                self._dispatch_update(update)
            return
        if result.get("_") == "updateShort" and isinstance(result.get("update"), dict):
            self._dispatch_update(result["update"])
            return
        if str(result.get("_", "")).startswith("update"):
            self._dispatch_update(result)

    async def _post_reconnect_recovery(self) -> None:
        try:
            await asyncio.sleep(0.5)
            if self._difference_lock.locked():
                return
            if "pts" in self.cursor:
                await self._recover_difference()
                return
            state = await self.call("updates.getState")
            self.update_cursor(state)
        except Exception as exc:
            log.error("MTProto post-reconnect recovery failed: %s", type(exc).__name__)

    async def _recover_difference(self) -> None:
        if self._difference_lock.locked():
            return
        async with self._difference_lock:
            if "pts" not in self.cursor:
                return
            for _ in range(16):
                kwargs = {key: self.cursor[key] for key in ("pts", "qts", "date", "seq") if key in self.cursor}
                try:
                    result = await self.call("updates.getDifference", **kwargs)
                except Exception as exc:
                    if "PERSISTENT_TIMESTAMP_INVALID" in str(exc) or "PERSISTENT_TIMESTAMP_OUTDATED" in str(exc):
                        try:
                            state = await self.call("updates.getState")
                            self.update_cursor(state)
                            continue
                        except Exception as state_exc:
                            log.warning("MTProto state resync failed: %s", type(state_exc).__name__)
                    log.warning("MTProto update difference recovery failed: %s", type(exc).__name__)
                    return
                ctor = str(result.get("_", ""))
                if ctor == "updates.differenceTooLong":
                    state = await self.call("updates.getState")
                    self.update_cursor(state)
                    return
                self._dispatch_updates(result)
                if ctor != "updates.differenceSlice":
                    return
                intermediate: dict[str, Any] | None = result.get("intermediate_state")
                if isinstance(intermediate, dict):
                    self.update_cursor(intermediate)

    def _channel_pts(self, channel_id: int) -> int:
        try:
            channels = self.cursor.get("channels")
            return int(channels.get(int(channel_id), 0)) if isinstance(channels, dict) else 0
        except (TypeError, ValueError):
            return 0

    def _update_channel_pts(self, channel_id: int, pts: int) -> None:
        self.update_cursor({"channels": {int(channel_id): int(pts)}})

    async def _recover_channel_difference(self, channel_id: int, force: bool = False) -> None:
        peer = None
        try:
            peer = await self.resolve_peer(-1000000000000 - int(channel_id))
        except Exception as exc:
            log.debug("Could not resolve peer during channel recovery (%s)", type(exc).__name__)
        if not isinstance(peer, dict) or cast(dict[str, object], peer).get("_") != "inputPeerChannel":
            return
        pts = self._channel_pts(channel_id)
        if pts <= 0:
            return
        filter_ctor = {"_": "channelMessagesFilterEmpty"}
        for _ in range(16):
            try:
                result = await self.call("updates.getChannelDifference", channel=peer, filter=filter_ctor, pts=pts, limit=100, force=force)
            except Exception as exc:
                log.warning("MTProto channel difference recovery failed: %s", type(exc).__name__)
                return
            ctor = str(result.get("_", ""))
            if ctor == "updates.channelDifferenceTooLong":
                dialog: dict[str, int] | None = result.get("dialog")
                if isinstance(dialog, dict) and isinstance(dialog.get("pts"), int):
                    self._update_channel_pts(channel_id, dialog["pts"])
                return
            new_pts = result.get("pts")
            if ctor == "updates.channelDifference" and isinstance(new_pts, int):
                self._update_channel_pts(channel_id, new_pts)
            messages: list[dict[str, Any] | None] | None = result.get("messages")
            if isinstance(messages, list):
                for message in messages:
                    if isinstance(message, dict):
                        parsed = self._parse_new_message(message)
                        if parsed is not None:
                            parsed["update_type"] = "updateNewChannelMessage"
                            parsed["raw_update"] = message
                            self._emit_update(parsed)
            other: list[object] | None = result.get("other_updates")
            if isinstance(other, list):
                for update in other:
                    self._dispatch_update(update)
            if ctor != "updates.channelDifference" or not result.get("pending_updates", []):
                return
            if isinstance(new_pts, int):
                pts = new_pts

    def _ingest_entities(self, result: dict[str, Any]) -> None:
        changed = False
        for key, kind in (("users", "user"), ("chats", "chat")):
            values: list[dict[str, Any] | None] | None = result.get(key)
            if not isinstance(values, list):
                continue
            for entity in values:
                if not isinstance(entity, dict) or not isinstance(entity.get("id"), int):
                    continue
                item = dict(entity)
                slot = (kind, int(item["id"]))
                prev = self.entities.get(slot)
                if prev is not None:
                    old_h = prev.get("access_hash")
                    if old_h and not item.get("access_hash"):
                        item["access_hash"] = old_h
                    old_u = prev.get("username")
                    if old_u and not item.get("username"):
                        item["username"] = old_u
                self.entities[slot] = item
                changed = True
                username = item.get("username")
                if isinstance(username, str) and username:
                    self.entity_usernames[username.casefold()] = item
        if changed:
            self._entity_cache_maybe_flush()

    def _entity_keep_fields(self, entity: dict[str, Any]) -> dict[str, Any]:
        return {k: entity[k] for k in ("_", "id", "access_hash", "username") if k in entity}

    def _entity_touch(self, key: tuple[str, int]) -> None:
        self._entity_atime[key] = time.monotonic()

    def snapshot_entity_cache(self) -> dict[str, Any]:
        users: list[dict[str, Any]] = []
        chats: list[dict[str, Any]] = []
        for (kind, _id), entity in self.entities.items():
            item = self._entity_keep_fields(entity)
            if kind == "user":
                users.append(item)
            else:
                chats.append(item)
        return {"users": users, "chats": chats}

    def merge_entity_cache(self, old: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(old, dict):
            old = {}
        out: dict[str, Any] = {"users": [], "chats": []}
        for key in ("users", "chats"):
            by_id: dict[int, dict[str, Any]] = {}
            old_entities: list[dict[str, Any] | None] = old.get(key) or []
            for entity in old_entities:
                if isinstance(entity, dict) and isinstance(entity.get("id"), int):
                    by_id[int(entity["id"])] = entity
            new_entities: list[dict[str, Any] | None] = new.get(key) or []
            for entity in new_entities:
                if not isinstance(entity, dict) or not isinstance(entity.get("id"), int):
                    continue
                eid = int(entity["id"])
                prev = by_id.get(eid)
                if prev is not None and prev.get("access_hash") and not entity.get("access_hash"):
                    entity = {**entity, "access_hash": prev["access_hash"]}
                if prev is not None and prev.get("username") and not entity.get("username"):
                    entity = {**entity, "username": prev["username"]}
                by_id[eid] = entity
            out[key] = list(by_id.values())
        return out

    def restore_entity_cache(self, data: dict[str, Any] | None) -> None:
        if not isinstance(data, dict):
            return
        self._ingest_entities(data)
        self.entity_cache_dirty = False
        now = time.monotonic()
        for key in self.entities:
            self._entity_atime.setdefault(key, now)

    def _entity_cache_maybe_flush(self) -> None:
        self.entity_cache_dirty = True
        hook = self.entity_flush_hook
        if hook is None:
            return
        try:
            hook()
        except Exception as exc:
            log.debug("Could not schedule an entity-cache flush (%s)", type(exc).__name__)

    def _parse_phone_code_hash(self, result:bytes)->str|None:
        try:
            r = Reader(result)
            cid = r.u32()
            if cid == 0xf8827ebf:
                _ = r.tl_bytes()
                return r.tl_string()
            if cid == 0xd7cef980:
                _ = r.tl_bytes()
                return r.tl_string()
            if cid != 0x5e002502:
                return None
            flags = r.u32()
            st = r.u32()

            if st in {0x3dbb5986, 0xc000bba2, 0x5353e5a7}:
                _ = r.i32()
            elif st == 0xab03c6d9:
                _ = r.tl_string()
            elif st == 0x82006484:
                _ = r.tl_bytes()
                _ = r.i32()
            elif st == 0xf450f59b:
                type_flags = r.u32()
                if type_flags & (1 << 0) or type_flags & (1 << 1):
                    pass
                _ = r.tl_string()
                _ = r.i32()
                if type_flags & (1 << 3):
                    _ = r.i32()
                if type_flags & (1 << 4):
                    _ = r.i32()
            elif st == 0xa5491dea:
                _ = r.u32()
            elif st == 0xd9565c39:
                _ = r.tl_string()
                _ = r.i32()
            elif st == 0x9fd736:
                type_flags = r.u32()
                if type_flags & (1 << 0):
                    _ = r.tl_bytes()
                if type_flags & (1 << 2):
                    _ = r.i64()
                    _ = r.tl_bytes()
                if type_flags & (1 << 1):
                    _ = r.tl_string()
                    _ = r.i32()
                _ = r.i32()
            elif st in {0xa416ac81, 0xb37794af}:
                type_flags = r.u32()
                if type_flags & 1:
                    _ = r.tl_string()
            else:
                return None
            if flags & (1 << 1):
                _ = r.u32()
            if flags & (1 << 2):
                _ = r.i32()
            return r.tl_string()
        except (IndexError, struct.error, UnicodeError, ValueError):
            return None

    def _track_message(self, inner_id: int, seq: int, cid: int) -> bool:
        if seq & 1:
            self._pending_acks.add(inner_id)
        seen = self._seen_server_msg_ids
        if inner_id in seen:
            return cid == 0x73f1f8dc
        order = self._server_msg_order
        if len(order) == _SERVER_MESSAGE_WINDOW:
            seen.remove(order.popleft())
        seen.add(inner_id)
        order.append(inner_id)
        return True

    def _finish_rpc(
        self, req_msg_id: int, result: bytes, *, _depth: int = 0,
        _budget: _mtproto_envelopes.GzipBudget | None = None,
    ) -> None:
        entry = self.pending.pop(req_msg_id, None)
        if not isinstance(entry, tuple):
            return
        fut = entry[0]
        if fut.done():
            return
        try:
            parsed = (
                self._parse_rpc_result(result) if _budget is None
                else self._parse_rpc_result(result, _depth=_depth, _budget=_budget)
            )
            dispatch_chat_id = entry[2] if len(entry) > 2 else None
            dispatch_message_text = entry[3] if len(entry) > 3 else None
            if dispatch_chat_id is not None or dispatch_message_text is not None:
                self._annotate_short_sent(parsed, dispatch_chat_id, dispatch_message_text)
            self._dispatch_updates(parsed.get("result") if len(parsed) == 2 and parsed.get("ok") is True else parsed)
            fut.set_result(parsed)
            if self._pending_containers:
                for container_id in tuple(self._pending_containers):
                    container = self.pending.get(container_id)
                    if not isinstance(container, dict) or all(sub_id not in self.pending for sub_id in container["msg_ids"]):
                        self.pending.pop(container_id, None)
                        self._pending_containers.discard(container_id)
        except GoyGramError as exc:
            fut.set_exception(exc)
        except Exception as exc:
            fut.set_exception(exc)
        return

    def _consume_message(
        self, inner: bytes, inner_id: int | None = None, seq: int = 0, *,
        _depth: int = 0, _budget: _mtproto_envelopes.GzipBudget | None = None,
        _tracked: bool = False,
    ) -> None:
        if len(inner) < 4 or len(inner) % 4:
            return
        cid = struct.unpack_from("<I", inner)[0]
        if inner_id is not None and not _tracked and not self._track_message(inner_id, seq, cid):
            return
        if b'\x91\xe6\x4f\x56' in inner:
            self.qr_update_ev.set()
        if cid == 0xf35c6d01:
            if len(inner) < 12:
                return
            req_msg_id = struct.unpack_from("<q", inner, 4)[0]
            result = inner[12:]
            if _budget is None:
                self._finish_rpc(req_msg_id, result)
            else:
                self._finish_rpc(req_msg_id, result, _depth=_depth, _budget=_budget)
            return
        if cid in (_mtproto_envelopes.MSG_CONTAINER, _mtproto_envelopes.GZIP_PACKED):
            if _depth >= _mtproto_envelopes.MAX_ENVELOPE_DEPTH:
                return
            reader = Reader(inner)
            reader.p = 4
            budget = _budget or _mtproto_envelopes.GzipBudget()
            if cid == _mtproto_envelopes.GZIP_PACKED:
                try:
                    unpacked = budget.unpack(reader.tl_bytes())
                except ValueError:
                    return
                self._consume_message(
                    unpacked, inner_id, seq, _depth=_depth + 1, _budget=budget, _tracked=inner_id is not None,
                )
                return
            try:
                count = reader.i32()
            except ValueError:
                return
            if not 0 <= count <= min(_mtproto_envelopes.MAX_CONTAINER_ITEMS, (len(inner) - reader.p) // 20):
                return
            session_id = self.session_id
            for _ in range(count):
                try:
                    msg_id, msg_seq, size = reader.i64(), reader.i32(), reader.i32()
                    if size < 4 or size % 4 or msg_id <= 0 or not msg_id & 1:
                        return
                    if inner_id is not None and msg_id >= inner_id:
                        return
                    child = reader.take(size)
                except ValueError:
                    return
                self._consume_message(child, msg_id, msg_seq, _depth=_depth + 1, _budget=budget)
                if self.session_id != session_id:
                    return
            return
        try:
            decoded = _require_rx().deserialize_constructor(inner)
            if isinstance(decoded, dict):
                decoded_type = str(decoded.get("_", ""))
                if decoded_type == "pong":
                    pong_msg_id = decoded.get("msg_id")
                    entry = self.pending.pop(pong_msg_id, None) if isinstance(pong_msg_id, int) else None
                    if isinstance(entry, tuple) and not entry[0].done():
                        entry[0].set_result({"ok": True, "result": decoded})
                    return
                if decoded_type in {"updates", "updatesCombined", "updateShort", "updatesTooLong"}:
                    self._dispatch_updates(decoded)
                    return
                if decoded_type.startswith("update"):
                    self._dispatch_update(decoded)
                    return
        except Exception as exc:
            log.debug("Generic MTProto constructor handling fell back (%s)", type(exc).__name__)
        rm = Reader(inner)
        rm.p = 4
        if cid in {0x313bc7f8, 0x4d6deea5, 0x9015e101}:
            try:
                decoded = _require_rx().deserialize_constructor(inner)
                if isinstance(decoded, dict):
                    self._dispatch_update(decoded)
            except Exception as exc:
                log.debug("Could not dispatch a single MTProto update (%s)", type(exc).__name__)
            return
        if cid in {0x74ae4240, 0x725b04c3}:
            try:
                decoded = _require_rx().deserialize_constructor(inner)
                if isinstance(decoded, dict) and (
                    isinstance(decoded.get("updates"), list)
                    or str(decoded.get("_", "")).startswith("update")
                ):
                    self._dispatch_updates(decoded)
                    return
            except Exception as exc:
                log.debug("Could not dispatch an MTProto updates container (%s)", type(exc).__name__)
            return
        if cid in {0x1f2b0afd, 0x62ba04d9}:
            try:
                decoded = _require_rx().deserialize_constructor(inner)
                if isinstance(decoded, dict):
                    self._dispatch_update(decoded)
            except Exception as exc:
                log.debug("Could not dispatch a short MTProto update (%s)", type(exc).__name__)
            return
        if cid == 0x78d4dec1:
            try:
                decoded = _require_rx().deserialize_constructor(inner)
                if isinstance(decoded, dict):
                    self._dispatch_updates(decoded)
            except Exception as exc:
                log.debug("Could not dispatch a server updates notification (%s)", type(exc).__name__)
            return
        if cid in {0xf2ebdb4e, 0xe5bdf8de, 0xc32d5b12, 0xc01e857f}:
            try:
                decoded = _require_rx().deserialize_constructor(inner)
                if isinstance(decoded, dict):
                    self._dispatch_update(decoded)
            except Exception as exc:
                log.debug("Could not dispatch an MTProto peer update (%s)", type(exc).__name__)
            return
        if cid in (0xedab447b, 0xa7eff811):
            try:
                bad_msg_id = rm.i64()
                rm.i32()
                code = rm.i32()
                salt = rm.take(8) if cid == 0xedab447b else None
            except (ValueError, struct.error):
                return
            self._handle_bad_message(bad_msg_id, code, inner_id, salt)
            return
        if cid == 0x9ec20908:
            try:
                _first_msg_id = rm.i64()
                _unique_id = rm.i64()
                new_salt = int.from_bytes(rm.take(8), 'little', signed=False)
                self.server_salt = new_salt.to_bytes(8, 'little')
                self._init_done = False
                log.info('New session created, salt=0x%x', new_salt)
            except Exception as exc:
                log.debug("Could not read the new-session notification (%s)", type(exc).__name__)
            return
        if cid in {0xd087663a, 0x985d3abb}:
            try:
                decoded = _require_rx().deserialize_constructor(inner)
                if isinstance(decoded, dict):
                    self._dispatch_update(decoded)
            except Exception as exc:
                log.debug("Could not dispatch a server-side update (%s)", type(exc).__name__)
            return
        if cid == 0x62d6b459:
            return
        try:
            decoded = _require_rx().deserialize_constructor(inner)
            if isinstance(decoded, dict) and str(decoded.get("_", "")).startswith("update"):
                self._dispatch_update(decoded)
                return
        except Exception as exc:
            log.debug("Could not handle the fallback updates notification (%s)", type(exc).__name__)
        log.debug("Unhandled update cid=0x%08x", cid)
        return


    def _parse_auth_result(self, result: bytes) -> dict[str, Any] | None:
        reader = Reader(result)
        try:
            cid = reader.u32()
            if cid not in (0x44747E9A, 0x2EA2C0D4):
                return None
            flags = reader.u32()
            if cid == 0x44747E9A:
                if flags & 1:
                    reader.u32()
                return {"ok": True, "auth_key": self.auth_key or b""}
            if flags & (1 << 1):
                reader.i32()
            if flags & 1:
                reader.i32()
            if flags & (1 << 2):
                reader.tl_bytes()
            user = _parse_user_obj(result[reader.p:])
            if user is None:
                return None
            return {"ok": True, "auth_key": self.auth_key or b"", "user": user}
        except ValueError:
            return None

    def _parse_account_password(self, result: bytes) -> dict[str, Any] | None:
        reader = Reader(result)
        try:
            if reader.u32() != 0x957B50FB:
                return None
            flags = reader.u32()
            out: dict[str, Any] = {
                "ok": True,
                "has_recovery": bool(flags & 1),
                "has_secure_values": bool(flags & (1 << 1)),
                "has_password": bool(flags & (1 << 2)),
            }
            if flags & (1 << 2):
                algo_cid = reader.u32()
                if algo_cid != 0x3A912D4A:
                    return {
                        "ok": False,
                        "error": f"UNSUPPORTED_PASSWORD_ALGO_{algo_cid:x}",
                        "error_message": f"UNSUPPORTED_PASSWORD_ALGO_{algo_cid:x}",
                    }
                salt1 = reader.tl_bytes()
                salt2 = reader.tl_bytes()
                g = reader.i32()
                prime = reader.tl_bytes()
                out["current_algo"] = {"salt1": salt1, "salt2": salt2, "g": g, "p": prime}
                out["srp_B"] = reader.tl_bytes()
                out["srp_id"] = reader.i64()
            if flags & (1 << 3):
                out["hint"] = reader.tl_bytes().decode("utf-8", errors="ignore")
            return out
        except ValueError:
            return None

    def _parse_login_token(self, result: bytes) -> dict[str, Any] | None:
        reader = Reader(result)
        try:
            cid = reader.u32()
            if cid == 0x629F1980:
                expires = reader.i32()
                return {"ok": True, "type": "loginToken", "expires": expires, "token": reader.tl_bytes()}
            if cid == 0x068E9916:
                dc_id = reader.i32()
                return {"ok": True, "type": "loginTokenMigrateTo", "dc_id": dc_id, "token": reader.tl_bytes()}
            if cid == 0x390D5C5E:
                if len(result) - reader.p < 4:
                    return None
                auth_bytes = result[reader.p:]
                parsed = self._parse_auth_result(auth_bytes)
                if parsed:
                    parsed["type"] = "loginTokenSuccess"
                    return parsed
                return {"ok": True, "type": "loginTokenSuccess", "raw": auth_bytes.hex()}
        except ValueError:
            return None
        return None

    def _parse_rpc_result(
        self, result: bytes, *, _depth: int = 0,
        _budget: _mtproto_envelopes.GzipBudget | None = None,
    ) -> dict[str, Any]:
        cid = int.from_bytes(result[:4], "little") if len(result) >= 4 else 0
        while cid == _mtproto_envelopes.GZIP_PACKED:
            try:
                if _depth >= _mtproto_envelopes.MAX_ENVELOPE_DEPTH:
                    raise ValueError("MTProto envelope nesting limit exceeded")
                if _budget is None:
                    _budget = _mtproto_envelopes.GzipBudget()
                reader = Reader(result)
                reader.p = 4
                result = _budget.unpack(reader.tl_bytes())
            except ValueError as exc:
                return {"ok": False, "error": "SCHEMA_DECODE_FAILED", "error_message": str(exc)}
            _depth += 1
            cid = int.from_bytes(result[:4], "little") if len(result) >= 4 else 0
        if cid == 0x2144CA19:
            r = Reader(result)
            r.p = 4
            ec = r.i32()
            em = r.tl_bytes().decode("utf-8", errors="ignore")
            from goygram.errors import rpc_error
            raise rpc_error(ec, em)
        structured_ok = False
        structured: dict[str, Any] | list[object] | None = None
        try:
            deserializer = getattr(rx, "deserialize_constructor", None)
            if deserializer is None:
                raise RuntimeError("structured TL deserializer is unavailable")
            structured = cast(dict[str, Any] | list[object], deserializer(result))
            structured_ok = True
            payload: dict[str, Any] | None = structured.get("result", structured) if isinstance(structured, dict) else None
            if isinstance(payload, dict) and payload.get("_") in {
                "auth.sentCode",
                "auth.sentCodeSuccess",
                "auth.sentCodePaymentRequired",
            }:
                phone_code_hash = payload.get("phone_code_hash")
                if phone_code_hash:
                    return {"ok": True, "phone_code_hash": str(phone_code_hash)}
        except Exception as exc:
            log.debug("Could not decode a sent-code response with native TL (%s)", type(exc).__name__)
        if cid in (0x44747e9a, 0x2ea2c0d4):
            auth = self._parse_auth_result(result)
            if auth is not None:
                return auth
        if cid == 0x957b50fb:
            pwd = self._parse_account_password(result)
            if pwd is not None:
                return pwd
        if cid in (0xf8827ebf, 0xd7cef980, 0x5e002502):
            phone_code_hash = self._parse_phone_code_hash(result)
            if phone_code_hash:
                return {"ok": True, "phone_code_hash": phone_code_hash}
        if cid in (0x629f1980, 0x068e9916, 0x390d5c5e):
            login_token = self._parse_login_token(result)
            if login_token is not None:
                return login_token
        try:
            parsed = structured if structured_ok else _require_rx().deserialize_constructor(result)
            if isinstance(parsed, dict) and parsed.get("_") == "rpc_result":
                return {"ok": True, "result": parsed.get("result", parsed)}
            return {"ok": True, "result": parsed}
        except Exception as exc:
            log.warning("MTProto schema decode failed: %s", exc)
            return {"ok": False, "error": "SCHEMA_DECODE_FAILED", "error_message": str(exc), "raw_result_hex": result[:4096].hex()}

    def _resolve_peer(self, obj:dict[str,Any])->bytes:
        chat_id = obj.get('chat_id') or obj.get('peer')
        access_hash = obj.get('access_hash', 0)
        if chat_id is None:
            return bytes(_require_rx().serialize_constructor('inputPeerSelf', {}))
        if isinstance(chat_id, bytes):
            return chat_id
        if isinstance(chat_id, str):
            if chat_id in ('self', 'me'):
                return bytes(_require_rx().serialize_constructor('inputPeerSelf', {}))
            if chat_id.lstrip('-').isdigit():
                chat_id = int(chat_id)
            else:
                entity = self.entity_usernames.get(chat_id.lstrip("@").casefold())
                if entity is None:
                    raise ValueError('username peer requires explicit entity resolution')
                chat_id = int(entity["id"])
                access_hash = entity.get("access_hash", 0)
                if entity.get("_") in {"channel", "channelForbidden"}:
                    chat_id = -1000000000000 - chat_id
        if isinstance(chat_id, int):
            if chat_id == 0:
                return bytes(_require_rx().serialize_constructor('inputPeerSelf', {}))
            if chat_id > 0:
                if chat_id == getattr(self, 'self_id', None):
                    return bytes(_require_rx().serialize_constructor('inputPeerSelf', {}))
                entity = self.entities.get(("user", chat_id))
                if entity is not None:
                    access_hash = access_hash or entity.get("access_hash", 0)
                    self._entity_touch(("user", chat_id))
                if not access_hash:
                    raise ValueError('user peer requires a non-zero access_hash')
                return bytes(_require_rx().serialize_constructor('inputPeerUser', {'user_id': chat_id, 'access_hash': int(access_hash)}))
            raw = -chat_id
            if raw > 1000000000000:
                channel_id = raw - 1000000000000
                entity = self.entities.get(("chat", channel_id))
                if entity is not None:
                    access_hash = access_hash or entity.get("access_hash", 0)
                    self._entity_touch(("chat", channel_id))
                if not access_hash:
                    raise ValueError('channel peer requires a non-zero access_hash')
                return bytes(_require_rx().serialize_constructor('inputPeerChannel', {'channel_id': channel_id, 'access_hash': int(access_hash)}))
            return bytes(_require_rx().serialize_constructor('inputPeerChat', {'chat_id': raw}))
        return bytes(_require_rx().serialize_constructor('inputPeerSelf', {}))

    async def resolve_peer(self, value: Any) -> bytes:
        if isinstance(value, (bytes, bytearray, memoryview)):
            return bytes(cast(Sequence[int], value))
        obj = cast(dict[str, Any], value) if isinstance(value, dict) else {"chat_id": value}
        chat_id = obj.get("chat_id") or obj.get("peer")
        if isinstance(chat_id, str) and not chat_id.lstrip("-").isdigit() and chat_id not in {"self", "me"}:
            username = chat_id.lstrip("@").casefold()
            entity = self.entity_usernames.get(username)
            if entity is None:
                result = await self.call("contacts.resolveUsername", username=username, api_id=self.api_id)
                self._ingest_entities(result.get("result", result))
                entity = self.entity_usernames.get(username)
            if entity is None:
                raise ValueError('username resolution returned no entity')
        if isinstance(chat_id, str) and chat_id.lstrip("-").isdigit():
            chat_id = int(chat_id)
        if isinstance(chat_id, int) and chat_id > 0 and chat_id != getattr(self, "self_id", None) and not obj.get("access_hash"):
            entity = self.entities.get(("user", chat_id))
            if entity is None:
                refreshed = await self.call(
                    "messages.getDialogs",
                    limit=100,
                    offset_date=0,
                    offset_id=0,
                    offset_peer={"_": "inputPeerEmpty"},
                    hash=0,
                )
                self._ingest_entities(refreshed.get("result", refreshed))
                entity = self.entities.get(("user", chat_id))
            if entity is not None:
                obj = dict(obj)
                obj["access_hash"] = obj.get("access_hash") or entity.get("access_hash", 0)
        return self._resolve_peer(obj)

    async def refresh_channel_hash(self, chat_id: int) -> bool:
        if chat_id >= -1000000000000:
            return False
        channel_id = -1000000000000 - int(chat_id)
        try:
            result = await self._rpc_call("channels.getChannels", id=[{"_": "inputChannel", "channel_id": channel_id, "access_hash": 0}])
        except Exception:
            return False
        body = result.get("result", result)
        if not isinstance(body, dict):
            return False
        self._ingest_entities(cast(dict[str, Any], body))
        entity = self.entities.get(("chat", channel_id))
        return bool(isinstance(entity, dict) and entity.get("access_hash"))

    def _wrap_init_query(self, api_id:int, query:bytes)->bytes:
        if rx is None: raise RuntimeError('rx (goygram.ext) is not available')
        inner = bytes(_require_rx().serialize_method('initConnection', {
            'api_id': api_id,
            'device_model': self.device_model or 'Unknown',
            'system_version': self.system_version or 'Unknown',
            'app_version': self.app_version or '1.0',
            'system_lang_code': self.system_lang_code,
            'lang_pack': self.lang_pack,
            'lang_code': self.lang_code,
            'query': query,
        }))
        return bytes(_require_rx().serialize_method('invokeWithLayer', {
            'layer': self.layer,
            'query': inner,
        }))

    def _norm_act(self, name:str)->str:
        return mtname(name)

    def _takeout_encode(self, v: Any) -> Any:
        if isinstance(v, (list, tuple)):
            return [self._takeout_encode(item) for item in cast(Sequence[object], v)]
        if isinstance(v, dict):
            return {k: self._takeout_encode(x) for k, x in cast(dict[str, object], v).items()}
        if isinstance(v, memoryview):
            return bytes(cast(Sequence[int], v))
        return v

    def _body_fields(self, act: str, obj: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        data: dict[str, Any] = {}
        for k, v in obj.items():
            if k == 'act' or v is None:
                continue
            data[k] = self._takeout_encode(v) if isinstance(v, (dict, list, tuple, memoryview)) else v
        tl_name = self._norm_act(act)
        if tl_name == "auth.sendCode" and "settings" not in data:
            data["settings"] = {"_": "codeSettings", "flags": 0}
        return tl_name, data

    def _build_body(self, act: str, obj: dict[str, Any]) -> bytes:
        tl_name, data = self._body_fields(act, obj)
        return _require_rx().serialize_method(tl_name, data)

    def _parse_new_message(self, data:bytes|dict[str,Any])->dict[str,Any]|None:
        try:
            decoded = data if isinstance(data, dict) else _require_rx().deserialize_constructor(data)
            if not isinstance(decoded, dict):
                return None
            kind = decoded.get("_")
            if kind in {"updateNewMessage", "updateNewChannelMessage", "updateEditMessage", "updateEditChannelMessage"}:
                decoded = cast(dict[str, Any], decoded.get("message", {}))
                kind = decoded.get("_")
            is_out = bool(decoded.get("out"))
            self_id = getattr(self, "self_id", 0) or 0
            if kind == "updateShortSentMessage":
                return {
                    "kind": "msg", "msg_id": decoded["id"], "chat_id": decoded.get("chat_id", self_id),
                    "from_id": self_id, "text": decoded.get("message", ""),
                    "is_me": True, "media": decoded.get("media"), "reply_to": decoded.get("reply_to"),
                }
            if kind == "updateShortMessage":
                peer_id = decoded.get("user_id")
                is_out = is_out or bool(int(decoded.get("flags") or 0) & 2)
                return {
                    "kind": "msg", "msg_id": decoded["id"], "chat_id": peer_id,
                    "from_id": self_id if is_out else peer_id, "text": decoded.get("message", ""),
                    "is_me": is_out or peer_id == self_id,
                }
            if kind == "updateShortChatMessage":
                chat_id = decoded.get("chat_id")
                if not isinstance(chat_id, (int, str)):
                    return None
                return {
                    "kind": "msg", "msg_id": decoded["id"], "chat_id": -int(chat_id),
                    "from_id": self_id if is_out else decoded.get("from_id"), "text": decoded.get("message", ""),
                    "is_me": is_out or decoded.get("from_id") == self_id,
                }
            if kind == "message":
                peer = decoded.get("peer_id", {})
                peer_kind = peer.get("_")
                peer_id = peer.get("user_id") if peer_kind == "peerUser" else peer.get("chat_id") if peer_kind == "peerChat" else peer.get("channel_id")
                if peer_id is None:
                    return None
                chat_id = int(peer_id) if peer_kind == "peerUser" else -int(peer_id) if peer_kind == "peerChat" else -1000000000000 - int(peer_id)
                from_peer: dict[str, int] | int | None = decoded.get("from_id")
                if isinstance(from_peer, dict):
                    from_id = from_peer.get("user_id")
                else:
                    from_id = from_peer if isinstance(from_peer, int) else None
                is_out = is_out or from_id == self_id or (peer_kind == "peerUser" and int(peer_id) == self_id)
                if from_peer is None and peer_kind == "peerUser" and not is_out:
                    from_id = int(peer_id)
                return {
                    "kind": "msg", "msg_id": decoded["id"], "chat_id": chat_id,
                    "from_id": self_id if is_out else from_id, "text": decoded.get("message", ""),
                    "is_me": is_out, "media": decoded.get("media"), "reply_to": decoded.get("reply_to"),
                }
        except Exception as exc:
            log.debug("Could not extract a short-sent message (%s)", type(exc).__name__)
        return None

    def _annotate_short_sent(self, value: Any, chat_id: int | str | None, message_text: str | None) -> None:
        if isinstance(value, list):
            for item in cast(Sequence[object], value):
                self._annotate_short_sent(item, chat_id, message_text)
            return
        if not isinstance(value, dict):
            return
        value = cast(dict[str, Any], value)
        if value.get("_") == "updateShortSentMessage":
            if chat_id is not None:
                value["chat_id"] = chat_id
            if message_text is not None:
                value["message"] = message_text
        for item in value.values():
            self._annotate_short_sent(item, chat_id, message_text)

    async def upload_file(self, source: Any, *, file_name: str | None = None, part_size: int = 524288, progress: Any = None, concurrency: int = 4) -> dict[str, Any]:
        return await _mtproto_files.upload_file(
            self.call, read_upload_part, validate_upload_part_size, source,
            file_name=file_name, part_size=part_size, progress=progress, concurrency=concurrency,
        )

    async def refresh_file_reference(self, source: Any, location: dict[str, Any]) -> dict[str, Any]:
        return await _mtproto_files.refresh_file_reference(
            self.call, self.resolve_peer, self._ingest_entities,
            lambda peer: _require_rx().deserialize_constructor(peer), source, location,
        )

    async def download_file(self, location: Any, destination: Any, *, offset: int = 0, limit: int = 524288, progress: Any = None, media_source: Any = None) -> int:
        return await _mtproto_files.download_file(
            self.call, self.refresh_file_reference, location, destination,
            offset=offset, limit=limit, progress=progress, media_source=media_source,
        )

    def _handle_bad_message(self, bad_id: int, code: int, server_id: int | None, salt: bytes | None) -> None:
        entry = self.pending.pop(bad_id, None)
        self._pending_containers.discard(bad_id)
        if entry is None:
            return
        is_container = isinstance(entry, dict)
        if isinstance(entry, dict):
            requests = [self.pending.pop(msg_id, None) for msg_id in entry["msg_ids"]]
        else:
            requests = [entry]
        active = [req for req in requests if isinstance(req, tuple) and not req[0].done()]
        if not active:
            return
        if salt is not None:
            self.server_salt = salt
            self._init_done = False
        elif code in (16, 17) and server_id is not None and server_id > 0 and server_id & 1:
            retryable: list[_PendingRequest] = []
            for req in active:
                fut = req[0]
                if fut in self._clock_retried:
                    fut.set_exception(ConnectionError(f"MTProto clock correction retry failed (code={code})"))
                    fut.exception()
                else:
                    self._clock_retried.add(fut)
                    retryable.append(req)
            active = retryable
            if not active:
                return
            if self.msg_ids.synchronize(server_id):
                self._renew_clock_session()
            log.info("MTProto corrected the clock and will retry %d rejected message(s)", len(active))
        else:
            for req in active:
                fut = req[0]
                fut.set_exception(ConnectionError(f"bad_msg_notification code={code}"))
                fut.exception()
            return
        new_ids = [self.msg_ids.next() for _ in active]
        for msg_id, req in zip(new_ids, active):
            self.pending[msg_id] = req
            if len(req) == 4:
                self._retry_msg_ids[req[0]] = msg_id
        if is_container:
            container_id = self.msg_ids.next()
            self.pending[container_id] = {"type": "container", "msg_ids": new_ids}
            self._pending_containers.add(container_id)
            self._spawn_background(self._resend_container(container_id, [req[1] for req in active], new_ids), "goygram-mt-resend-container")
        else:
            self._spawn_background(self._resend(new_ids[0], active[0][1]), "goygram-mt-resend")

    def _renew_clock_session(self) -> None:
        self.session_id = secrets.token_bytes(8)
        self.seq = 0
        self._init_done = False
        self.msg_ids.new_session()
        self._seen_server_msg_ids.clear()
        self._server_msg_order.clear()
        self._pending_acks.clear()
        for entry in self.pending.values():
            if isinstance(entry, tuple) and not entry[0].done():
                entry[0].set_exception(ConnectionClosedError("MTProto session changed after clock correction"))
                entry[0].exception()
        self.pending.clear()
        self._pending_containers.clear()

    async def send_container(self, calls: list[tuple[str, dict[str, Any]]]) -> int:
        if not 1 <= len(calls) <= 1024:
            raise ValueError("a container requires 1–1024 messages")
        await self.ensure_auth_key()
        auth_key, writer = self.auth_key, self.wr
        if auth_key is None or writer is None:
            raise ConnectionClosedError("MTProto transport is not ready")
        loop = asyncio.get_running_loop()
        saved = [dict(kw, act=act) for act, kw in calls]
        first_api_id = next((int(kw["api_id"]) for _, kw in calls if kw.get("api_id")), self.api_id)
        if first_api_id is not None:
            self.api_id = first_api_id
        start = self.seq
        sub_ids = [self.msg_ids.next() for _ in calls]
        container_id = self.msg_ids.next()
        packet, initialized = self._build_container_packet(auth_key, container_id, sub_ids, saved)
        for req, obj in zip(sub_ids, saved):
            self.pending[req] = (loop.create_future(), obj)
        self.pending[container_id] = {"type": "container", "msg_ids": sub_ids}
        self._pending_containers.add(container_id)
        try:
            writer.write(packet)
            self.seq = start + len(sub_ids)
            if initialized:
                self._init_done = True
            await writer.drain()
        except BaseException:
            self.pending.pop(container_id, None)
            self._pending_containers.discard(container_id)
            for req in sub_ids:
                entry = self.pending.pop(req, None)
                if isinstance(entry, tuple) and not entry[0].done():
                    entry[0].cancel()
            raise
        return container_id

    def _build_container_packet(self, auth_key: bytes, container_id: int, sub_ids: list[int], saved: list[dict[str, Any]]) -> tuple[bytes, bool]:
        bodies = [self._build_body(obj["act"], obj) for obj in saved]
        initialized = not self._init_done and bool(self.api_id)
        if initialized and self.api_id is not None:
            bodies[0] = self._wrap_init_query(self.api_id, bodies[0])
        start = self.seq
        body = build_msg_container([(req, (start + offset) * 2 + 1, chunk) for offset, (req, chunk) in enumerate(zip(sub_ids, bodies))])
        return self._pack_encrypted(auth_key, container_id, (start + len(sub_ids)) * 2, body), initialized

    def _pack_encrypted(self, auth_key: bytes, msg_id: int, seq_no: int, body: bytes) -> bytes:
        padding_len = 12 + (-(32 + len(body) + 12) % 16)
        padding = secrets.token_bytes(padding_len)
        return _require_rx().mtproto_seal(auth_key, self._authorization_key_id(auth_key), self.server_salt, self.session_id, msg_id, seq_no, body, padding)

    async def _resend_container(self, container_msg_id:int, saved_objs:list[dict[str,Any]], sub_msg_ids:list[int])->None:
        try:
            await self.ensure_auth_key()
            if container_msg_id not in self._pending_containers:
                return
            auth_key, writer = self.auth_key, self.wr
            if auth_key is None or writer is None:
                raise ConnectionClosedError("MTProto transport is not ready")
            packet, initialized = self._build_container_packet(auth_key, container_msg_id, sub_msg_ids, saved_objs)
            writer.write(packet)
            self.seq += len(sub_msg_ids)
            if initialized:
                self._init_done = True
            await writer.drain()
        except Exception as e:
            log.error("MTProto container resend failed: %s", type(e).__name__)
            self.pending.pop(container_msg_id, None)
            self._pending_containers.discard(container_msg_id)
            for sub_id in sub_msg_ids:
                entry = self.pending.pop(sub_id, None)
                if entry is None:
                    continue
                if isinstance(entry, tuple):
                    fut = entry[0]
                    if not fut.done():
                        fut.set_exception(e)

    async def _resend(self, msg_id:int, obj:dict[str,Any])->None:
        entry = self.pending.get(msg_id)
        if not isinstance(entry, tuple) or entry[0].done():
            return
        try:
            await self.send(obj, req_msg_id=msg_id)
        except Exception as e:
            log.error("MTProto resend failed: %s", type(e).__name__)
            entry = self.pending.pop(msg_id, None)
            if isinstance(entry, tuple):
                fut = entry[0]
                if not fut.done():
                    fut.set_exception(e)

    async def send(self, obj:dict[str,Any], req_msg_id:int|None=None)->int:
        if self.auth_key is None or not self.auth_ready.is_set():
            await self.ensure_auth_key()
        native = _require_rx()
        act = obj.get('act', '')
        if not isinstance(act, str):
            raise TypeError("act must be a string")
        api_id = obj.get('api_id') or self.api_id
        if api_id is not None:
            self.api_id = int(api_id)
        is_ack = act == "msgs_ack"
        if not is_ack and (self._init_done or not self.api_id):
            auth_key = self.auth_key
            writer = self.wr
            if auth_key is None or writer is None:
                raise ConnectionClosedError("MTProto transport is not ready")
            method, fields = self._body_fields(act, obj)
            msg_id = req_msg_id if req_msg_id is not None else self.msg_ids.next()
            pkt = native.mtproto_seal_rpc(auth_key, self._authorization_key_id(auth_key), self.server_salt, self.session_id, msg_id, self.seq * 2 + 1, method, fields, secrets.token_bytes(27))
            self.seq += 1
            log.debug("[TX] >>> %s bytes", len(pkt))
            writer.write(pkt)
            await writer.drain()
            return msg_id
        body = native.serialize_constructor("msgs_ack", {"msg_ids": obj["msg_ids"]}) if is_ack else self._build_body(act, obj)
        if not is_ack and not self._init_done and self.api_id:
            body = self._wrap_init_query(self.api_id, body)
            self._init_done = True
        msg_id=req_msg_id if req_msg_id is not None else self.msg_ids.next()
        seq_no = self.seq * 2
        if not is_ack:
            seq_no += 1
            self.seq += 1
        auth_key = self.auth_key
        writer = self.wr
        if auth_key is None or writer is None:
            raise ConnectionClosedError("MTProto transport is not ready")
        pkt = self._pack_encrypted(auth_key, msg_id, seq_no, body)
        log.debug("[TX] >>> %s bytes", len(pkt))
        writer.write(pkt); await writer.drain()
        return msg_id

    async def close(self) -> None:
        async with self._close_lock:
            self.stop_ev.set()
            reader, keepalive = self.reader_task, self._keepalive_task
            self._keepalive_task = None
            if reader is not asyncio.current_task():
                self.reader_task = None
            await self._cancel_tasks(reader, keepalive, *self._background_tasks)
            self._flush_cursor()
            writer = self.wr
            self.wr = None; self.rd = None
            self.buf.clear()
            self._pending_acks.clear()
            self.auth_ready.clear()
            for entry in self.pending.values():
                if isinstance(entry, tuple):
                    future = entry[0]
                    if not future.done():
                        future.cancel()
            self.pending.clear()
            self._pending_containers.clear()
            self._retry_msg_ids.clear()
            self._key_id_source = None
            self._key_id_value = b""
            if writer is not None:
                writer.close()
                with suppress(Exception):
                    await writer.wait_closed()
            if hasattr(self, "_dc_senders"):
                senders = list(self._dc_senders.values())
                self._dc_senders.clear()
                await asyncio.gather(*(sender.close() for sender in senders), return_exceptions=True)

    async def ensure_reader(self) -> None:
        task = self.reader_task
        if task is not None and not task.done():
            return
        async with self._reader_lock:
            if self._close_lock.locked():
                raise ConnectionClosedError("MTProto transport is closing")
            if self.reader_task is None or self.reader_task.done():
                self.stop_ev.clear()
                self.reader_task = asyncio.create_task(self.spin(), name="goygram-mt-reader")
                self.reader_task.add_done_callback(self._observe_task)

    async def start(self) -> None:
        if self.auth_key is None:
            await self.ensure_auth_key()
        await self.ensure_reader()

    async def _rpc_call(self, act:str, **kw:Any)->dict[str,Any]:
        if self.auth_key is None:
            await self.ensure_auth_key()
        await self.ensure_reader()
        loop = asyncio.get_running_loop()
        fut:asyncio.Future[dict[str,Any]] = loop.create_future()
        req_msg_id = self.msg_ids.next()
        dispatch_chat_id = kw.pop("_dispatch_chat_id", None)
        dispatch_message_text = kw.pop("_dispatch_message_text", None)
        obj = kw
        obj['act'] = act
        self.pending[req_msg_id] = (fut, obj, dispatch_chat_id, dispatch_message_text)
        try:
            await self.send(obj, req_msg_id=req_msg_id)
            timer = loop.call_later(_RPC_TIMEOUT, _expire_rpc, fut)
            try:
                return await fut
            finally:
                timer.cancel()
        except TimeoutError:
            raise TimeoutError(f"no response for act={act} msg_id={req_msg_id}")
        finally:
            pending_id = self._retry_msg_ids.pop(fut, req_msg_id)
            pending_entry = self.pending.get(pending_id)
            if isinstance(pending_entry, tuple) and pending_entry[0] is fut:
                self.pending.pop(pending_id, None)
            if not fut.done():
                fut.cancel()

    async def _auth_check_password_flow(self, password:str, api_id:int)->dict[str,Any]:
        state = await self._rpc_call('account.getPassword')
        if not state.get("ok", True):
            return state
        if not state.get("has_password"):
            return {"ok": False, "error": "PASSWORD_NOT_ENABLED", "error_message": "PASSWORD_NOT_ENABLED"}
        algo = state.get("current_algo")
        srp_b = state.get("srp_B")
        srp_id = state.get("srp_id")
        if not isinstance(algo, dict) or not isinstance(srp_b, (bytes, bytearray)) or srp_id is None:
            return {"ok": False, "error": "INVALID_PASSWORD_STATE", "error_message": "INVALID_PASSWORD_STATE"}
        try:
            srp_id, a_pub, m1 = await asyncio.to_thread(compute_password_check, state, password)
        except Exception as exc:
            import traceback; traceback.print_exc()
            return {"ok": False, "error": "PASSWORD_SRP_BUILD_FAILED", "error_message": str(exc)}
        from goygram.protocol.tl_core import u32, i64, tl_bytes
        srp = u32(0xd27ff082) + i64(srp_id) + tl_bytes(a_pub) + tl_bytes(m1)
        return await self._rpc_call('auth.checkPassword', password=srp)

    def _check_is_bot(self) -> bool:
        session = getattr(self, "session", None)
        session_data = getattr(session, "data", {}) if isinstance(getattr(session, "data", None), dict) else {}
        if session is not None and getattr(session, "is_bot", False):
            return True
        if getattr(self, "is_bot", False):
            return True
        if bool(session_data.get("is_bot")) or bool(session_data.get("bot_token")) or bool(getattr(self, "bot_token", None)):
            return True
        return False

    async def _open_dc(self, dc_id: int, endpoint: Any) -> "MTNet":
        cached = (self.dc_auth_keys or {}).get(int(dc_id))
        sender = _AuxSender(
            endpoint.host,
            endpoint.port,
            None,
            None,
            proxy=self.proxy_url,
            app_name=self.app_name,
            app_version=self.app_version,
            device_model=self.device_model,
            system_version=self.system_version,
            system_lang_code=self.system_lang_code,
            lang_pack=self.lang_pack,
            lang_code=self.lang_code,
        )
        session = getattr(self, "session", None)
        session_data = getattr(session, "data", {}) if isinstance(getattr(session, "data", None), dict) else {}
        api_id = getattr(self, "api_id", None) or session_data.get("api_id")
        if api_id is not None:
            sender.api_id = int(api_id)
        sender.api_hash = getattr(self, "api_hash", None) or session_data.get("api_hash")
        sender.bot_token = getattr(self, "bot_token", None) or session_data.get("bot_token")
        sender.session = session
        sender.layer = self.layer
        if isinstance(cached, dict) and cached.get("key"):
            sender.auth_key = cached["key"]
            sender.server_salt = cached.get("salt") or b"\x00" * 8
        try:
            await sender.ensure_auth_key()
            await sender.ensure_reader()
            if isinstance(cached, dict) and cached.get("key"):
                return sender
            export = await self.call("auth.exportAuthorization", dc_id=int(dc_id), _on_dc=True)
            body: dict[str, Any] = cast(dict[str, Any], export.get("result")) if isinstance(export.get("result"), dict) else export
            export_id = body.get("id")
            export_bytes = body.get("bytes")
            if isinstance(export_bytes, str):
                try:
                    export_bytes = bytes.fromhex(export_bytes)
                except ValueError:
                    export_bytes = None
            if not isinstance(export_id, int) or not isinstance(export_bytes, (bytes, bytearray)):
                raise RuntimeError("auth.exportAuthorization returned no usable payload")
            await sender.call("auth.importAuthorization", id=int(export_id), bytes=bytes(export_bytes), _on_dc=True)
            if not getattr(self, "dc_auth_keys", None):
                self.dc_auth_keys = {}
            auth_key = sender.auth_key
            if auth_key is None:
                raise RuntimeError("DC authorization produced no auth key")
            self.dc_auth_keys[int(dc_id)] = {"key": auth_key, "salt": sender.server_salt}
            self.entity_cache_dirty = True
        except BaseException:
            with suppress(Exception):
                await sender.close()
            raise
        hook = getattr(self, "entity_flush_hook", None)
        if callable(hook):
            try:
                hook()
            except Exception as error:
                log.debug("MTProto auxiliary session persistence hook failed: %s", type(error).__name__)
        return sender

    async def call_dc(self, dc_id: int, act: str, **kw: Any) -> dict[str, Any]:
        from goygram.dc_fetcher import get_dynamic_dc_config, pick_reachable_dc_async
        dc_id = int(dc_id)
        if not hasattr(self, "_dc_senders"):
            self._dc_senders: dict[int, MTNet] = {}
            self._dc_locks: dict[int, asyncio.Lock] = {}
        visited: set[int] = set()
        while True:
            visited.add(dc_id)
            endpoint = await pick_reachable_dc_async(get_dynamic_dc_config(), preferred_dc=dc_id)
            if endpoint.host == self.host and endpoint.port == self.port:
                return await self.call(act, _on_dc=True, **kw)
            try:
                return await self._call_aux_dc(dc_id, endpoint, act, kw)
            except GoyGramError as exc:
                migration = _parse_migrate(exc)
                if migration is None:
                    raise
                scope, target = migration
                if scope == "home" and target == self._preferred_dc:
                    return await self.call(act, _on_dc=True, **kw)
                if target in visited or len(visited) >= 4:
                    raise
                if scope == "home" and self._check_is_bot():
                    await self._switch_home_dc(target)
                    return await self.call(act, _on_dc=True, **kw)
                dc_id = target

    async def _call_aux_dc(self, dc_id: int, endpoint: Any, act: str, kw: dict[str, Any]) -> dict[str, Any]:
        lock = self._dc_locks.setdefault(dc_id, asyncio.Lock())
        for attempt in range(2):
            async with lock:
                sender = self._dc_senders.get(dc_id)
                if sender is None or sender.wr is None:
                    sender = await self._open_dc(dc_id, endpoint)
                    self._dc_senders[dc_id] = sender
            try:
                return await sender.call(act, _on_dc=True, **kw)
            except GoyGramError as exc:
                if _parse_migrate(exc) is not None or not isinstance(exc, RPCError) or exc.code != 401 or attempt:
                    raise
            async with lock:
                if self._dc_senders.get(dc_id) is sender:
                    self._dc_senders.pop(dc_id, None)
                    self.dc_auth_keys.pop(dc_id, None)
                    self._entity_cache_maybe_flush()
                    await sender.close()
        raise RuntimeError("call_dc failed after retries")

    async def _switch_home_dc(self, dc_id: int) -> None:
        from goygram.dc_fetcher import get_dynamic_dc_config, pick_reachable_dc_async
        endpoint = await pick_reachable_dc_async(get_dynamic_dc_config(), preferred_dc=int(dc_id))
        if endpoint.host == self.host and endpoint.port == self.port:
            return
        await self.close()
        self.stop_ev.clear()
        self.host, self.port = endpoint.host, endpoint.port
        self._preferred_dc = int(dc_id)
        self.auth_key = None
        self.seq = 0
        self._init_done = False
        self.session_id = secrets.token_bytes(8)
        self._seen_server_msg_ids.clear()
        self._server_msg_order.clear()
        await self.boot()
        await self.ensure_auth_key()
        await self.ensure_reader()
        if self._check_is_bot():
            session = getattr(self, "session", None)
            session_data = getattr(session, "data", {}) if isinstance(getattr(session, "data", None), dict) else {}
            api_id = getattr(self, "api_id", None) or session_data.get("api_id")
            api_hash = getattr(self, "api_hash", None) or session_data.get("api_hash")
            bot_token = getattr(self, "bot_token", None) or session_data.get("bot_token")
            if api_id and api_hash and bot_token:
                await self.call(
                    "auth.importBotAuthorization",
                    flags=0,
                    api_id=int(api_id),
                    api_hash=str(api_hash),
                    bot_auth_token=str(bot_token),
                    _on_dc=True,
                )
        self._persist_home_dc(dc_id)

    def _persist_home_dc(self, dc_id: int) -> None:
        session = getattr(self, "session", None)
        if session is not None and isinstance(getattr(session, "data", None), dict):
            session.data["dc"] = int(dc_id)
            auth_key: object = self.auth_key
            if auth_key:
                session.data["auth_key"] = self._session_value(auth_key)
            server_salt: object = self.server_salt
            if server_salt:
                session.data["server_salt"] = self._session_value(server_salt)
        hook = getattr(self, "entity_flush_hook", None)
        if callable(hook):
            try:
                hook()
            except Exception as error:
                log.debug("MTProto home session persistence hook failed: %s", type(error).__name__)

    @staticmethod
    def _session_value(value: object) -> object:
        return value.hex() if isinstance(value, (bytes, bytearray)) else value

    async def call(self, act:str, **kw:Any)->dict[str,Any]:
        normalized = self._norm_act(act)
        on_dc = bool(kw.pop("_on_dc", False))
        target_dc = kw.pop("_dc", None)
        if not on_dc:
            if target_dc is None:
                target_dc = _inline_dc(kw)
            if target_dc is not None:
                return await self.call_dc(int(target_dc), act, **kw)
        retry_budget = int(kw.pop("retry", 3))
        dispatch_chat_id = kw.pop("_dispatch_chat_id", None)
        dispatch_message_text = kw.pop("_dispatch_message_text", None)
        takeout_id = kw.pop("takeout_id", None)
        if normalized.startswith("account.initTakeoutSession") or normalized == "invokeWithTakeout":
            takeout_id = None
        if takeout_id is not None:
            from goygram import ext as _ext
            inner = {k: v for k, v in kw.items() if k not in ("_dispatch_chat_id", "_dispatch_message_text")}
            inner = {k: self._takeout_encode(v) for k, v in inner.items()}
            inner_body = bytes(_ext.serialize_method(normalized, inner))
            payload = {"takeout_id": int(takeout_id), "query": inner_body}
            if dispatch_chat_id is not None:
                payload["_dispatch_chat_id"] = dispatch_chat_id
            if dispatch_message_text is not None:
                payload["_dispatch_message_text"] = dispatch_message_text
            return await self._rpc_call("invokeWithTakeout", **payload)
        if normalized.startswith("messages.") and "peer" in kw and not isinstance(kw["peer"], (bytes, bytearray, memoryview, dict)):
            kw = dict(kw)
            kw["peer"] = await self.resolve_peer(kw["peer"])
        if normalized == 'auth.checkPassword' and 'srp_id' not in kw and 'password' in kw and isinstance(kw['password'], str):
            return await self._auth_check_password_flow(kw['password'], int(kw.get('api_id', 0)))
        attempt = 0
        rehash_done = False
        while True:
            try:
                if dispatch_chat_id is not None:
                    kw["_dispatch_chat_id"] = dispatch_chat_id
                if dispatch_message_text is not None:
                    kw["_dispatch_message_text"] = dispatch_message_text
                return await self._rpc_call(act, **kw)
            except FloodWaitError as exc:
                if attempt >= retry_budget:
                    raise
                attempt += 1
                await asyncio.sleep(max(1, min(int(exc.seconds), 300)))
            except ChannelNotFoundError:
                chat_id = _peer_channel_id(kw.get("peer"))
                if rehash_done or on_dc or attempt >= retry_budget or chat_id is None:
                    raise
                if not await self.refresh_channel_hash(chat_id):
                    raise
                rehash_done = True
                attempt += 1
                kw = dict(kw)
                kw["peer"] = await self.resolve_peer(chat_id)
                continue
            except GoyGramError as exc:
                if on_dc or attempt >= retry_budget:
                    raise
                kind = _parse_migrate(exc)
                if kind is None:
                    raise
                attempt += 1
                kw.pop("_dispatch_chat_id", None)
                kw.pop("_dispatch_message_text", None)
                if kind[0] == "home":
                    await self._switch_home_dc(kind[1])
                    continue
                return await self.call_dc(kind[1], act, **kw)

    async def _connect(self) -> None:
        from goygram.dc_fetcher import get_dynamic_dc_config, pick_reachable_dc_async
        if self._preferred_dc is not None:
            try:
                dc_map = get_dynamic_dc_config()
                selected = await pick_reachable_dc_async(dc_map, preferred_dc=self._preferred_dc)
                self.host, self.port = selected.host, selected.port
            except Exception as exc:
                log.debug("Could not select a reachable fallback data center (%s)", type(exc).__name__)
        self._init_done = False
        self.auth_ready.clear()
        await self.ensure_auth_key()

    async def _keepalive_loop(self) -> None:
        current = asyncio.current_task()
        while not self.stop_ev.is_set():
            try:
                await asyncio.sleep(30.0)
                if self.stop_ev.is_set() or self._keepalive_task is not current:
                    return
                await self._rpc_call("ping", ping_id=secrets.randbits(63))
            except asyncio.CancelledError:
                raise
            except Exception as error:
                log.debug("MTProto keepalive failed: %s", type(error).__name__)
            if self._keepalive_task is not current:
                return

    async def _read_native_batch(self) -> None:
        reader = self.rd
        if reader is None:
            raise ConnectionError("MTProto transport is not ready")
        decoder = _require_rx().mtproto_open_frames
        while True:
            if len(self.buf) >= 4 and _frame_payload_length(self.buf) <= len(self.buf) - 4:
                data = bytes(self.buf)
            else:
                raw = await reader.read(65536)
                if not raw:
                    self._log_socket_close()
                    raise ConnectionError("mt socket closed")
                if self.buf or len(raw) < 4 or _frame_payload_length(raw) > len(raw) - 4:
                    self.buf.extend(raw)
                    continue
                data = raw
            key = self.auth_key
            if key is None:
                raise ConnectionError("MTProto auth key is not ready")
            consumed, frames, rejected = decoder(data, key, self._authorization_key_id(key), self.session_id)
            self.buf.clear()
            if consumed < len(data):
                self.buf.extend(memoryview(data)[consumed:])
            if rejected:
                log.warning("MTProto rejected %d invalid packet(s)", rejected)
            if not consumed:
                continue
            self._deliver_native_frames(frames)
            return

    def _deliver_native_frames(self, frames: list[tuple[int, int, int | None, bool, bytes]]) -> None:
        bus = self.bus
        events: list[dict[str, Any]] | None = [] if type(bus) is Bus and bus.q.maxsize <= 0 else None
        previous, self._rx_events = self._rx_events, events
        try:
            for message_id, seq, request_id, qr_prefix, body in frames:
                if request_id is None:
                    session_id = self.session_id
                    self._consume_message(body, message_id, seq)
                    if self.session_id != session_id:
                        break
                elif self._track_message(message_id, seq, 0xf35c6d01):
                    if qr_prefix or b"\x91\xe6\x4f\x56" in body:
                        self.qr_update_ev.set()
                    self._finish_rpc(request_id, body)
        finally:
            self._flush_received_events(bus, previous, events)

    def _flush_received_events(self, bus: Any, previous: list[dict[str, Any]] | None, events: list[dict[str, Any]] | None) -> None:
        self._rx_events = previous
        if events:
            if previous is not None:
                previous.extend(events)
            else:
                try:
                    for event in events:
                        bus.q.put_nowait({"src": "mt", "data": event})
                except asyncio.QueueShutDown:
                    pass

    async def spin(self) -> None:
        await self.auth_ready.wait()
        keepalive = asyncio.create_task(self._keepalive_loop(), name="goygram-mt-keepalive")
        self._keepalive_task = keepalive
        keepalive.add_done_callback(self._observe_task)
        try:
            await self._read_loop()
        finally:
            if self._keepalive_task is keepalive:
                self._keepalive_task = None
                await self._cancel_tasks(keepalive)

    async def _read_loop(self) -> None:
        backoff = 1.0
        max_backoff = 60.0
        while not self.stop_ev.is_set():
            try:
                await self._read_native_batch()
                while self._pending_acks:
                    msg_ids = list(self._pending_acks)[:8192]
                    await self.send({"act": "msgs_ack", "msg_ids": msg_ids})
                    self._pending_acks.difference_update(msg_ids)
                backoff = 1.0
            except ConnectionError as exc:
                log.error("MTProto connection lost (%s, buffered=%d, pending=%d), reconnecting in %.1fs", type(exc).__name__, len(self.buf), len(self.pending), backoff)
                for entry in self.pending.values():
                    if isinstance(entry, tuple):
                        fut = entry[0]
                        if not fut.done():
                            fut.set_exception(ConnectionClosedError("MTProto connection lost"))
                        try:
                            fut.exception()
                        except (asyncio.CancelledError, asyncio.InvalidStateError):
                            pass
                self.pending.clear()
                self._pending_containers.clear()
                self._retry_msg_ids.clear()
                try:
                    if self.wr:
                        self.wr.close()
                except Exception as exc:
                    log.debug("Could not close the previous MTProto socket (%s)", type(exc).__name__)
                self.wr = None
                self.rd = None
                self.buf.clear()
                await asyncio.sleep(backoff)
                if self.stop_ev.is_set():
                    break
                try:
                    await self._connect()
                    backoff = 1.0
                    self._spawn_background(self._post_reconnect_recovery(), "goygram-mt-reconnect-recovery")
                except Exception as e:
                    log.error("MTProto reconnect failed: %s", type(e).__name__)
                    backoff = min(backoff * 2, max_backoff)
                    continue
            except Exception as exc:
                log.debug("MTProto packet handling failed: %s", type(exc).__name__)
                await asyncio.sleep(0.1)


class _AuxSender(MTNet):
    def _dispatch_update(self, update: Any) -> None:
        return

    def _dispatch_updates(self, result: Any) -> None:
        return

    async def _post_reconnect_recovery(self) -> None:
        return
