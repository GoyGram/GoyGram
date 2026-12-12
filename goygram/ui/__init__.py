from __future__ import annotations

import asyncio
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast
from weakref import WeakValueDictionary

from goygram.core.fsm import AsyncStorage, StateItem, StateKey
from goygram.types.kbd import KbdBuilder

if TYPE_CHECKING:
    from goygram.client import GoyGram
    from goygram.types.obj import Obj

_Data = dict[str, Any]
_Action = tuple[str, str, Any]
_Button = tuple[str, _Action]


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
        return [(f"✓ {label}" if value == current else label, ("set", self.key, value))
                for label, value in self.options.items()]


@dataclass(frozen=True, slots=True)
class Screen:
    text: str | Callable[[Mapping[str, Any]], str]
    widgets: Sequence[Back | Paginator | Toggle | Select] = ()
    links: Mapping[str, str] = field(default_factory=dict[str, str])


class Flow:
    def __init__(
        self, app: GoyGram, name: str, screens: Mapping[str, Screen], *,
        storage: AsyncStorage, ttl: float = 3600.0,
    ) -> None:
        if not 1 <= len(name) <= 24 or not name.isascii() or not name.replace("-", "").replace("_", "").isalnum():
            raise ValueError("flow name must be 1–24 letters, digits, hyphens or underscores")
        if not screens or any(target not in screens for screen in screens.values() for target in screen.links.values()):
            raise ValueError("each flow link must target a registered screen")
        if ttl <= 0:
            raise ValueError("flow TTL must be positive")
        self.app = app
        self.storage = storage
        self.screens = dict(screens)
        self.ttl = ttl
        self._prefix = f"gg:{name}:"
        self._locks: WeakValueDictionary[StateKey, asyncio.Lock] = WeakValueDictionary()
        self._bound = False

    def bind(self) -> Flow:
        if not self._bound:
            self.app.on_cb(self._handle)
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

    async def _load(self, key: StateKey) -> _Data | None:
        item = await self.storage.get(key)
        if item is None or item.expiry <= time.time():
            return None
        if item.state != self._prefix:
            raise ValueError("this flow needs storage isolated from other flows and FSM states")
        return item.data

    def _render(self, window: _Data) -> tuple[str, KbdBuilder, list[_Action]]:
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
        value = screen.text
        return value(data.copy()) if callable(value) else value, keyboard, actions

    async def _save(self, key: StateKey, window: _Data) -> None:
        await self.storage.set(key, StateItem(self._prefix, window, time.time() + self.ttl))

    async def _edit(
        self, chat_id: int, message_id: int, text: str, transport: str, keyboard: KbdBuilder
    ) -> None:
        result: object = await self.app.edit_msg(chat_id, message_id, text, via=transport, kbd=keyboard)
        if transport == "mt":
            _mt_result(result)

    async def show(
        self, chat_id: int, user_id: int, screen: str,
        *, data: Mapping[str, Any] | None = None, via: str | None = None,
    ) -> int:
        if screen not in self.screens:
            raise KeyError(screen)
        key = (chat_id, user_id)
        async with self._lock(key):
            current = await self._load(key)
            revision = secrets.token_urlsafe(12)
            if current is None:
                transport = self.app.via(chat_id, via)
                window: _Data = {"transport": transport, "stack": [screen], "data": dict(data or {}),
                                 "revision": revision}
                text, keyboard, actions = self._render(window)
                result: object = await self.app.send_msg(chat_id, text, via=transport, kbd=keyboard)
                message_id = _message_id(result, transport)
                window["message"] = message_id
            else:
                transport = str(current["transport"])
                if via is not None and self.app.via(chat_id, via) != transport:
                    raise ValueError("cannot change an existing window's transport")
                stack = list(cast(list[str], current["stack"]))
                if stack[-1] != screen:
                    stack.append(screen)
                window = {**current, "stack": stack, "data": {**current["data"], **(data or {})},
                          "revision": revision}
                message_id = int(current["message"])
                text, keyboard, actions = self._render(window)
                if actions or current["actions"] or text != current.get("text"):
                    await self._edit(chat_id, message_id, text, transport, keyboard)
            window["text"] = text
            window["actions"] = actions
            await self._save(key, window)
            return message_id

    async def dispatch(self, event: Obj) -> bool:
        payload: object = event.data
        if event.kind != "cb" or not isinstance(payload, str) or not payload.startswith(self._prefix):
            return False
        revision, colon, index = payload[len(self._prefix):].partition(":")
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
            current = await self._load(key)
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
            stack = list(cast(list[str], current["stack"]))
            data = dict(cast(dict[str, Any], current["data"]))
            if action == "back":
                stack.pop()
            elif action == "open":
                if name not in self.screens:
                    return False
                stack.append(name)
            else:
                data[name] = value
            window = {**current, "stack": stack, "data": data, "revision": secrets.token_urlsafe(12)}
            if stack[-1] not in self.screens:
                return False
            text, keyboard, actions = self._render(window)
            window["actions"] = actions
            window["text"] = text
            await self._edit(key[0], message_id, text, event.src, keyboard)
            await self._save(key, window)
        await event.answer()
        return True


def _mt_result(result: object) -> object:
    if not isinstance(result, dict):
        raise RuntimeError("MTProto did not return an RPC result")
    response = cast(_Data, result)
    if response.get("ok") is not True:
        detail = response.get("error_message") or response.get("error") or "unknown error"
        raise RuntimeError(f"MTProto screen request failed: {detail}")
    return response.get("result")


def _message_id(result: object, transport: str) -> int:
    if transport == "mt":
        result = _mt_result(result)
    if isinstance(result, dict):
        result = cast(_Data, result)
        if transport == "bot":
            value = result.get("message_id")
            if type(value) is int and value > 0:
                return value
        elif result.get("_") == "updateShortSentMessage":
            value = result.get("id")
            if type(value) is int and value > 0:
                return value
        else:
            updates = result.get("updates")
            if isinstance(updates, list):
                ids: set[int] = set()
                sent: set[int] = set()
                for update in cast(list[object], updates):
                    if not isinstance(update, dict):
                        continue
                    update = cast(_Data, update)
                    if update.get("_") == "updateMessageID":
                        value = update.get("id")
                        if type(value) is int and value > 0:
                            ids.add(value)
                    elif update.get("_") in {"updateNewMessage", "updateNewChannelMessage"}:
                        message = update.get("message")
                        if isinstance(message, dict) and cast(_Data, message).get("out"):
                            value = cast(_Data, message).get("id")
                            if type(value) is int and value > 0:
                                sent.add(value)
                candidates = ids or sent
                if len(candidates) == 1:
                    return candidates.pop()
    raise RuntimeError("Telegram did not return a unique ID for the screen message")


__all__ = ["Back", "Flow", "Paginator", "Screen", "Select", "Toggle"]
