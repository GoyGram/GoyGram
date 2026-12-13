# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations
import asyncio
import json
import logging
import os
import secrets
import struct
import time
from collections import deque
from contextlib import suppress
from hashlib import sha1
from pathlib import Path
from collections.abc import Callable, Coroutine, Sequence
from typing import Any, Literal, TYPE_CHECKING, TypedDict, cast
from weakref import WeakSet
from goygram.errors import (
    ChannelNotFoundError,
    ConnectionClosedError,
    FileReferenceExpiredError as FileReferenceExpiredError,
    FloodWaitError,
    GoyGramError,
    RPCError,
)
from goygram import ext as rx
from goygram.api.types import mtname
from goygram.core.bus import Bus
from goygram.protocol.srp import compute_password_check
from goygram.protocol.tl_core import MsgIdGen, Reader
from goygram.transports._mtproto_auth import TELEGRAM_RSA_KEYS as TELEGRAM_RSA_KEYS
from goygram.transports import (
    _mtproto_cursor,
    _mtproto_entities,
    _mtproto_envelopes,
    _mtproto_files,
    _mtproto_proxy,
    _mtproto_routing,
    _mtproto_updates,
)
from goygram.transports._mtproto_proxy import ProxyCfg as ProxyCfg
from goygram.transports._mtproto_engine import NativeStream
from goygram.transports._mtproto_routing import (
    inline_dc as _inline_dc,
    parse_migrate as _parse_migrate,
    peer_channel_id as _peer_channel_id,
)
from goygram.transports.upload import read_upload_part, validate_upload_part_size

log = logging.getLogger("goygram.mtproto")
_RPC_TIMEOUT = 30.0
_TCP_CONNECT_TIMEOUT = 10.0
_SERVER_MESSAGE_WINDOW = 4096
_EMPTY_FIELDS: dict[str, Any] = {}


def _expire_rpc(future: asyncio.Future[dict[str, Any]]) -> None:
    if not future.done():
        future.set_exception(TimeoutError())


class _PendingContainer(TypedDict):
    type: Literal["container"]
    msg_ids: list[int]


if TYPE_CHECKING:
    _RpcFuture = asyncio.Future[dict[str, Any]]
    _PendingRequest = (
        tuple[_RpcFuture, dict[str, Any]] | tuple[_RpcFuture, dict[str, Any], int | str | None, str | None]
    )
    _PendingEntry = _PendingRequest | _PendingContainer
    _Cursor = dict[str, int | dict[int, int]]
else:
    _RpcFuture = object
    _PendingRequest = object
    _PendingEntry = object
    _Cursor = object


class MTNet:
    def __init__(
        self,
        host: str,
        port: int,
        bus: Any,
        key: bytes | None = None,
        iv: bytes | None = None,
        *,
        proxy: str | None = None,
        app_name: str | None = None,
        app_version: str | None = None,
        device_model: str | None = None,
        system_version: str | None = None,
        system_lang_code: str = "en",
        lang_pack: str = "",
        lang_code: str = "en",
        cursor_path: str | Path | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.bus = bus
        self.key = key
        self.iv = iv
        self.proxy_url = proxy
        self.app_name = app_name
        self.app_version = app_version
        self.device_model = device_model
        self.system_version = system_version
        self.system_lang_code = system_lang_code
        self.lang_pack = lang_pack
        self.lang_code = lang_code
        self.wr: NativeStream | None = None
        self._rpc_slots = asyncio.Semaphore(256)
        self.stop_ev = asyncio.Event()
        self.seq = 0
        self.pending: dict[int, _PendingEntry] = {}
        self._pending_containers: set[int] = set()
        self._retry_msg_ids: dict[asyncio.Future[dict[str, Any]], int] = {}
        self._clock_retried: WeakSet[asyncio.Future[dict[str, Any]]] = WeakSet()
        self._key_id_source: bytes | None = None
        self._key_id_value = b""
        self.msg_ids = MsgIdGen()
        self.auth_key: bytes | None = None
        self.server_salt: bytes = b"\x00" * 8
        self.session_id = secrets.token_bytes(8)
        self._seen_server_msg_ids: set[int] = set()
        self._server_msg_order: deque[int] = deque()
        self._pending_acks: set[int] = set()
        self._ack_timer: asyncio.TimerHandle | None = None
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
                    self.cursor = {
                        key: int(value)
                        for key, value in cast(dict[str, int], loaded).items()
                        if key in {"pts", "qts", "date", "seq"}
                    }
                    channels = cast(dict[str, Any], loaded).get("channels")
                    if isinstance(channels, dict):
                        self.cursor["channels"] = {
                            int(key): int(value) for key, value in cast(dict[str, int], channels).items()
                        }
            except (OSError, TypeError, ValueError):
                self.cursor = {}
        self.auth_ready = asyncio.Event()
        self.qr_update_ev = asyncio.Event()
        self._init_done = False
        self.api_id: int | None = None
        self.api_hash: str | None = None
        self.bot_token: str | None = None
        self.session: Any | None = None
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
        self.secret_update_hook: Callable[[dict[str, Any]], bool] | None = None
        self.call_update_hook: Callable[[dict[str, Any]], bool] | None = None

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
        if _mtproto_cursor.save_cursor(path, self.cursor):
            self._cursor_dirty = False

    def pick(self, obj: dict[str, Any], *keys: str) -> Any:
        for key in keys:
            if key in obj:
                return obj[key]
        return None

    def proxy_cfg(self) -> ProxyCfg | None:
        return _mtproto_proxy.read_proxy_config(self.proxy_url)

    async def boot(self) -> None:
        if self.wr is not None and not self.wr.closed:
            return
        px = self.proxy_cfg()
        stream = NativeStream(rx._MTConnection, self.host, self.port, px, self._preferred_dc)
        async with asyncio.timeout(_TCP_CONNECT_TIMEOUT + 0.5):
            await stream.start()
        self.wr = stream

    def _authorization_key_id(self, key: bytes) -> bytes:
        if key is not self._key_id_source:
            self._key_id_value = sha1(key).digest()[-8:]
            self._key_id_source = key
        return self._key_id_value

    async def ensure_auth_key(self) -> None:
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

        stream = self.wr
        if stream is None:
            raise ConnectionClosedError("MTProto transport is not ready")
        keys = {fp: key.to_bytes(256, "big") for fp, key in TELEGRAM_RSA_KEYS.items()}
        ready = asyncio.Event()
        exchange = stream.link.authorize(keys, stream.dc, stream.loop.call_soon_threadsafe, ready.set)
        try:
            async with asyncio.timeout(_RPC_TIMEOUT + 0.5):
                await ready.wait()
            self.auth_key, self.server_salt, stamp = exchange.finish()
            stream.sync_route()
            if stamp:
                seed_message_clock(stamp)
        except BaseException:
            stream.close()
            raise
        self._init_done = False

    def emit_update(self, event: dict[str, Any]) -> None:
        self._emit_update(event)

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
        update_type = str(update.get("_", "unknown"))
        if (
            self.secret_update_hook is not None
            and update_type
            in {
                "updateEncryption",
                "updateNewEncryptedMessage",
                "updateEncryptedMessagesRead",
                "updateEncryptedChatTyping",
            }
            and self.secret_update_hook(update)
        ):
            return
        if (
            self.call_update_hook is not None
            and update_type
            in {
                "updatePhoneCall",
                "updatePhoneCallSignalingData",
                "updateGroupCall",
                "updateGroupCallParticipants",
                "updateGroupCallConnection",
                "updateGroupCallChainBlocks",
                "updateGroupCallEncryptedMessage",
            }
            and self.call_update_hook(update)
        ):
            return
        if update_type == "updateChannelTooLong":
            channel_id = update.get("channel_id")
            if isinstance(channel_id, int):
                if isinstance(update.get("pts"), int):
                    self._update_channel_pts(channel_id, update["pts"])
                self._spawn_background(self._recover_channel_difference(channel_id), "goygram-mt-channel-recovery")
            return
        if update_type in {
            "updateNewChannelMessage",
            "updateEditChannelMessage",
            "updateDeleteChannelMessages",
            "updateReadChannelInbox",
            "updatePinnedChannelMessages",
            "updateChannelMessageViews",
        } and isinstance(update.get("channel_id"), int):
            if isinstance(update.get("pts"), int):
                self._update_channel_pts(update["channel_id"], update["pts"])
        if update_type in {
            "updateNewMessage",
            "updateNewChannelMessage",
            "updateEditMessage",
            "updateEditChannelMessage",
            "updateShortMessage",
            "updateShortChatMessage",
            "updateShortSentMessage",
        }:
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
        self._emit_update(_mtproto_updates.normalize_update(update, update_type))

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
            self._dispatch_recovered_messages(recovered, "updateNewMessage")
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
        if str(result.get("_", "")).startswith("update") and not str(result.get("_", "")).startswith("updates."):
            self._dispatch_update(result)

    def _dispatch_recovered_messages(self, messages: list[dict[str, Any] | None], update_type: str) -> None:
        for message in messages:
            if not isinstance(message, dict):
                continue
            parsed = self._parse_new_message(message)
            if parsed is None:
                continue
            parsed["update_type"] = update_type
            parsed["raw_update"] = message
            self._emit_update(parsed)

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
                result = await self.call(
                    "updates.getChannelDifference", channel=peer, filter=filter_ctor, pts=pts, limit=100, force=force
                )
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
                self._dispatch_recovered_messages(messages, "updateNewChannelMessage")
            other: list[object] | None = result.get("other_updates")
            if isinstance(other, list):
                for update in other:
                    self._dispatch_update(update)
            if ctor != "updates.channelDifference" or not result.get("pending_updates", []):
                return
            if isinstance(new_pts, int):
                pts = new_pts

    def _ingest_entities(self, result: dict[str, Any]) -> None:
        if _mtproto_entities.ingest_entities(result, self.entities, self.entity_usernames):
            self._entity_cache_maybe_flush()

    def _entity_keep_fields(self, entity: dict[str, Any]) -> dict[str, Any]:
        return _mtproto_entities.keep_entity_fields(entity)

    def _entity_touch(self, key: tuple[str, int]) -> None:
        self._entity_atime[key] = time.monotonic()

    def snapshot_entity_cache(self) -> dict[str, Any]:
        return _mtproto_entities.snapshot_entity_cache(self.entities, self._entity_keep_fields)

    def merge_entity_cache(self, old: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
        return _mtproto_entities.merge_entity_cache(old, new)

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

    def _track_message(self, inner_id: int, seq: int, cid: int) -> bool:
        if seq & 1:
            self._pending_acks.add(inner_id)
        seen = self._seen_server_msg_ids
        if inner_id in seen:
            return cid == 0x73F1F8DC
        order = self._server_msg_order
        if len(order) == _SERVER_MESSAGE_WINDOW:
            seen.remove(order.popleft())
        seen.add(inner_id)
        order.append(inner_id)
        return True

    def _finish_rpc(
        self,
        req_msg_id: int,
        result: Any,
        *,
        _depth: int = 0,
        _budget: _mtproto_envelopes.GzipBudget | None = None,
    ) -> None:
        entry = self.pending.pop(req_msg_id, None)
        if not isinstance(entry, tuple):
            return
        fut = entry[0]
        if fut.done():
            return
        try:
            if isinstance(result, GoyGramError):
                raise result
            if isinstance(result, bytes):
                parsed = (
                    self._parse_rpc_result(result)
                    if _budget is None
                    else self._parse_rpc_result(result, _depth=_depth, _budget=_budget)
                )
            else:
                parsed = {"ok": True, "result": result}
            dispatch_chat_id = entry[2] if len(entry) > 2 else None
            dispatch_message_text = entry[3] if len(entry) > 3 else None
            if dispatch_chat_id is not None or dispatch_message_text is not None:
                self._annotate_short_sent(parsed, dispatch_chat_id, dispatch_message_text)
            self._dispatch_updates(parsed.get("result") if len(parsed) == 2 and parsed.get("ok") is True else parsed)
            fut.set_result(parsed)
            if self._pending_containers:
                for container_id in tuple(self._pending_containers):
                    container = self.pending.get(container_id)
                    if not isinstance(container, dict) or all(
                        sub_id not in self.pending for sub_id in container["msg_ids"]
                    ):
                        self.pending.pop(container_id, None)
                        self._pending_containers.discard(container_id)
        except GoyGramError as exc:
            fut.set_exception(exc)
        except Exception as exc:
            fut.set_exception(exc)
        return

    def _consume_message(
        self,
        inner: bytes,
        inner_id: int | None = None,
        seq: int = 0,
        *,
        _depth: int = 0,
        _budget: _mtproto_envelopes.GzipBudget | None = None,
        _tracked: bool = False,
    ) -> None:
        if len(inner) < 4 or len(inner) % 4:
            return
        cid = struct.unpack_from("<I", inner)[0]
        if inner_id is not None and not _tracked and not self._track_message(inner_id, seq, cid):
            return
        if b"\x91\xe6\x4f\x56" in inner:
            self.qr_update_ev.set()
        if cid == 0xF35C6D01:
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
            self._consume_envelope(cid, inner, inner_id, seq, _depth, _budget)
            return
        self._consume_constructor(cid, inner, inner_id)

    def _consume_envelope(
        self,
        cid: int,
        inner: bytes,
        inner_id: int | None,
        seq: int,
        _depth: int,
        _budget: _mtproto_envelopes.GzipBudget | None,
    ) -> None:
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
                unpacked,
                inner_id,
                seq,
                _depth=_depth + 1,
                _budget=budget,
                _tracked=inner_id is not None,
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

    def _consume_constructor(self, cid: int, inner: bytes, inner_id: int | None) -> None:
        if cid == 0x62D6B459:
            return
        if cid in (0xEDAB447B, 0xA7EFF811):
            reader = Reader(inner)
            reader.p = 4
            try:
                bad_msg_id = reader.i64()
                reader.i32()
                code = reader.i32()
                salt = reader.take(8) if cid == 0xEDAB447B else None
            except (ValueError, struct.error):
                return
            self._handle_bad_message(bad_msg_id, code, inner_id, salt)
            return
        if cid == 0x9EC20908:
            reader = Reader(inner)
            reader.p = 4
            try:
                _first_msg_id = reader.i64()
                _unique_id = reader.i64()
                new_salt = int.from_bytes(reader.take(8), "little", signed=False)
                self.server_salt = new_salt.to_bytes(8, "little")
                self._init_done = False
                log.info("New session created, salt=0x%x", new_salt)
            except Exception as exc:
                log.debug("Could not read the new-session notification (%s)", type(exc).__name__)
            return
        try:
            decoded = rx.deserialize_constructor(inner)
        except Exception as exc:
            log.debug("Unhandled constructor cid=0x%08x (%s)", cid, type(exc).__name__)
            return
        if not isinstance(decoded, dict):
            return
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
        log.debug("Unhandled update cid=0x%08x", cid)

    def _parse_rpc_result(
        self,
        result: bytes,
        *,
        _depth: int = 0,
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
        try:
            parsed = rx.deserialize_constructor(result)
        except Exception as exc:
            log.warning("MTProto schema decode failed: %s", exc)
            return {
                "ok": False,
                "error": "SCHEMA_DECODE_FAILED",
                "error_message": str(exc),
                "raw_result_hex": result[:4096].hex(),
            }
        if isinstance(parsed, dict):
            raw_payload = parsed.get("result", parsed) if parsed.get("_") == "rpc_result" else parsed
            if isinstance(raw_payload, dict):
                payload = cast(dict[str, Any], raw_payload)
                kind = payload.get("_")
                if kind in {"auth.sentCode", "auth.sentCodeSuccess", "auth.sentCodePaymentRequired"}:
                    phone_code_hash = payload.get("phone_code_hash")
                    if phone_code_hash:
                        return {"ok": True, "phone_code_hash": str(phone_code_hash)}
                elif kind == "auth.authorization":
                    user = payload.get("user")
                    if isinstance(user, dict):
                        return {"ok": True, "auth_key": self.auth_key or b"", "user": cast(dict[str, Any], user)}
                elif kind == "auth.authorizationSignUpRequired":
                    return {"ok": True, "auth_key": self.auth_key or b""}
                elif kind == "account.password":
                    out: dict[str, Any] = {
                        "ok": True,
                        "has_recovery": bool(payload.get("has_recovery")),
                        "has_secure_values": bool(payload.get("has_secure_values")),
                        "has_password": bool(payload.get("has_password")),
                    }
                    if out["has_password"]:
                        raw_algo = payload.get("current_algo")
                        if not isinstance(raw_algo, dict):
                            algo_name = type(raw_algo).__name__
                            return {
                                "ok": False,
                                "error": f"UNSUPPORTED_PASSWORD_ALGO_{algo_name}",
                                "error_message": f"UNSUPPORTED_PASSWORD_ALGO_{algo_name}",
                            }
                        algo = cast(dict[str, Any], raw_algo)
                        if algo.get("_") != "passwordKdfAlgoSHA256SHA256PBKDF2HMACSHA512iter100000SHA256ModPow":
                            algo_name = algo.get("_")
                            return {
                                "ok": False,
                                "error": f"UNSUPPORTED_PASSWORD_ALGO_{algo_name}",
                                "error_message": f"UNSUPPORTED_PASSWORD_ALGO_{algo_name}",
                            }
                        out["current_algo"] = algo
                        out["srp_B"] = payload.get("srp_B")
                        out["srp_id"] = payload.get("srp_id")
                    if "hint" in payload:
                        out["hint"] = payload["hint"]
                    return out
                elif kind == "auth.loginToken":
                    return {
                        "ok": True,
                        "type": "loginToken",
                        "expires": payload.get("expires"),
                        "token": payload.get("token"),
                    }
                elif kind == "auth.loginTokenMigrateTo":
                    return {
                        "ok": True,
                        "type": "loginTokenMigrateTo",
                        "dc_id": payload.get("dc_id"),
                        "token": payload.get("token"),
                    }
                elif kind == "auth.loginTokenSuccess":
                    raw_auth = payload.get("authorization")
                    if isinstance(raw_auth, dict):
                        auth_dict = cast(dict[str, Any], raw_auth)
                        auth_user = auth_dict.get("user")
                        if isinstance(auth_user, dict):
                            return {
                                "ok": True,
                                "type": "loginTokenSuccess",
                                "auth_key": self.auth_key or b"",
                                "user": cast(dict[str, Any], auth_user),
                            }
                    return {"ok": True, "type": "loginTokenSuccess", "auth_key": self.auth_key or b""}
            if parsed.get("_") == "rpc_result":
                return {"ok": True, "result": raw_payload}
        return {"ok": True, "result": parsed}

    def _resolve_peer(self, obj: dict[str, Any]) -> bytes:
        return _mtproto_routing.resolve_cached_peer(
            obj,
            self.entities,
            self.entity_usernames,
            getattr(self, "self_id", None),
            self._entity_touch,
            rx,
        )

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
                raise ValueError("username resolution returned no entity")
        if isinstance(chat_id, str) and chat_id.lstrip("-").isdigit():
            chat_id = int(chat_id)
        if (
            isinstance(chat_id, int)
            and chat_id > 0
            and chat_id != getattr(self, "self_id", None)
            and not obj.get("access_hash")
        ):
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
            result = await self._rpc_call(
                "channels.getChannels", id=[{"_": "inputChannel", "channel_id": channel_id, "access_hash": 0}]
            )
        except Exception:
            return False
        body = result.get("result", result)
        if not isinstance(body, dict):
            return False
        self._ingest_entities(cast(dict[str, Any], body))
        entity = self.entities.get(("chat", channel_id))
        return bool(isinstance(entity, dict) and entity.get("access_hash"))

    def _wrap_init_query(self, api_id: int, query: bytes) -> bytes:
        inner = bytes(
            rx.serialize_method(
                "initConnection",
                {
                    "api_id": api_id,
                    "device_model": self.device_model or "Unknown",
                    "system_version": self.system_version or "Unknown",
                    "app_version": self.app_version or "1.0",
                    "system_lang_code": self.system_lang_code,
                    "lang_pack": self.lang_pack,
                    "lang_code": self.lang_code,
                    "query": query,
                },
            )
        )
        return bytes(
            rx.serialize_method(
                "invokeWithLayer",
                {
                    "layer": self.layer,
                    "query": inner,
                },
            )
        )

    def _norm_act(self, name: str) -> str:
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
        tl_name = self._norm_act(act)
        if len(obj) == 1 and "act" in obj:
            if tl_name == "auth.sendCode":
                return tl_name, {"settings": {"_": "codeSettings", "flags": 0}}
            return tl_name, _EMPTY_FIELDS
        data: dict[str, Any] = {}
        for k, v in obj.items():
            if k in {"act", "_disk_block"} or v is None:
                continue
            data[k] = self._takeout_encode(v) if isinstance(v, (dict, list, tuple, memoryview)) else v
        if tl_name == "auth.sendCode" and "settings" not in data:
            data["settings"] = {"_": "codeSettings", "flags": 0}
        return tl_name, data

    def _build_body(self, act: str, obj: dict[str, Any]) -> bytes:
        tl_name, data = self._body_fields(act, obj)
        return rx.serialize_method(tl_name, data)

    def _parse_new_message(self, data: bytes | dict[str, Any]) -> dict[str, Any] | None:
        try:
            decoded = data if isinstance(data, dict) else rx.deserialize_constructor(data)
            if not isinstance(decoded, dict):
                return None
            return _mtproto_updates.normalize_message(decoded, getattr(self, "self_id", 0) or 0)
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

    def native_disk_factory(self) -> Any:
        return rx._DiskFile if isinstance(self.wr, NativeStream) else None

    async def upload_file(
        self,
        source: Any,
        *,
        file_name: str | None = None,
        part_size: int = 524288,
        progress: Any = None,
        concurrency: int = 4,
    ) -> dict[str, Any]:
        if self.native_disk_factory() is not None and isinstance(source, (str, os.PathLike)):
            from goygram.transports.charged import charged_upload

            if not 1 <= concurrency <= 16:
                raise ValueError("concurrency must be between 1 and 16")
            return await charged_upload(
                self, source, file_name=file_name, part_size=part_size, progress=progress, connections=concurrency
            )
        return await _mtproto_files.upload_file(
            self.call,
            read_upload_part,
            validate_upload_part_size,
            source,
            file_name=file_name,
            part_size=part_size,
            progress=progress,
            concurrency=concurrency,
        )

    async def refresh_file_reference(self, source: Any, location: dict[str, Any]) -> dict[str, Any]:
        return await _mtproto_files.refresh_file_reference(
            self.call,
            self.resolve_peer,
            self._ingest_entities,
            lambda peer: rx.deserialize_constructor(peer),
            source,
            location,
        )

    async def download_file(
        self,
        location: Any,
        destination: Any,
        *,
        offset: int = 0,
        limit: int = 524288,
        progress: Any = None,
        media_source: Any = None,
    ) -> int:
        return await _mtproto_files.download_file(
            self.call,
            self.refresh_file_reference,
            location,
            destination,
            offset=offset,
            limit=limit,
            progress=progress,
            media_source=media_source,
            native=self.native_disk_factory(),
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
            self._spawn_background(
                self._resend_container(container_id, [req[1] for req in active], new_ids), "goygram-mt-resend-container"
            )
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
        self._cancel_ack_timer()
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
            self.seq = start + len(sub_ids)
            if initialized:
                self._init_done = True
            await writer.enqueue(packet, tuple(sub_ids))
        except BaseException:
            self.seq = start
            self.pending.pop(container_id, None)
            self._pending_containers.discard(container_id)
            for req in sub_ids:
                entry = self.pending.pop(req, None)
                if isinstance(entry, tuple) and not entry[0].done():
                    entry[0].cancel()
            raise
        return container_id

    def _build_container_packet(
        self, auth_key: bytes, container_id: int, sub_ids: list[int], saved: list[dict[str, Any]]
    ) -> tuple[Any, bool]:
        if self.wr is None:
            raise ConnectionClosedError("MTProto transport is not ready")
        init = self._wrap_init_query(self.api_id, b"") if self.api_id and not self._init_done else b""
        calls = [(req, *self._body_fields(obj["act"], obj)) for req, obj in zip(sub_ids, saved)]
        frame = self.wr.link.container(
            auth_key,
            self._authorization_key_id(auth_key),
            self.server_salt,
            self.session_id,
            container_id,
            self.seq,
            calls,
            init,
        )
        return frame, bool(init)

    async def _resend_container(
        self, container_msg_id: int, saved_objs: list[dict[str, Any]], sub_msg_ids: list[int]
    ) -> None:
        try:
            await self.ensure_auth_key()
            if container_msg_id not in self._pending_containers:
                return
            auth_key, writer = self.auth_key, self.wr
            if auth_key is None or writer is None:
                raise ConnectionClosedError("MTProto transport is not ready")
            packet, initialized = self._build_container_packet(auth_key, container_msg_id, sub_msg_ids, saved_objs)
            self.seq += len(sub_msg_ids)
            if initialized:
                self._init_done = True
            await writer.enqueue(packet, tuple(sub_msg_ids))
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

    async def _resend(self, msg_id: int, obj: dict[str, Any]) -> None:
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

    async def send(self, obj: dict[str, Any], req_msg_id: int | None = None) -> int:
        if self.auth_key is None or not self.auth_ready.is_set():
            await self.ensure_auth_key()
        act = obj.get("act", "")
        if not isinstance(act, str):
            raise TypeError("act must be a string")
        api_id = obj.get("api_id") or self.api_id
        if api_id is not None:
            self.api_id = int(api_id)
        is_ack = act == "msgs_ack"
        stream, auth_key = self.wr, self.auth_key
        if stream is None or auth_key is None:
            raise ConnectionClosedError("MTProto transport is not ready")
        method, fields = (act, obj) if is_ack else self._body_fields(act, obj)
        msg_id = req_msg_id if req_msg_id is not None else self.msg_ids.next()
        init = (
            self._wrap_init_query(self.api_id, b"")
            if self.api_id and not self._init_done and act not in {"ping", "msgs_ack"}
            else b""
        )
        disk = bool(obj.get("_disk_block"))
        track_id = msg_id if msg_id in self.pending else None
        if not stream.lock.locked():
            seq_no = self.seq * 2 + int(not is_ack)
            pending = stream.try_submit_rpc(
                auth_key,
                self._authorization_key_id(auth_key),
                self.server_salt,
                self.session_id,
                msg_id,
                seq_no,
                method,
                fields,
                init,
                track_id,
                disk,
            )
            if not is_ack:
                self.seq += 1
            if init:
                self._init_done = True
            if pending is not None:
                frame, serial = pending
                await stream.enqueue_pending(frame, serial, (track_id,) if track_id is not None else (), disk)
            return msg_id
        frame = stream.link.rpc(
            auth_key,
            self._authorization_key_id(auth_key),
            self.server_salt,
            self.session_id,
            msg_id,
            self.seq * 2 + int(not is_ack),
            method,
            fields,
            init,
        )
        if not is_ack:
            self.seq += 1
        if init:
            self._init_done = True
        await stream.enqueue(frame, (track_id,) if track_id is not None else (), disk)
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
            self.wr = None
            self._pending_acks.clear()
            self._cancel_ack_timer()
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

    async def _rpc_call(self, act: str, **kw: Any) -> dict[str, Any]:
        async with self._rpc_slots:
            return await self._run_rpc(act, kw)

    async def _run_rpc(self, act: str, kw: dict[str, Any]) -> dict[str, Any]:
        if self.auth_key is None:
            await self.ensure_auth_key()
        task = self.reader_task
        if task is None or task.done():
            await self.ensure_reader()
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        req_msg_id = self.msg_ids.next()
        dispatch_chat_id = kw.pop("_dispatch_chat_id", None)
        dispatch_message_text = kw.pop("_dispatch_message_text", None)
        obj = kw
        obj["act"] = act
        self.pending[req_msg_id] = (fut, obj, dispatch_chat_id, dispatch_message_text)
        try:
            stream = self.wr
            auth_key = self.auth_key
            if (
                isinstance(stream, NativeStream)
                and auth_key is not None
                and self.auth_ready.is_set()
                and not stream.lock.locked()
                and "api_id" not in obj
                and (self._init_done or not self.api_id or act in {"ping", "msgs_ack"})
            ):
                method, fields = self._body_fields(act, obj)
                disk = bool(obj.get("_disk_block"))
                pending = stream.try_submit_rpc(
                    auth_key,
                    self._authorization_key_id(auth_key),
                    self.server_salt,
                    self.session_id,
                    req_msg_id,
                    self.seq * 2 + 1,
                    method,
                    fields,
                    b"",
                    req_msg_id,
                    disk,
                )
                self.seq += 1
                if pending is not None:
                    frame, serial = pending
                    await stream.enqueue_pending(frame, serial, (req_msg_id,), disk)
            else:
                await self.send(obj, req_msg_id=req_msg_id)
            timer = loop.call_later(_RPC_TIMEOUT, _expire_rpc, fut)
            try:
                return await fut
            finally:
                timer.cancel()
        except TimeoutError:
            if isinstance(self.wr, NativeStream):
                self.wr.timed_out(self._retry_msg_ids.get(fut, req_msg_id))
            raise TimeoutError(f"no response for act={act} msg_id={req_msg_id}")
        finally:
            pending_id = self._retry_msg_ids.pop(fut, req_msg_id)
            if isinstance(self.wr, NativeStream) and pending_id in self.wr.inflight:
                self.wr.forget(pending_id)
            pending_entry = self.pending.get(pending_id)
            if isinstance(pending_entry, tuple) and pending_entry[0] is fut:
                self.pending.pop(pending_id, None)
            if not fut.done():
                fut.cancel()

    async def _auth_check_password_flow(self, password: str, api_id: int) -> dict[str, Any]:
        state = await self._rpc_call("account.getPassword")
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
            import traceback

            traceback.print_exc()
            return {"ok": False, "error": "PASSWORD_SRP_BUILD_FAILED", "error_message": str(exc)}
        from goygram.protocol.tl_core import u32, i64, tl_bytes

        srp = u32(0xD27FF082) + i64(srp_id) + tl_bytes(a_pub) + tl_bytes(m1)
        return await self._rpc_call("auth.checkPassword", password=srp)

    def _check_is_bot(self) -> bool:
        session = getattr(self, "session", None)
        session_data = getattr(session, "data", {}) if isinstance(getattr(session, "data", None), dict) else {}
        if session is not None and getattr(session, "is_bot", False):
            return True
        if getattr(self, "is_bot", False):
            return True
        if (
            bool(session_data.get("is_bot"))
            or bool(session_data.get("bot_token"))
            or bool(getattr(self, "bot_token", None))
        ):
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
            body: dict[str, Any] = (
                cast(dict[str, Any], export.get("result")) if isinstance(export.get("result"), dict) else export
            )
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

    async def call(self, act: str, **kw: Any) -> dict[str, Any]:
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
        if (
            normalized.startswith("messages.")
            and "peer" in kw
            and not isinstance(kw["peer"], (bytes, bytearray, memoryview, dict))
        ):
            kw = dict(kw)
            kw["peer"] = await self.resolve_peer(kw["peer"])
        if (
            normalized == "auth.checkPassword"
            and "srp_id" not in kw
            and "password" in kw
            and isinstance(kw["password"], str)
        ):
            return await self._auth_check_password_flow(kw["password"], int(kw.get("api_id", 0)))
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

    async def _read_engine(self, stream: NativeStream) -> None:
        key = self.auth_key
        if key is None:
            raise ConnectionError("MTProto auth key is not ready")
        session = self.session_id
        kind, data = await stream.receive_batch(key, self._authorization_key_id(key), session)
        if kind == "lost":
            for msg_id in stream.lost(data):
                entry = self.pending.pop(msg_id, None)
                if isinstance(entry, tuple) and not entry[0].done():
                    entry[0].set_exception(ConnectionClosedError("MTProto delivery unconfirmed"))
                    if len(entry) == 2:
                        entry[0].exception()
            for container_id in tuple(self._pending_containers):
                group = self.pending.get(container_id)
                if isinstance(group, dict) and not any(mid in self.pending for mid in group["msg_ids"]):
                    self.pending.pop(container_id, None)
                    self._pending_containers.discard(container_id)
            return
        if kind == "ready":
            self._spawn_background(self._post_reconnect_recovery(), "goygram-mt-reconnect-recovery")
            return
        if kind == "error":
            raise ConnectionError(f"MTProto transport error {data}")
        if kind == "rejected":
            log.warning("MTProto rejected %d invalid packet(s)", data)
            return
        if kind != "messages":
            raise ConnectionError("unexpected MTProto network event")
        events, rejected = data
        if rejected:
            log.warning("MTProto rejected %d invalid packet(s)", rejected)
        bus = self.bus
        queued: list[dict[str, Any]] | None = [] if type(bus) is Bus and bus.q.maxsize <= 0 else None
        previous, self._rx_events = self._rx_events, queued
        try:
            for msg_id, seq, req, cid, qr, value in events:
                if self.session_id != session:
                    break
                if not self._track_message(msg_id, seq, 0xF35C6D01 if req is not None else cid):
                    continue
                if qr:
                    self.qr_update_ev.set()
                if req is not None:
                    stream.forget(req, completed=True)
                    if cid == 0x2144CA19 and isinstance(value, tuple):
                        from goygram.errors import rpc_error

                        code, message = cast(tuple[int, str], value)
                        self._finish_rpc(req, rpc_error(code, message))
                    else:
                        self._finish_rpc(req, value)
                elif cid in (0xEDAB447B, 0xA7EFF811):
                    bad_id, code, salt = value
                    stream.forget(bad_id)
                    self._handle_bad_message(bad_id, code, msg_id, salt)
                elif cid == 0x9EC20908 and isinstance(value, int):
                    self.server_salt = value.to_bytes(8, "little")
                    self._init_done = False
                elif isinstance(value, bytes):
                    self._consume_constructor(cid, value, msg_id)
                elif isinstance(value, dict):
                    obj = cast(dict[str, Any], value)
                    name = str(obj.get("_", ""))
                    if name == "pong":
                        pong_id = int(obj["msg_id"])
                        stream.forget(pong_id, completed=True, ping=True)
                        self._finish_rpc(pong_id, obj)
                    elif name in {"updates", "updatesCombined", "updateShort", "updatesTooLong"}:
                        self._dispatch_updates(obj)
                    elif name.startswith("update"):
                        self._dispatch_update(obj)
        finally:
            self._flush_received_events(bus, previous, queued)

    async def _read_native_batch(self) -> None:
        if self.wr is None:
            raise ConnectionError("MTProto transport is not ready")
        await self._read_engine(self.wr)

    def _flush_received_events(
        self, bus: Any, previous: list[dict[str, Any]] | None, events: list[dict[str, Any]] | None
    ) -> None:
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

    def _reset_lost_connection(self) -> None:
        for entry in self.pending.values():
            if isinstance(entry, tuple):
                future = entry[0]
                if not future.done():
                    future.set_exception(ConnectionClosedError("MTProto connection lost"))
                try:
                    future.exception()
                except (asyncio.CancelledError, asyncio.InvalidStateError):
                    pass
        self.pending.clear()
        self._pending_containers.clear()
        self._retry_msg_ids.clear()
        self._cancel_ack_timer()
        try:
            if self.wr:
                self.wr.close()
        except Exception as exc:
            log.debug("Could not close the previous MTProto socket (%s)", type(exc).__name__)
        self.wr = None

    def _cancel_ack_timer(self) -> None:
        if self._ack_timer is not None:
            self._ack_timer.cancel()
            self._ack_timer = None

    def _schedule_acks(self) -> None:
        if not self._pending_acks or self._ack_timer is not None or self.stop_ev.is_set():
            return
        self._ack_timer = asyncio.get_running_loop().call_later(0.02, self._on_ack_timer)

    def _on_ack_timer(self) -> None:
        self._ack_timer = None
        if not self._pending_acks or self.stop_ev.is_set():
            return
        stream = self.wr
        auth_key = self.auth_key
        if isinstance(stream, NativeStream) and auth_key is not None and not stream.closed and not stream.lock.locked():
            while self._pending_acks:
                msg_ids = list(self._pending_acks)[:8192]
                pending = stream.try_submit_rpc(
                    auth_key,
                    self._authorization_key_id(auth_key),
                    self.server_salt,
                    self.session_id,
                    self.msg_ids.next(),
                    self.seq * 2,
                    "msgs_ack",
                    {"msg_ids": msg_ids},
                    b"",
                    None,
                    False,
                )
                self._pending_acks.difference_update(msg_ids)
                if pending is not None:
                    frame, serial = pending
                    self._spawn_background(stream.enqueue_pending(frame, serial), "goygram-mt-ack")
                    if self._pending_acks:
                        self._schedule_acks()
                    return
            return
        self._spawn_background(self._flush_acks(), "goygram-mt-ack")

    async def _flush_acks(self) -> None:
        while self._pending_acks and not self.stop_ev.is_set():
            msg_ids = list(self._pending_acks)[:8192]
            await self.send({"act": "msgs_ack", "msg_ids": msg_ids})
            self._pending_acks.difference_update(msg_ids)

    async def _read_loop(self) -> None:
        backoff = 1.0
        max_backoff = 60.0
        while not self.stop_ev.is_set():
            try:
                await self._read_native_batch()
                if len(self._pending_acks) >= 64:
                    self._cancel_ack_timer()
                    await self._flush_acks()
                elif self._pending_acks:
                    self._schedule_acks()
                backoff = 1.0
            except ConnectionError as exc:
                log.error(
                    "MTProto connection lost (%s, pending=%d), reconnecting in %.1fs",
                    type(exc).__name__,
                    len(self.pending),
                    backoff,
                )
                self._reset_lost_connection()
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
