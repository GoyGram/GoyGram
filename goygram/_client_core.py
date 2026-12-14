# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import asyncio
import hashlib
import inspect
import os
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Awaitable, Callable
from typing import Any, TYPE_CHECKING, cast, overload

from goygram._client_parts import conversations as _conversations
from goygram._client_parts import messages as _messages
from goygram._client_parts import message_content as _message_content
from goygram._client_parts import moderation as _moderation
from goygram._client_parts import chats as _chats
from goygram._client_parts import polls as _polls
from goygram._client_parts import stories as _stories
from goygram._client_parts import history as _history
from goygram._client_parts.context import HandlerGroup as _HandlerGroup, UsingContext as _UsingCtx
from goygram._client_parts.common import find_ctor, is_filter
from goygram._client_parts.persistence import EntityPersistence, await_entity_io
from goygram._client_iterators import _DialogIter, _HistoryIter, _SearchIter
from goygram._client_media import ClientMedia
from goygram._entity_cache import EntityCache
from goygram.api.methods import BotAPI
from goygram.api.types import camel, is_hidden_bot_method, mtname
from goygram.core.bus import Bus
from goygram.core.disp import Disp, HookList
from goygram.core.fsm import FSMEngine
from goygram.types.obj import Obj
from goygram.logging import get_logger
from goygram.security import bootstrap_session
from goygram.utils import parse_decimal_int, print_methods

if TYPE_CHECKING:
    from contextvars import ContextVar
    from goygram.core.disp import Middleware
    from goygram.core.fsm import AsyncStorage
    from goygram.calls import Call, CallManager, GroupCall, RtmpStream
    from goygram.filters import Filter, FilterLike
    from goygram.secret import SecretManager
    from goygram.session import Session
    from goygram.transports.botapi import BotNet
    from goygram.transports.mtproto import MTNet

Fn = Callable[["Obj"], Awaitable[Any]]
CbFn = Fn
PollFn = Fn
MemFn = Fn
InlineFn = Fn


async def _call(fn: Callable[..., Any], *args: Any, **kw: Any) -> Any:
    out = fn(*args, **kw)
    if inspect.iscoroutinefunction(fn) or asyncio.iscoroutine(out):
        return await out
    return out


@dataclass(frozen=True)
class BotCfg:
    """Configuration for the HTTP Bot API transport."""

    token: str
    timeout: int = 25
    base: str = "https://api.telegram.org"
    webhook_url: str | None = None
    webhook_host: str = "127.0.0.1"
    webhook_port: int = 8080
    webhook_path: str = "/telegram/webhook"
    webhook_secret_token: str | None = None
    webhook_max_body: int = 1024 * 1024
    webhook_drop_pending_updates: bool = False
    webhook_delete_on_close: bool = False
    offset_path: str | None = None
    trust_env: bool = True
    dev_validate: bool = False


@dataclass(frozen=True)
class MtCfg:
    """Endpoint and optional transport key material for MTProto."""

    host: str
    port: int
    key: bytes | None = None
    iv: bytes | None = None


@dataclass(frozen=True)
class AppCfg:
    """Transports and event queue capacity for the runtime."""

    bot: BotCfg | None = None
    mt: MtCfg | None = None
    bus_max: int = 0


class AppCore(EntityPersistence, ClientMedia):
    """Runtime for transport routing, update dispatch and Telegram operations."""

    _transport_override: ContextVar[str | None] | None = None

    def __init__(
        self,
        cfg: AppCfg,
        api_id: int | str | None = None,
        api_hash: str | None = None,
        session_name: str = "default",
        *,
        session: Any | None = None,
        default_transport: str = "auto",
        proxy: str | None = None,
        app_name: str | None = None,
        app_version: str | None = None,
        device_model: str | None = None,
        system_version: str | None = None,
        system_lang_code: str = "en",
        lang_pack: str = "",
        lang_code: str = "en",
        fsm_backend: Any | None = None,
        fsm_on_change: Callable[[list[dict[str, Any]]], Any] | None = None,
        intake: str = "auto",
        offline_schema: bool = False,
        fsm_storage: AsyncStorage | None = None,
        dispatch_workers: int = 1,
        dispatch_max_pending: int = 0,
    ) -> None:
        self.cfg = cfg
        self.bus = Bus(cfg.bus_max)
        self.bot: BotNet | None = None
        self.mt: MTNet | None = None
        self.api: BotAPI | None = None
        self._mt_rpc: Callable[..., Awaitable[dict[str, Any]]] | None = None
        self.self_id: int | None = None
        self._me_cache: dict[str, Any] | None = None
        self.chat_cache = EntityCache()
        self.user_cache = EntityCache()
        self._error_handlers: list[Callable[[Obj, Exception], Awaitable[None] | None]] = []
        if cfg.bot:
            self.bot = self._new_bot_transport(cfg.bot)
            self.api = BotAPI(self.bot)
        self.fsm = FSMEngine(backend=fsm_backend, on_change=fsm_on_change, storage=fsm_storage)
        self.disp = Disp(self, self.bus, workers=dispatch_workers, max_pending=dispatch_max_pending)
        if dispatch_workers > 1:
            from contextvars import ContextVar

            self._transport_override = ContextVar("goygram_transport", default=None)
        self.conversation_waiters: dict[
            tuple[int | str, int | str | None], tuple[asyncio.Future[Obj], _conversations.ConversationFilter | None]
        ] = {}
        self.hook: list[Fn] = HookList()
        self.edit_hook: list[Fn] = HookList()
        self.update_hook: list[Fn] = HookList()
        self.cb_hook: list[CbFn] = HookList()
        self.inline_hook: list[InlineFn] = HookList()
        self.poll_hook: list[PollFn] = HookList()
        self.member_hook: list[MemFn] = HookList()
        self.secret_request_hook: list[Fn] = HookList()
        self.secret_msg_hook: list[Fn] = HookList()
        self.secret_read_hook: list[Fn] = HookList()
        self.secret_screenshot_hook: list[Fn] = HookList()
        self.secret_update_hook: list[Fn] = HookList()
        self._secret: SecretManager | None = None
        self.call_request_hook: list[Fn] = HookList()
        self.call_update_hook: list[Fn] = HookList()
        self.group_call_update_hook: list[Fn] = HookList()
        self.group_call_participant_hook: list[Fn] = HookList()
        self._calls: CallManager | None = None
        self.stop_ev = asyncio.Event()
        self.log = get_logger("goygram.app")
        self.api_id = api_id
        self.api_hash = api_hash
        self.session_name = session_name
        self.bot_token = cfg.bot.token if cfg.bot else None
        self.default_transport = default_transport
        self.session = self._coerce_session(session, session_name)
        self._entity_cache_timer: asyncio.TimerHandle | None = None
        self._entity_cache_task: asyncio.Task[None] | None = None
        self._entity_cache_lock = asyncio.Lock()
        self._entity_cache_closing = False
        self.intake = str(intake)
        if cfg.mt:
            from goygram.transports.mtproto import MTNet

            self.mt = MTNet(
                cfg.mt.host,
                cfg.mt.port,
                self.bus,
                cfg.mt.key,
                cfg.mt.iv,
                proxy=proxy,
                app_name=app_name,
                app_version=app_version,
                device_model=device_model,
                system_version=system_version,
                system_lang_code=system_lang_code,
                lang_pack=lang_pack,
                lang_code=lang_code,
                cursor_path=(
                    Path.home()
                    / ".goygram"
                    / "cursors"
                    / f"{hashlib.sha256(session_name.encode()).hexdigest()[:24]}.json"
                )
                if self.session.persist
                else None,
            )
            self.mt.session = self.session
            if api_id is not None:
                self.mt.api_id = int(api_id)
            if api_hash is not None:
                self.mt.api_hash = str(api_hash)
            if self.bot_token is not None:
                self.mt.bot_token = str(self.bot_token)
            self._mt_rpc = self.mt.call
            self._init_tl_schema(offline_schema=offline_schema)
            self._load_vault_from_disk(session_name, api_id, api_hash, self.session)
            self.mt.entity_flush_hook = self._entity_cache_schedule
            self.mt.secret_update_hook = self._handle_secret_update
            self.mt.call_update_hook = self._handle_call_update

    def _new_bot_transport(self, cfg: BotCfg) -> BotNet:
        from goygram.transports.botapi import BotNet

        return BotNet(
            cfg.token,
            self.bus,
            cfg.timeout,
            cfg.base,
            webhook_url=cfg.webhook_url,
            webhook_host=cfg.webhook_host,
            webhook_port=cfg.webhook_port,
            webhook_path=cfg.webhook_path,
            webhook_secret_token=cfg.webhook_secret_token,
            webhook_max_body=cfg.webhook_max_body,
            webhook_drop_pending_updates=cfg.webhook_drop_pending_updates,
            webhook_delete_on_close=cfg.webhook_delete_on_close,
            offset_path=cfg.offset_path,
            trust_env=cfg.trust_env,
            dev_validate=cfg.dev_validate,
        )

    @staticmethod
    def _coerce_session(session: Any | None, session_name: str) -> Session:
        from goygram.session import STRING_PREFIX, Session

        if session is None:
            return Session(name=str(session_name))
        elif isinstance(session, Session):
            return session
        else:
            try:
                name = os.fsdecode(session)
            except TypeError:
                raise TypeError("session must be a Session instance or an encrypted session string") from None
            if name.startswith(STRING_PREFIX):
                return Session.from_string(name, name=str(session_name) if session_name != "default" else None)
            else:
                return Session(name=name)

    @overload
    def _reg(self, host: list[Fn], fn: None, filt: FilterLike | None, once: bool = False) -> Callable[[Fn], Fn]: ...

    @overload
    def _reg(self, host: list[Fn], fn: Fn, filt: FilterLike | None, once: bool = False) -> Fn: ...

    def _reg(
        self, host: list[Fn], fn: Fn | None, filt: FilterLike | None, once: bool = False
    ) -> Fn | Callable[[Fn], Fn]:
        if is_filter(fn):
            filt = cast("Filter", fn)
            fn = None
        active_filter = filt
        if getattr(active_filter, "requires_async", False) and self.fsm.is_async:
            matches = cast("Filter", active_filter).matches

            def wrap_async(inner: Fn) -> Fn:
                async def guarded(msg: Obj) -> Any:
                    if (once and guarded not in host) or not await matches(msg):
                        return None
                    if once:
                        if guarded not in host:
                            return None
                        host.remove(guarded)
                    return await inner(msg)

                host.append(guarded)
                return inner

            return wrap_async(fn) if fn is not None else wrap_async
        if once:
            host_ref = host

            def wrap(inner: Fn) -> Fn:
                async def guarded(msg: "Obj") -> Any:
                    if guarded not in host_ref or (active_filter is not None and not active_filter(msg)):
                        return None
                    host_ref.remove(guarded)
                    return await inner(msg)

                host_ref.append(guarded)
                return inner

            if fn is not None:
                return wrap(fn)
            return wrap

        def wrap(inner: Fn) -> Fn:
            if active_filter is None:
                host.append(inner)
                return inner
            filter_fn = active_filter

            async def guarded(msg: "Obj") -> Any:
                if filter_fn(msg):
                    return await inner(msg)
                return None

            host.append(guarded)
            return inner

        if fn is not None:
            return wrap(fn)
        return wrap

    def middleware[M: Middleware](self, fn: M, /) -> M:
        """Register middleware that wraps event handling around a continuation."""
        return self.disp.middleware(fn)

    def on_msg(self, fn: Fn | None = None, filt: FilterLike | None = None, once: bool = False):
        """Register a handler for new messages, optionally filtered or one-shot."""
        return self._reg(self.hook, fn, filt, once)

    def on_edit(self, fn: Fn | None = None, filt: FilterLike | None = None, once: bool = False):
        """Register a handler for edited messages."""
        return self._reg(self.edit_hook, fn, filt, once)

    def on_cb(self, fn: CbFn | None = None, *, filt: FilterLike | None = None, once: bool = False):
        """Register a handler for callback queries from inline keyboards."""
        return self._reg(self.cb_hook, fn, filt, once)

    def on_inline(self, fn: InlineFn | None = None, *, filt: FilterLike | None = None, once: bool = False):
        """Register a handler for inline queries."""
        return self._reg(self.inline_hook, fn, filt, once)

    def on_poll(self, fn: PollFn | None = None, *, filt: FilterLike | None = None, once: bool = False):
        """Register a handler for poll updates and answers."""
        return self._reg(self.poll_hook, fn, filt, once)

    def on_member(self, fn: MemFn | None = None, *, filt: FilterLike | None = None, once: bool = False):
        """Register a handler for chat membership updates."""
        return self._reg(self.member_hook, fn, filt, once)

    def on_update(
        self,
        fn: Callable[[object], Awaitable[Any]] | None = None,
        *,
        filt: FilterLike | None = None,
        once: bool = False,
    ):
        """Register a handler that receives the normalized update object."""
        return self._reg(self.update_hook, fn, filt, once)

    def on_cmd(self, *name: str) -> Callable[[Fn], Fn]:
        """Register a message handler for one or more Telegram slash commands."""
        from goygram.filters import command as _cmd_filt

        return self._reg(self.hook, None, _cmd_filt(*name))

    def on_secret_request(self, fn: Fn | None = None, *, filt: FilterLike | None = None, once: bool = False):
        """Register a handler for incoming secret chat requests. Requests are never accepted automatically."""
        return self._reg(self.secret_request_hook, fn, filt, once)

    def on_secret_message(self, fn: Fn | None = None, *, filt: FilterLike | None = None, once: bool = False):
        """Register a handler for decrypted secret chat messages."""
        return self._reg(self.secret_msg_hook, fn, filt, once)

    def on_secret_read(self, fn: Fn | None = None, *, filt: FilterLike | None = None, once: bool = False):
        """Register a handler for read receipts in secret chats."""
        return self._reg(self.secret_read_hook, fn, filt, once)

    def on_secret_screenshot(
        self,
        fn: Fn | None = None,
        *,
        filt: FilterLike | None = None,
        once: bool = False,
    ):
        """Register a handler for screenshot notifications in secret chats."""
        return self._reg(self.secret_screenshot_hook, fn, filt, once)

    def on_secret_update(self, fn: Fn | None = None, *, filt: FilterLike | None = None, once: bool = False):
        """Register a handler for every secret chat service update."""
        return self._reg(self.secret_update_hook, fn, filt, once)

    def _require_secret(self) -> SecretManager:
        if self._secret is None:
            if self.mt is None:
                raise RuntimeError("secret chats require MTProto transport")
            from goygram.secret import SecretManager

            secret_path = (
                (
                    self.session.path.with_suffix(".secret")
                    if self.session.path is not None
                    else Path(f"{self.session_name}.secret")
                )
                if self.session.persist
                else None
            )
            self._secret = SecretManager(
                self.mt,
                self.bus,
                store_path=secret_path,
                session_name=Path(self.session.name).name,
            )
        return self._secret

    @property
    def secret(self) -> SecretManager:
        return self._require_secret()

    def _handle_secret_update(self, update: dict[str, Any]) -> bool:
        return self._require_secret().handle_update(update)

    async def start_secret_chat(self, user: int | str | dict[str, Any]) -> dict[str, Any]:
        """Request a new end-to-end encrypted secret chat with a user and return its info."""
        return await self._require_secret().start_chat(user)

    async def accept_secret_chat(self, chat_id: int) -> dict[str, Any]:
        """Accept a pending secret chat request and return the chat info."""
        return await self._require_secret().accept_chat(chat_id)

    async def discard_secret_chat(self, chat_id: int, *, delete_history: bool = False) -> bool:
        """Close a secret chat, optionally deleting its history on both sides."""
        return await self._require_secret().discard_chat(chat_id, delete_history=delete_history)

    async def send_secret(
        self,
        chat_id: int,
        text: str,
        *,
        parse_mode: str | None = None,
        entities: list[dict[str, Any]] | None = None,
        media: dict[str, Any] | None = None,
        ttl: int | None = None,
        reply_to_random_id: int | None = None,
        silent: bool = False,
        via_bot_name: str | None = None,
        grouped_id: int | None = None,
    ) -> dict[str, Any]:
        """Encrypt and send a text message, with optional entities, media, TTL and reply, to a secret chat."""
        return await self._require_secret().send_message(
            chat_id,
            text,
            parse_mode=parse_mode,
            entities=entities,
            media=media,
            ttl=ttl,
            reply_to_random_id=reply_to_random_id,
            silent=silent,
            via_bot_name=via_bot_name,
            grouped_id=grouped_id,
        )

    async def send_secret_file(
        self,
        chat_id: int,
        source: str | os.PathLike[str] | bytes | bytearray | memoryview,
        *,
        caption: str = "",
        parse_mode: str | None = None,
        media_type: str = "document",
        mime_type: str | None = None,
        file_name: str | None = None,
        thumb: bytes = b"",
        thumb_w: int = 0,
        thumb_h: int = 0,
        w: int = 0,
        h: int = 0,
        duration: int = 0,
        ttl: int | None = None,
        reply_to_random_id: int | None = None,
        silent: bool = False,
        part_size: int = 524288,
        progress: Any = None,
    ) -> dict[str, Any]:
        """Encrypt a local file in streaming mode and send it to a secret chat."""
        return await self._require_secret().send_file(
            chat_id,
            source,
            caption=caption,
            parse_mode=parse_mode,
            media_type=media_type,
            mime_type=mime_type,
            file_name=file_name,
            thumb=thumb,
            thumb_w=thumb_w,
            thumb_h=thumb_h,
            w=w,
            h=h,
            duration=duration,
            ttl=ttl,
            reply_to_random_id=reply_to_random_id,
            silent=silent,
            part_size=part_size,
            progress=progress,
        )

    async def download_secret_file(
        self,
        file_info: dict[str, Any],
        key: bytes,
        iv: bytes,
        size: int,
        destination: str | os.PathLike[str] | None = None,
        *,
        limit: int = 524288,
        progress: Any = None,
    ) -> bytes | Path:
        """Download and decrypt a secret chat file to memory or to a destination path."""
        return await self._require_secret().download_file(
            file_info, key, iv, size, destination, limit=limit, progress=progress
        )

    async def set_secret_ttl(self, chat_id: int, seconds: int) -> dict[str, Any]:
        """Set the self-destruct timer of a secret chat in seconds."""
        return await self._require_secret().set_ttl(chat_id, seconds)

    async def read_secret(
        self,
        chat_id: int,
        max_date: int,
        *,
        random_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        """Mark secret chat messages as read up to a date."""
        return await self._require_secret().read_history(chat_id, max_date, random_ids=random_ids)

    async def delete_secret_messages(self, chat_id: int, random_ids: list[int]) -> dict[str, Any]:
        """Delete secret chat messages on both sides by random id."""
        return await self._require_secret().delete_messages(chat_id, random_ids)

    async def flush_secret_history(self, chat_id: int) -> dict[str, Any]:
        """Clear the whole secret chat history on both sides."""
        return await self._require_secret().flush_history(chat_id)

    async def send_secret_typing(self, chat_id: int, *, typing: bool = True) -> dict[str, Any]:
        """Send or cancel the typing indicator in a secret chat."""
        return await self._require_secret().send_typing(chat_id, typing=typing)

    def secret_fingerprint(self, chat_id: int) -> dict[str, Any]:
        """Return the visual key fingerprint of a secret chat for manual verification."""
        return self._require_secret().fingerprint(chat_id)

    def get_secret_chat(self, chat_id: int) -> dict[str, Any] | None:
        """Return stored information about one secret chat, or None."""
        return self._require_secret().get_chat(chat_id)

    def secret_chats(self) -> list[dict[str, Any]]:
        """List all known secret chats."""
        return self._require_secret().chats()

    def on_call_request(
        self,
        fn: Fn | None = None,
        *,
        filt: FilterLike | None = None,
        once: bool = False,
    ):
        """Register a handler for incoming 1-to-1 call requests. Calls are never accepted automatically."""
        return self._reg(self.call_request_hook, fn, filt, once)

    def on_call_update(
        self,
        fn: Fn | None = None,
        *,
        filt: FilterLike | None = None,
        once: bool = False,
    ):
        """Register a handler for call state changes and signaling data."""
        return self._reg(self.call_update_hook, fn, filt, once)

    def on_group_call_update(
        self,
        fn: Fn | None = None,
        *,
        filt: FilterLike | None = None,
        once: bool = False,
    ):
        """Register a handler for group call, connection and conference chain updates."""
        return self._reg(self.group_call_update_hook, fn, filt, once)

    def on_group_call_participant(
        self,
        fn: Fn | None = None,
        *,
        filt: FilterLike | None = None,
        once: bool = False,
    ):
        """Register a handler for group call participant joins, leaves and mute changes."""
        return self._reg(self.group_call_participant_hook, fn, filt, once)

    def _require_calls(self) -> CallManager:
        if self._calls is None:
            if self.mt is None:
                raise RuntimeError("calls require MTProto transport")
            from goygram.calls import CallManager

            self._calls = CallManager(self.mt, self.bus)
        return self._calls

    @property
    def calls(self) -> CallManager:
        return self._require_calls()

    def _handle_call_update(self, update: dict[str, Any]) -> bool:
        return self._require_calls().handle_update(update)

    async def start_call(
        self,
        user: int | str | dict[str, Any],
        *,
        video: bool = False,
    ) -> Call:
        """Start an end-to-end encrypted voice or video call to a user and return the Call."""
        return await self._require_calls().start_call(user, video=video)

    async def accept_call(
        self,
        call_id: int,
        *,
        video: bool = False,
    ) -> Call:
        """Accept an incoming call by id and return the Call once key exchange begins."""
        return await self._require_calls().accept_call(call_id, video=video)

    async def discard_call(
        self,
        call_id: int,
        *,
        reason: str = "hangup",
        duration: int = 0,
    ) -> None:
        """End a call. reason is one of hangup, missed, busy or disconnect."""
        await self._require_calls().discard_call(call_id, reason=reason, duration=duration)

    async def create_group_call(
        self,
        chat_id: int | str,
        *,
        title: str | None = None,
        rtmp_stream: bool = False,
    ) -> dict[str, Any]:
        """Create a voice chat in a group or channel, optionally as an RTMP live stream."""
        return await self._require_calls().create_group_call(chat_id, title=title, rtmp_stream=rtmp_stream)

    async def join_group_call(
        self,
        chat_id: int | str,
        *,
        mute: bool = False,
        video: bool = False,
        join_as: int | str | None = None,
        invite_hash: str | None = None,
    ) -> GroupCall:
        """Join a group voice or video chat and return the GroupCall with a ready media session."""
        return await self._require_calls().join_group_call(
            chat_id, mute=mute, video=video, join_as=join_as, invite_hash=invite_hash
        )

    async def leave_group_call(self, chat_id: int | str) -> None:
        """Leave a joined group call without ending it for others."""
        await self._require_calls().leave_group_call(chat_id)

    async def discard_group_call(self, chat_id: int | str) -> None:
        """End the group call for everyone."""
        await self._require_calls().discard_group_call(chat_id)

    async def start_rtmp_stream(
        self,
        chat_id: int | str,
        *,
        width: int = 1280,
        height: int = 720,
        fps: float = 30.0,
        audio_rate: int = 48000,
    ) -> RtmpStream:
        """Publish live video to a chat over RTMPS and return the RtmpStream."""
        return await self._require_calls().start_rtmp_stream(
            chat_id, width=width, height=height, fps=fps, audio_rate=audio_rate
        )

    def iter_live_stream(
        self,
        chat_id: int | str,
        *,
        channel: int = 1,
        scale: int = 0,
    ) -> Any:
        """Iterate over live stream segments of a group call as (time_ms, bytes) pairs."""
        return self._require_calls().iter_live_stream(chat_id, channel=channel, scale=scale)

    @property
    def transport(self) -> str:
        """Return the effective transport selected for the current context."""
        if self.bot is None and self.mt is None:
            return "none"
        if self.bot is None:
            return "mtproto"
        if self.mt is None:
            return "api"
        return "api" if self.via(0) == "bot" else "mtproto"

    def _transport_name(self, which: str) -> str:
        norm = {"api": "api", "bot": "api", "botapi": "api", "mt": "mtproto", "mtproto": "mtproto"}
        target = norm.get(str(which).lower())
        if target is None:
            raise ValueError(f"unknown transport {which!r}; use 'api' or 'mtproto'")
        if target == "api" and self.bot is None:
            raise RuntimeError("bot net is not configured")
        if target == "mtproto" and self.mt is None:
            raise RuntimeError("mt net is not configured")
        return target

    def use(self, which: str) -> None:
        """Set the default transport for convenience methods."""
        target = self._transport_name(which)
        route = self._transport_override
        if route is not None and route.get() is not None:
            route.set(target)
        else:
            self.default_transport = target

    def use_api(self) -> "AppCore":
        """Select Bot API as the default transport and return the runtime."""
        self.use("api")
        return self

    def use_mt(self) -> "AppCore":
        """Select MTProto as the default transport and return the runtime."""
        self.use("mtproto")
        return self

    def switch(self, which: str) -> None:
        """Change the runtime's default transport."""
        self.use(which)

    def using(self, which: str) -> "_UsingCtx":
        """Temporarily select a transport inside an asynchronous context."""
        return _UsingCtx(self, which, self._transport_override, self._transport_name)

    @property
    def me(self) -> int | None:
        """Return the known Telegram account ID, or None before it is resolved."""
        return self.self_id

    async def get_me(self, refresh: bool = False) -> dict[str, Any] | None:
        """Look up the current account and return its data when available."""
        if self._me_cache is not None and not refresh:
            return self._me_cache
        if self.bot is not None:
            try:
                info: dict[str, Any] | None = await self.bot_req("getMe")
                if isinstance(info, dict):
                    self._me_cache = info
                    if info.get("id") is not None and self.self_id is None:
                        self.self_id = int(info["id"])
                        if self.mt is not None:
                            setattr(self.mt, "self_id", self.self_id)
                    return info
            except Exception as e:
                self.log.debug("getMe self-resolve failed: %r", e)
        if self.mt is not None:
            try:
                raw = await self.mt_req("users.getUsers", id=[{"_": "inputUserSelf"}])
                user = find_ctor(raw, "user")
                if isinstance(user, dict) and user.get("id") is not None:
                    self._me_cache = user
                    self.self_id = int(user["id"])
                    setattr(self.mt, "self_id", self.self_id)
                    return user
            except Exception as e:
                self.log.debug("users.getUsers self-resolve failed: %r", e)
        return None

    async def get_self(self, *, full: bool = False, refresh: bool = False) -> dict[str, Any] | None:
        """Look up the current account, optionally including full MTProto user information."""
        me = None if refresh else self._me_cache
        if me is None:
            me = await self.get_me(refresh=refresh)
        if me is None:
            return None
        if not full:
            return me
        if self.mt is None:
            return me
        raw = await self.mt_req("users.getFullUser", id={"_": "inputUserSelf"})
        full_user = find_ctor(raw, "userFull")
        if isinstance(full_user, dict):
            out = dict(me)
            out["full"] = full_user
            return out
        return me

    def iter_history(self, chat_id: int | str, limit: int = 0, batch: int = 100, via: str | None = None):
        """Iterate through MTProto message history in pages without fetching it all at once."""
        return _HistoryIter(self, chat_id, limit, batch, via)

    async def count_history(self, chat_id: int | str, via: str | None = None) -> int | None:
        """Return the reported MTProto history count, if the server supplies it."""
        tr = self.via(chat_id, via)
        if tr != "mt":
            return None
        mt = self.mt
        if mt is None:
            return None
        peer = await mt.resolve_peer(self.raw_chat(chat_id))
        raw = await self.mt_req(
            "messages.getHistory",
            peer=peer,
            offset_id=0,
            offset_date=0,
            add_offset=0,
            limit=1,
            max_id=0,
            min_id=0,
            hash=0,
        )
        res: dict[str, Any] | None = raw.get("result", raw)
        return res.get("count") if isinstance(res, dict) else None

    def on_error(self, fn: Callable[[Obj, Exception], Awaitable[None] | None]):
        """Register a hook for exceptions raised while processing an update."""
        self._error_handlers.append(fn)
        return fn

    def group(self, name: str) -> "_HandlerGroup":
        """Get a named group of handlers that can be enabled or disabled together."""
        return _HandlerGroup(self, name)

    def every(self, seconds: float, fn: Callable[..., Any], *args: Any, **kw: Any) -> "asyncio.Task[None]":
        """Run a callable at a repeated interval and return its cancellable task."""

        async def _loop() -> None:
            try:
                while not self.stop_ev.is_set():
                    await asyncio.sleep(seconds)
                    if self.stop_ev.is_set():
                        return
                    try:
                        await _call(fn, *args, **kw)
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:
                        self.log.error("every(%s) tick failed: %r", seconds, e)
            except asyncio.CancelledError:
                pass

        return asyncio.create_task(_loop(), name=f"goygram-every-{seconds}")

    def later(self, seconds: float, fn: Callable[..., Any], *args: Any, **kw: Any) -> "asyncio.Task[None]":
        """Run a callable after a delay and return its cancellable task."""

        async def _once() -> None:
            try:
                await asyncio.sleep(seconds)
                if not self.stop_ev.is_set():
                    await _call(fn, *args, **kw)
            except asyncio.CancelledError:
                pass

        return asyncio.create_task(_once(), name="goygram-later")

    _conv_address = _conversations.conv_address

    _conv_resolve = _conversations.conv_resolve

    _conv_key = _conversations.conv_key

    _conv_register = _conversations.conv_register

    _conv_remove = _conversations.conv_remove

    conv_wait = _conversations.conv_wait

    ask = _conversations.ask

    _conv_dispatch = _conversations.conv_dispatch

    def _bot_method_name(self, name: str) -> str:
        return camel(name)

    def _mt_method_name(self, name: str) -> str:
        return mtname(name)

    def _dynamic_method(self, name: str):
        async def call(**kw: Any) -> Any:
            if name.startswith("mt_"):
                return await self.mt_req(self._mt_method_name(name), **kw)
            return await self.bot_req(self._bot_method_name(name), **kw)

        return call

    def help(self) -> None:
        """Print available methods for the active Telegram interfaces."""
        print_methods(self)

    _MT_NS = frozenset(
        {
            "account",
            "auth",
            "bots",
            "channels",
            "contacts",
            "folders",
            "help",
            "langpack",
            "messages",
            "payments",
            "phone",
            "premium",
            "sms",
            "stats",
            "stickers",
            "stories",
            "upload",
            "users",
        }
    )

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_") or is_hidden_bot_method(name):
            raise AttributeError(name)
        if name.startswith("mt_"):
            if self.mt is None:
                raise AttributeError(name)
            obj = self._dynamic_method(name)
            self.__dict__[name] = obj
            return obj
        if name[:1].isupper():
            lower = "".join(c if c.islower() or not c.isalpha() else "_" + c.lower() for c in name).lstrip("_")
            for candidate in (lower, "mt_" + lower):
                try:
                    obj = object.__getattribute__(self, candidate)
                    if callable(obj):
                        self.__dict__[name] = obj
                        return obj
                except AttributeError:
                    pass
            if lower.partition("_")[0] in self._MT_NS and self.mt is not None:
                obj = self._dynamic_method("mt_" + lower)
                self.__dict__[name] = obj
                return obj
            if self.bot is not None:
                obj = self._dynamic_method(lower)
                self.__dict__[name] = obj
                return obj
            if self.mt is not None and "." in mtname(lower):
                obj = self._dynamic_method("mt_" + lower)
                self.__dict__[name] = obj
                return obj
        if name.startswith("mt_") and self.mt is not None:
            obj = self._dynamic_method(name)
            self.__dict__[name] = obj
            return obj
        if not name.startswith("mt_") and not name.startswith("_") and self.bot is not None:
            obj = self._dynamic_method(name)
            self.__dict__[name] = obj
            return obj
        raise AttributeError(name)

    def __dir__(self) -> list[str]:
        base = set(super().__dir__())
        base.add("help")
        return sorted(base)

    def stop(self) -> None:
        """Signal the running client to shut down."""
        self.stop_ev.set()

    def raw_chat(self, chat_id: int | str) -> int | str:
        """Strip a routing prefix and normalize a numeric chat identifier."""
        if isinstance(chat_id, str) and ":" in chat_id:
            pfx, raw = chat_id.split(":", 1)
            if pfx in {"bot", "mt"}:
                parsed = parse_decimal_int(raw)
                return parsed if parsed is not None else raw
        return chat_id

    def via(self, chat_id: int | str, via: str | None = None) -> str:
        """Resolve the transport for a chat, honoring an explicit override."""
        _alias = {"api": "bot", "bot": "bot", "mtproto": "mt", "mt": "mt"}
        if via is not None:
            resolved = _alias.get(via)
            if resolved is None:
                raise ValueError(f"unknown transport {via!r}; use 'api' or 'mtproto'")
            if resolved == "bot" and self.bot is None:
                raise RuntimeError("bot net is not configured")
            if resolved == "mt" and self.mt is None:
                raise RuntimeError("mt net is not configured")
            return resolved
        if isinstance(chat_id, str) and chat_id.startswith("bot:"):
            if self.bot is None:
                raise RuntimeError("bot net is not configured")
            return "bot"
        if isinstance(chat_id, str) and chat_id.startswith("mt:"):
            if self.mt is None:
                raise RuntimeError("mt net is not configured")
            return "mt"
        selected = self.default_transport
        route = self._transport_override
        if route is not None:
            selected = route.get() or selected
        if selected == "api" and self.bot is not None:
            return "bot"
        if selected == "mtproto" and self.mt is not None:
            return "mt"
        if self.bot is not None:
            return "bot"
        if self.mt is not None:
            return "mt"
        raise RuntimeError("no transport configured")

    def ikb(self) -> Any:
        """Create an inline keyboard builder."""
        from goygram.types.kbd import KbdBuilder

        return KbdBuilder(kind="inline")

    def rkb(self, **opts: Any) -> Any:
        """Create a reply keyboard builder with Telegram keyboard options."""
        from goygram.types.kbd import KbdBuilder

        return KbdBuilder(kind="reply", **opts)

    def frk(self, **opts: Any) -> Any:
        """Build force-reply markup with the provided options."""
        from goygram.types.kbd import KbdBuilder

        return KbdBuilder(kind="force", **opts)

    def rgk(self, **opts: Any) -> Any:
        """Build markup that removes the current reply keyboard."""
        from goygram.types.kbd import KbdBuilder

        return KbdBuilder(kind="remove", **opts)

    def html(self, text: str) -> dict[str, Any]:
        """Build convenience-method keyword arguments for HTML formatting."""
        return {"text": text, "parse_mode": "HTML"}

    def md(self, text: str) -> dict[str, Any]:
        """Build convenience-method keyword arguments for Markdown formatting."""
        return {"text": text, "parse_mode": "MarkdownV2"}

    async def bot_req(self, meth: str, **kw: Any) -> Any:
        """Call a Bot API endpoint by its wire name and return its unwrapped result."""
        if self.bot is None:
            raise RuntimeError("bot net is not configured")
        data = {k: v for k, v in kw.items() if v is not None}
        return await self.bot.req(meth, data)

    send_msg = _messages.send_msg

    async def _input_mentions(self, entities: list[Any], users: dict[int, dict[str, Any] | None]) -> list[Any]:
        out: list[Any] | None = None
        for index, value in enumerate(entities):
            if isinstance(value, dict):
                entity = cast(dict[str, Any], value)
                user_id = entity.get("user_id")
                if entity.get("_") == "inputMessageEntityMentionName" and isinstance(user_id, int):
                    if out is None:
                        out = entities[:index]
                    if user_id not in users:
                        try:
                            users[user_id] = await self.typed_peer(user_id, "user")
                        except ValueError:
                            users[user_id] = None
                    user = users[user_id]
                    if user is not None:
                        out.append(dict(entity, user_id=user))
                    continue
            if out is not None:
                out.append(value)
        return entities if out is None else out

    async def mt_req(self, act: str, **kw: Any) -> dict[str, Any]:
        """Call a TL function by name and return the MTProto result envelope."""
        if self.mt is None:
            raise RuntimeError("mt net is not configured")
        data = dict(kw)
        if act.startswith("messages."):
            pm = str(data.pop("parse_mode", "")).lower()
            if "message" in data and pm in {"html", "md", "markdown", "markdownv2"}:
                from goygram.sugar import html_to_entities, md_to_entities

                parser = html_to_entities if pm == "html" else md_to_entities
                data["message"], data["entities"] = parser(data["message"])
                if "_dispatch_message_text" in data:
                    data["_dispatch_message_text"] = data["message"]
            entities = data.get("entities")
            multi_media = data.get("multi_media")
            if isinstance(entities, list) or isinstance(multi_media, list):
                users: dict[int, dict[str, Any] | None] = {}
                if isinstance(entities, list):
                    data["entities"] = await self._input_mentions(cast(list[Any], entities), users)
                if isinstance(multi_media, list):
                    items: list[Any] = []
                    for value in cast(list[Any], multi_media):
                        if isinstance(value, dict):
                            item = cast(dict[str, Any], value)
                            item_entities = item.get("entities")
                            if isinstance(item_entities, list):
                                normalized = await self._input_mentions(cast(list[Any], item_entities), users)
                                if normalized is not item_entities:
                                    value = dict(item, entities=normalized)
                        items.append(value)
                    data["multi_media"] = items
            markup = data.pop("kbd", None)
            if markup is not None:
                data["reply_markup"] = markup
            if "reply_markup" in data:
                from goygram.types.kbd import kbd_to_tl

                tl_kbd = kbd_to_tl(data["reply_markup"])
                if tl_kbd is not None:
                    data["reply_markup"] = tl_kbd
            if isinstance(data.get("reply_to"), int):
                data["reply_to"] = {"_": "inputReplyToMessage", "reply_to_msg_id": data["reply_to"]}
        if "api_id" not in data and self.api_id is not None:
            data["api_id"] = self.api_id
        if "api_hash" not in data and self.api_hash is not None:
            data["api_hash"] = self.api_hash
        if self._mt_rpc is None:
            raise RuntimeError("mt net is not configured")
        return await self._mt_rpc(act, **data)

    send_action = _messages.send_action

    edit_msg = _messages.edit_msg

    delete_msg = _messages.delete_msg

    get_chat = _chats.get_chat

    typed_peer = _chats.typed_peer

    get_user = _chats.get_user

    copy_msg = _messages.copy_msg

    forward_msg = _messages.forward_msg

    mark_read = _messages.mark_read

    send_reaction = _messages.send_reaction

    pin_msg = _messages.pin_msg

    unpin_msg = _messages.unpin_msg

    unpin_all = _messages.unpin_all

    get_msg = _messages.get_msg

    send_contact = _message_content.send_contact

    send_location = _message_content.send_location

    send_venue = _message_content.send_venue

    send_poll = _polls.send_poll

    send_rich = _message_content.send_rich

    edit_rich = _message_content.edit_rich

    send_draft = _message_content.send_draft

    iter_participants = _chats.iter_participants

    def iter_dialogs(self, limit: int = 0, batch: int = 100, folder: int = 0) -> "_DialogIter":
        """Iterate through MTProto dialogs, optionally restricted to a folder."""
        return _DialogIter(self, limit, batch, folder)

    async def search_messages(
        self,
        chat_id: int | str,
        query: str,
        *,
        limit: int = 50,
        from_user: int | None = None,
        offset_id: int = 0,
        via: str | None = None,
    ) -> list[Any]:
        """Fetch a page of MTProto search results, optionally limited to one sender."""
        if self.mt is None:
            raise RuntimeError("mt net is not configured")
        target = self.raw_chat(chat_id)
        peer = await self.mt.resolve_peer(target)
        data: dict[str, Any] = {"q": query}
        if from_user is not None:
            data["from_id"] = await self.mt.resolve_peer(self.raw_chat(from_user))
        res = await self.mt_req(
            "messages.search",
            peer=peer,
            filter={"_": "inputMessagesFilterEmpty"},
            min_date=0,
            max_date=0,
            offset_id=offset_id,
            add_offset=0,
            limit=min(limit, 100) if limit else 50,
            max_id=0,
            min_id=0,
            hash=0,
            **data,
        )
        messages: list[object] | None = None
        inner: dict[str, Any] | None = res.get("result") if isinstance(res.get("result"), dict) else res
        messages = inner.get("messages") if isinstance(inner, dict) else None
        return messages or []

    def iter_search(
        self, chat_id: int | str, query: str, *, limit: int = 0, batch: int = 100, from_user: int | None = None
    ) -> "_SearchIter":
        """Iterate through MTProto search results across pages."""
        return _SearchIter(self, chat_id, query, limit, batch, from_user)

    vote_poll = _polls.vote_poll

    get_forum_topics = _chats.get_forum_topics

    get_chat_info = _chats.get_chat_info

    _mt_moderation_peer = _moderation.mt_moderation_peer

    _mt_remove_basic_member = _moderation.mt_remove_basic_member

    _mt_edit_member_banned = _moderation.mt_edit_member_banned

    ban_member = _moderation.ban_member

    unban_member = _moderation.unban_member

    kick_member = _moderation.kick_member

    promote_member = _moderation.promote_member

    set_chat_title = _chats.set_chat_title

    set_chat_about = _chats.set_chat_about

    create_invite_link = _chats.create_invite_link

    join_chat = _chats.join_chat

    leave_chat = _chats.leave_chat

    def set_state(
        self,
        chat_id: int | str,
        user_id: int | str,
        state: str,
        data: dict[str, Any] | None = None,
        ttl: float | None = None,
    ) -> None:
        """Set an in-memory FSM state and merge any supplied data for a chat and user."""
        self.fsm.set(chat_id, user_id, state, data, ttl)

    def get_state(self, chat_id: int | str, user_id: int | str) -> str | None:
        """Read the current in-memory state name for a chat and user."""
        return self.fsm.get(chat_id, user_id)

    def get_state_data(self, chat_id: int | str, user_id: int | str) -> dict[str, Any] | None:
        """Read the stored in-memory FSM data for a chat and user."""
        return self.fsm.get_data(chat_id, user_id)

    def clear_state(self, chat_id: int | str, user_id: int | str) -> None:
        """Remove in-memory FSM state and data for a chat and user."""
        self.fsm.clear(chat_id, user_id)

    restrict_member = _moderation.restrict_member

    demote_member = _moderation.demote_member

    set_slow_mode = _moderation.set_slow_mode

    get_invite_links = _chats.get_invite_links

    edit_invite_link = _chats.edit_invite_link

    revoke_invite_link = _chats.revoke_invite_link

    approve_join_request = _moderation.approve_join_request

    decline_join_request = _moderation.decline_join_request

    get_stars_balance = _stories.get_stars_balance

    get_star_gifts = _stories.get_star_gifts

    send_star_gift = _stories.send_star_gift

    get_stories = _stories.get_stories

    _story_media = _stories.story_media

    send_story = _stories.send_story

    edit_story = _stories.edit_story

    delete_story = _stories.delete_story

    read_stories = _stories.read_stories

    get_story_views = _stories.get_story_views

    export_story_link = _stories.export_story_link

    save_draft = _history.save_draft

    get_all_drafts = _history.get_all_drafts

    get_scheduled_messages = _history.get_scheduled_messages

    send_scheduled = _history.send_scheduled

    delete_scheduled = _history.delete_scheduled

    start_takeout = _history.start_takeout

    finish_takeout = _history.finish_takeout

    async def close(self) -> None:
        """Stop dispatch and close configured transports and persistent state."""
        self.stop_ev.set()
        self._entity_cache_closing = True
        if self._entity_cache_timer is not None:
            self._entity_cache_timer.cancel()
            self._entity_cache_timer = None
        try:
            await self.disp.close()
            await self.fsm.stop()
            if self.bot:
                await self.bot.close()
            if self._secret is not None:
                await self._secret.close()
            if self._calls is not None:
                await self._calls.close()
            if self.mt:
                await self.mt.close()
        finally:
            flush = asyncio.create_task(self._entity_cache_flush(final=True))
            cancelled = await await_entity_io(flush)
            try:
                flush.result()
            finally:
                if cancelled:
                    raise asyncio.CancelledError

    async def _start_mt_intake(self, tasks: list[asyncio.Task[None]]) -> None:
        if self.mt:
            self.log.info("MT transport is enabled.")
            await bootstrap_session(
                self,
                api_id=self.api_id,
                api_hash=self.api_hash,
                session_name=self.session_name,
                bot_token=self.bot_token,
                session=self.session,
            )
            if self.intake == "auto":
                if self.bot is None:
                    self.intake = "mtproto"
                elif self.session.is_bot:
                    self.intake = "mtproto"
                else:
                    self.intake = "dual"
            await self.mt.start()
            if self.mt.reader_task is not None:
                tasks.append(self.mt.reader_task)
            try:
                await self.mt.call("updates.getState", api_id=self.api_id)
            except Exception as exc:
                self.log.debug("Initial MTProto state request failed: %s", type(exc).__name__)
        elif self.intake == "auto":
            self.intake = "api"

    async def _start_bot_intake(self, tasks: list[asyncio.Task[None]]) -> None:
        transport = self.bot
        if transport is None:
            return
        self.log.info("Bot transport is enabled.")
        if self.mt is not None:
            if self.intake != "dual":
                self.log.info("Hybrid mode: updates are served exclusively by MTProto; Bot API polling is off.")
                return
            self.log.info(
                "Dual-intake mode: updates flow from BOTH MTProto and Bot API; cross-transport dedup is active."
            )
        if transport.webhook_url:
            await transport.start_webhook()
            return
        try:
            await self.bot_req("deleteWebhook", drop_pending_updates=False)
        except Exception as error:
            self.log.error("Failed to clear webhook before polling: %r", error)
        tasks.append(asyncio.create_task(transport.spin(), name="bot"))

    async def run(self) -> None:
        """Run the client until shutdown, including configured update intake."""
        self.log.info("Starting GoyGram core.")
        tasks: list[asyncio.Task[None]] = []
        stop_wait = None
        try:
            tasks.append(asyncio.create_task(self.disp.consume(), name="disp"))
            await self.fsm.start()
            await self._start_mt_intake(tasks)
            await self._start_bot_intake(tasks)
            stop_wait = asyncio.create_task(self.stop_ev.wait(), name="stop-wait")
            done, _ = await asyncio.wait({stop_wait, *tasks}, return_when=asyncio.FIRST_COMPLETED)
            if stop_wait not in done:
                self.stop_ev.set()
        except (KeyboardInterrupt, asyncio.CancelledError):
            pass
        finally:
            await self.close()
            if stop_wait is not None:
                stop_wait.cancel()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
