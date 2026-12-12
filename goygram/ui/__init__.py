from __future__ import annotations

import asyncio
import secrets
from inspect import isawaitable
from mimetypes import guess_type
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast
from weakref import WeakValueDictionary

from goygram.core.fsm import AsyncStorage, StateItem, StateKey
from goygram.types.kbd import KbdBuilder

if TYPE_CHECKING:
    from goygram.client import GoyGram
    from goygram.types.obj import Obj

_Data = dict[str, Any]
_Action = tuple[str, str, Any]
_Button = tuple[str, _Action]
_CAS = Callable[[StateKey, StateItem | None, StateItem | None], Awaitable[bool]]
_LEASE_SECONDS = 60.0
_HISTORY_LIMIT = 32


class _FlowBusy(RuntimeError):
    pass


@dataclass(slots=True)
class _Lease:
    pending: StateItem
    previous: StateItem | None
    stop: asyncio.Event

    async def renew(self, cas: _CAS, key: StateKey) -> None:
        while not self.stop.is_set():
            try:
                await asyncio.wait_for(self.stop.wait(), _LEASE_SECONDS / 3)
                return
            except TimeoutError:
                deadline = time.time() + _LEASE_SECONDS
                updated = StateItem(
                    self.pending.state, {**self.pending.data, "_deadline": deadline}, max(self.pending.expiry, deadline)
                )
                if not await cas(key, self.pending, updated):
                    raise _FlowBusy("screen update lease was lost")
                self.pending = updated


@dataclass(frozen=True, slots=True)
class Back:
    label: str = "Back"

    def buttons(self, data: Mapping[str, Any], depth: int) -> list[_Button]:
        return [(self.label, ("back", "", None))] if depth > 1 else []


@dataclass(frozen=True, slots=True)
class Paginator:
    key: str
    pages: int
    previous: str = "‹"
    following: str = "›"

    def __post_init__(self) -> None:
        if self.pages < 1:
            raise ValueError("a paginator needs at least one page")

    def buttons(self, data: Mapping[str, Any], depth: int) -> list[_Button]:
        value = data.get(self.key, 0)
        page = max(0, min(value, self.pages - 1)) if type(value) is int else 0
        out: list[_Button] = []
        if page:
            out.append((self.previous, ("set", self.key, page - 1)))
        if page + 1 < self.pages:
            out.append((self.following, ("set", self.key, page + 1)))
        return out


@dataclass(frozen=True, slots=True)
class Toggle:
    label: str
    key: str
    default: bool = False

    def buttons(self, data: Mapping[str, Any], depth: int) -> list[_Button]:
        current = bool(data.get(self.key, self.default))
        return [(f"{self.label}: {'On' if current else 'Off'}", ("set", self.key, not current))]


@dataclass(frozen=True, slots=True)
class Select:
    key: str
    options: Mapping[str, str]

    def buttons(self, data: Mapping[str, Any], depth: int) -> list[_Button]:
        current = data.get(self.key)
        return [
            (f"✓ {label}" if value == current else label, ("set", self.key, value))
            for label, value in self.options.items()
        ]


class _Namespace(Protocol):
    def __call__(self, name: str, /) -> AsyncStorage: ...


_Source = str | bytes | Path | dict[str, Any]


@dataclass(frozen=True, slots=True)
class Photo:
    source: _Source
    file_name: str = "photo.jpg"


@dataclass(frozen=True, slots=True)
class Document:
    source: _Source
    file_name: str | None = None


@dataclass(frozen=True, slots=True)
class TextInput:
    key: str
    next_screen: str | None = None


@dataclass(frozen=True, slots=True)
class Screen:
    text: str | Callable[[Mapping[str, Any]], str | Awaitable[str]]
    widgets: Sequence[Back | Paginator | Toggle | Select] = ()
    links: Mapping[str, str] = field(default_factory=dict[str, str])
    media: Photo | Document | None = None
    input: TextInput | None = None


class Flow:
    def __init__(
        self,
        app: GoyGram,
        name: str,
        screens: Mapping[str, Screen],
        *,
        storage: AsyncStorage,
        ttl: float = 3600.0,
    ) -> None:
        if not 1 <= len(name) <= 24 or not name.isascii() or not name.replace("-", "").replace("_", "").isalnum():
            raise ValueError("flow name must be 1–24 letters, digits, hyphens or underscores")
        if not screens or any(target not in screens for screen in screens.values() for target in screen.links.values()):
            raise ValueError("each flow link must target a registered screen")
        if any(
            screen.input is not None
            and screen.input.next_screen is not None
            and screen.input.next_screen not in screens
            for screen in screens.values()
        ):
            raise ValueError("each text input must target a registered screen")
        if ttl <= 0:
            raise ValueError("flow TTL must be positive")
        self.app = app
        self._prefix = f"gg:{name}:"
        namespace = getattr(storage, "namespace", None)
        self.storage = cast(_Namespace, namespace)(f"flow:{name}") if callable(namespace) else storage
        cas = getattr(self.storage, "compare_and_swap", None)
        self._cas = cast(_CAS, cas) if callable(cas) else None
        self.screens = dict(screens)
        self._has_input = any(screen.input is not None for screen in screens.values())
        self.ttl = ttl
        self._locks: WeakValueDictionary[StateKey, asyncio.Lock] = WeakValueDictionary()
        self._bound = False

    def bind(self) -> Flow:
        if not self._bound:
            self.app.on_cb(self._handle)
            if self._has_input:
                self.app.on_msg(self._handle)
            self._bound = True
        return self

    async def _handle(self, event: Obj) -> None:
        if await self.dispatch(event):
            from goygram.errors import StopPropagation

            raise StopPropagation

    def _lock(self, key: StateKey) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    async def _load(self, key: StateKey) -> tuple[StateItem | None, StateItem | None]:
        item = await self.storage.get(key)
        now = time.time()
        if item is None or item.expiry <= now:
            return None, None
        if item.state != self._prefix:
            raise ValueError("this flow needs storage isolated from other flows and FSM states")
        if self._cas is None or "_claim" not in item.data:
            return item, item
        if item.data["_deadline"] > now:
            raise _FlowBusy("another worker is updating this screen")
        previous = item.data["_previous"]
        if previous is not None and previous["expiry"] > now:
            return item, StateItem(self._prefix, previous["data"], previous["expiry"])
        return item, None

    def _stack(self, window: _Data) -> list[str]:
        raw = window.get("stack")
        if not isinstance(raw, (list, tuple)):
            return []
        names = [name for name in cast(Sequence[object], raw) if isinstance(name, str) and name in self.screens]
        return _recent_history(names)

    async def _render(self, window: _Data) -> tuple[str, KbdBuilder, list[_Action]]:
        stack = cast(list[str], window["stack"])
        screen = self.screens[stack[-1]]
        data = cast(dict[str, Any], window["data"])
        keyboard = KbdBuilder()
        actions: list[_Action] = []

        def button(label: str, action: _Action) -> None:
            payload = f"{self._prefix}{window['revision']}:{len(actions)}"
            if len(payload) > 64:
                raise ValueError("callback data exceeds Telegram's 64-byte limit")
            keyboard.cb(label, payload)
            actions.append(action)

        for label, target in screen.links.items():
            button(label, ("open", target, None))
            keyboard.row()
        for widget in screen.widgets:
            for label, action in widget.buttons(data, len(stack)):
                button(label, action)
            keyboard.row()
        value = screen.text(data.copy()) if callable(screen.text) else screen.text
        return (await value if isawaitable(value) else value), keyboard, actions

    async def _edit(self, chat_id: int, message_id: int, text: str, transport: str, keyboard: KbdBuilder) -> None:
        result: object = await self.app.edit_msg(chat_id, message_id, text, via=transport, kbd=keyboard)
        if transport == "mt":
            _mt_result(result)

    async def _send(
        self,
        key: StateKey,
        text: str,
        transport: str,
        keyboard: KbdBuilder,
        media: Photo | Document | None,
    ) -> int:
        if media is None:
            result: object = await self.app.send_msg(key[0], text, via=transport, kbd=keyboard)
        else:
            kind = _kind(media)
            if transport == "bot":
                source = await _bot_media(media)
                request = cast(Callable[..., Awaitable[object]], self.app.bot_req)
                result = await request(
                    "sendPhoto" if kind == "photo" else "sendDocument",
                    chat_id=key[0],
                    caption=text,
                    reply_markup=keyboard.build(),
                    **{kind: source},
                )
            else:
                source = await self._mt_media(media)
                result = await self.app.send_media(key[0], source, kind, text, via=transport, kbd=keyboard)
        return _message_id(result, transport)

    async def _mt_media(self, media: Photo | Document) -> dict[str, Any]:
        source = media.source
        kind = _kind(media)
        if isinstance(source, dict):
            return source
        if isinstance(source, str) and source.startswith(("https://", "http://")):
            return {"_": "inputMediaPhotoExternal" if kind == "photo" else "inputMediaDocumentExternal", "url": source}
        transport = self.app.core.mt
        if transport is None:
            raise RuntimeError("mt net is not configured")
        uploaded = await transport.upload_file(source, file_name=media.file_name)
        file = {key: uploaded[key] for key in ("id", "parts", "name")}
        file["_"] = "inputFileBig" if uploaded.get("big") else "inputFile"
        if not uploaded.get("big"):
            file["md5_checksum"] = uploaded.get("md5", "")
        if kind == "photo":
            return {"_": "inputMediaUploadedPhoto", "file": file}
        return {
            "_": "inputMediaUploadedDocument",
            "file": file,
            "mime_type": guess_type(str(uploaded["name"]))[0] or "application/octet-stream",
            "attributes": [{"_": "documentAttributeFilename", "file_name": uploaded["name"]}],
        }

    async def _edit_media(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        transport: str,
        keyboard: KbdBuilder,
        media: Photo | Document,
    ) -> None:
        if transport == "bot":
            source = await _bot_media(media)
            await self.app.bot_req(
                "editMessageMedia",
                chat_id=chat_id,
                message_id=message_id,
                media={"type": _kind(media), "media": source, "caption": text},
                reply_markup=keyboard.build(),
            )
        else:
            transport_obj = self.app.core.mt
            if transport_obj is None:
                raise RuntimeError("mt net is not configured")
            peer = await transport_obj.resolve_peer(chat_id)
            media_tl = await self._mt_media(media)
            result: object = await self.app.mt_req(
                "messages.editMessage", peer=peer, id=message_id, message=text, media=media_tl, kbd=keyboard
            )
            _mt_result(result)

    async def _remove(self, chat_id: int, message_id: int, transport: str) -> None:
        try:
            result: object = await self.app.delete_msg(chat_id, message_id, via=transport)
            if transport == "mt":
                _mt_result(result)
        except Exception:
            from goygram.logging import get_logger

            get_logger("goygram.ui").warning("Could not remove the replaced screen message %s", message_id)

    async def _apply(
        self,
        key: StateKey,
        window: _Data,
        physical: StateItem | None,
        previous: StateItem | None,
    ) -> int:
        text, keyboard, actions = await self._render(window)
        stack = cast(list[str], window["stack"])
        screen = self.screens[stack[-1]]
        media = screen.media
        transport = cast(str, window["transport"])
        current = previous.data if previous is not None else None
        prior_id = int(current["message"]) if current is not None else None
        replace = current is not None and current.get("media") is not None and media is None
        cas = self._cas
        lease: _Lease | None = None
        heartbeat: asyncio.Task[None] | None = None
        if cas is not None:
            deadline = time.time() + _LEASE_SECONDS
            undo = {"data": previous.data, "expiry": previous.expiry} if previous is not None else None
            pending = StateItem(
                self._prefix,
                {"_claim": window["revision"], "_deadline": deadline, "_previous": undo},
                max(deadline, previous.expiry if previous is not None else deadline),
            )
            acquisition = asyncio.ensure_future(cas(key, physical, pending))
            try:
                acquired = await asyncio.shield(acquisition)
            except asyncio.CancelledError:
                if (await asyncio.gather(acquisition, return_exceptions=True))[0] is True:
                    await self._rollback(cas, key, pending, previous)
                raise
            if not acquired:
                raise _FlowBusy("another worker has changed this screen")
            lease = _Lease(pending, previous, asyncio.Event())
            heartbeat = asyncio.create_task(lease.renew(cas, key))
        message_id: int | None = None
        commitment: asyncio.Future[bool] | None = None
        try:
            if prior_id is None or replace:
                message_id = await self._send(key, text, transport, keyboard, media)
            else:
                message_id = prior_id
                if media is not None:
                    await self._edit_media(key[0], message_id, text, transport, keyboard, media)
                elif actions or current is not None and (current["actions"] or text != current.get("text")):
                    await self._edit(key[0], message_id, text, transport, keyboard)
            window.update(
                message=message_id,
                text=text,
                actions=actions,
                media=_kind(media) if media is not None else None,
                input=[screen.input.key, screen.input.next_screen] if screen.input is not None else None,
            )
            item = StateItem(self._prefix, window, time.time() + self.ttl)
            if lease is not None and heartbeat is not None and cas is not None:
                lease.stop.set()
                await asyncio.shield(heartbeat)
                commitment = asyncio.ensure_future(cas(key, lease.pending, item))
                if not await asyncio.shield(commitment):
                    raise _FlowBusy("screen update lease was lost")
            else:
                await self.storage.set(key, item)
        except BaseException:
            committed = commitment is not None and (await asyncio.gather(commitment, return_exceptions=True))[0] is True
            if lease is not None and heartbeat is not None and cas is not None:
                lease.stop.set()
                await asyncio.gather(heartbeat, return_exceptions=True)
                if not committed:
                    await self._rollback(cas, key, lease.pending, lease.previous)
            if not committed and message_id is not None and message_id != prior_id:
                await self._remove(key[0], message_id, transport)
            if committed and replace and prior_id is not None:
                await self._remove(key[0], prior_id, transport)
            raise
        if replace and prior_id is not None:
            await self._remove(key[0], prior_id, transport)
        return message_id

    async def _rollback(
        self,
        cas: _CAS,
        key: StateKey,
        pending: StateItem,
        previous: StateItem | None,
    ) -> None:
        try:
            await cas(key, pending, previous)
        except Exception:
            from goygram.logging import get_logger

            get_logger("goygram.ui").warning("Could not release the screen update lease", exc_info=True)

    async def show(
        self,
        chat_id: int,
        user_id: int,
        screen: str,
        *,
        data: Mapping[str, Any] | None = None,
        via: str | None = None,
    ) -> int:
        if screen not in self.screens:
            raise KeyError(screen)
        key = (chat_id, user_id)
        async with self._lock(key):
            physical, previous = await self._load(key)
            current = previous.data if previous is not None else None
            if current is None:
                transport = self.app.via(chat_id, via)
                stack: list[str] = [screen]
                merged = dict(data or {})
            else:
                transport = cast(str, current["transport"])
                if via is not None and self.app.via(chat_id, via) != transport:
                    raise ValueError("cannot change an existing window's transport")
                stack = self._stack(current)
                if not stack or stack[-1] != screen:
                    stack = _recent_history([*stack, screen])
                merged = {**current["data"], **(data or {})}
            window: _Data = {
                "transport": transport,
                "stack": stack,
                "data": merged,
                "revision": secrets.token_urlsafe(12),
                "input_msg_id": current.get("input_msg_id", 0) if current is not None else 0,
            }
            return await self._apply(key, window, physical, previous)

    async def _dispatch_text(self, event: Obj) -> bool:
        if (
            not self._has_input
            or event.is_me
            or not event.text.strip()
            or event.reply_to_msg_id is None
            or event.chat_id is None
            or event.from_id is None
            or event.msg_id is None
        ):
            return False
        try:
            key = (int(event.chat_id), int(event.from_id))
            event_message = int(event.msg_id)
        except (TypeError, ValueError):
            return False
        async with self._lock(key):
            try:
                physical, previous = await self._load(key)
            except _FlowBusy:
                return False
            current = previous.data if previous is not None else None
            if current is None or current["transport"] != event.src or current["message"] != event.reply_to_msg_id:
                return False
            configured = current.get("input")
            if configured is None or event_message <= current.get("input_msg_id", 0):
                return False
            name, target = cast(tuple[str, str | None], configured)
            stack = self._stack(current)
            if not stack:
                return False
            if target is not None and target != stack[-1]:
                stack = _recent_history([*stack, target])
            if stack[-1] not in self.screens:
                return False
            window = {
                **current,
                "stack": stack,
                "data": {**current["data"], name: event.text},
                "revision": secrets.token_urlsafe(12),
                "input_msg_id": event_message,
            }
            try:
                await self._apply(key, window, physical, previous)
            except _FlowBusy:
                return False
        return True

    async def dispatch(self, event: Obj) -> bool:
        if event.kind == "msg":
            return await self._dispatch_text(event)
        payload: object = event.data
        if event.kind != "cb" or not isinstance(payload, str) or not payload.startswith(self._prefix):
            return False
        revision, colon, index = payload[len(self._prefix) :].partition(":")
        if not colon or len(revision) != 16 or not index.isascii() or not index.isdecimal() or len(index) > 6:
            return False
        if event.chat_id is None or event.from_id is None or event.msg_id is None:
            return False
        try:
            key = (int(event.chat_id), int(event.from_id))
            event_message = int(event.msg_id)
        except (TypeError, ValueError):
            return False
        async with self._lock(key):
            try:
                physical, previous = await self._load(key)
            except _FlowBusy:
                return False
            current = previous.data if previous is not None else None
            if current is None or current["revision"] != revision or current["transport"] != event.src:
                return False
            message_id = int(current["message"])
            if message_id != event_message:
                return False
            actions = cast(list[_Action], current["actions"])
            offset = int(index)
            if offset >= len(actions):
                return False
            action, name, value = actions[offset]
            stack = self._stack(current)
            if not stack:
                return False
            data = dict(cast(dict[str, Any], current["data"]))
            if action == "back":
                if len(stack) <= 1:
                    return False
                stack.pop()
            elif action == "open":
                if name not in self.screens:
                    return False
                if name == stack[-1]:
                    return False
                stack = _recent_history([*stack, name])
            elif action == "set":
                data[name] = value
            else:
                return False
            window = {**current, "stack": stack, "data": data, "revision": secrets.token_urlsafe(12)}
            if stack[-1] not in self.screens:
                return False
            try:
                await self._apply(key, window, physical, previous)
            except _FlowBusy:
                return False
        await event.answer()
        return True


def _recent_history(stack: list[str]) -> list[str]:
    return stack if len(stack) <= _HISTORY_LIMIT else [stack[0], *stack[-(_HISTORY_LIMIT - 1) :]]


def _kind(media: Photo | Document) -> Literal["photo", "document"]:
    return "photo" if isinstance(media, Photo) else "document"


async def _bot_media(media: Photo | Document) -> str | tuple[str, bytes]:
    source = media.source
    if isinstance(source, str):
        return source
    if isinstance(source, Path):
        return media.file_name or source.name, await asyncio.to_thread(source.read_bytes)
    if isinstance(source, bytes):
        return media.file_name or "file.bin", source
    raise TypeError("Bot API screens require a URL, file ID, bytes or Path")


def _mt_result(result: object) -> object:
    if not isinstance(result, dict):
        raise RuntimeError("MTProto did not return an RPC result")
    response = cast(_Data, result)
    if response.get("ok") is not True:
        detail = response.get("error_message") or response.get("error") or "unknown error"
        raise RuntimeError(f"MTProto screen request failed: {detail}")
    return response.get("result")


def _positive_message_id(value: object) -> int | None:
    return value if type(value) is int and value > 0 else None


def _sent_message_ids(updates: list[object]) -> set[int]:
    assigned: set[int] = set()
    outgoing: set[int] = set()
    for value in updates:
        if not isinstance(value, dict):
            continue
        update = cast(_Data, value)
        constructor = update.get("_")
        if constructor == "updateMessageID":
            if (message_id := _positive_message_id(update.get("id"))) is not None:
                assigned.add(message_id)
        elif constructor in {"updateNewMessage", "updateNewChannelMessage"}:
            message = update.get("message")
            if not isinstance(message, dict):
                continue
            message = cast(_Data, message)
            if message.get("out") and (message_id := _positive_message_id(message.get("id"))) is not None:
                outgoing.add(message_id)
    return assigned or outgoing


def _message_id(result: object, transport: str) -> int:
    if transport == "mt":
        result = _mt_result(result)
    if isinstance(result, dict):
        response = cast(_Data, result)
        if transport == "bot":
            message_id = _positive_message_id(response.get("message_id"))
        elif response.get("_") == "updateShortSentMessage":
            message_id = _positive_message_id(response.get("id"))
        else:
            updates = response.get("updates")
            candidates: set[int] = (
                _sent_message_ids(cast(list[object], updates)) if isinstance(updates, list) else set()
            )
            message_id = candidates.pop() if len(candidates) == 1 else None
        if message_id is not None:
            return message_id
    raise RuntimeError("Telegram did not return a unique ID for the screen message")


__all__ = ["Back", "Document", "Flow", "Paginator", "Photo", "Screen", "Select", "TextInput", "Toggle"]
