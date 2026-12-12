from __future__ import annotations

import asyncio
import inspect
from typing import Any, cast
from collections.abc import Awaitable, Callable
from goygram.errors import GoyGramError
from goygram.types.obj import Obj
from goygram.utils import parse_decimal_int
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from goygram._client_core import AppCore
    from goygram.filters import FilterLike


ConversationFilter = Callable[[Obj], bool | Awaitable[bool]]


def conv_address(self: AppCore, value: int | str) -> int | str:
    raw = self.raw_chat(value)
    if isinstance(raw, str):
        raw = raw.strip()
        parsed = parse_decimal_int(raw)
        return parsed if parsed is not None else raw.removeprefix("@").casefold()
    return raw


async def conv_resolve(self: AppCore, value: int | str, route: int | str) -> int | str:
    address = conv_address(self, value)
    if isinstance(address, int):
        return address
    routed = value if isinstance(value, str) and value.startswith(("bot:", "mt:")) else route
    if self.mt is None or self.via(routed) != "mt":
        return address
    from goygram import ext

    try:
        peer = cast(dict[str, Any], ext.deserialize_constructor(await self.mt.resolve_peer(self.raw_chat(value))))
    except (GoyGramError, OSError, ValueError, RuntimeError):
        return address
    kind = peer.get("_")
    if kind == "inputPeerSelf" and self.self_id is not None:
        return self.self_id
    if kind == "inputPeerUser":
        return int(peer["user_id"])
    if kind == "inputPeerChat":
        return -int(peer["chat_id"])
    if kind == "inputPeerChannel":
        return -1000000000000 - int(peer["channel_id"])
    return address


async def conv_key(self: AppCore, chat_id: int | str, user_id: int | str | None) -> tuple[int | str, int | str | None]:
    chat = await conv_resolve(self, chat_id, chat_id)
    user = await conv_resolve(self, user_id, chat_id) if user_id is not None else None
    return chat, user


def conv_register(
    self: AppCore, key: tuple[int | str, int | str | None], filt: ConversationFilter | None
) -> asyncio.Future[Obj]:
    fut: asyncio.Future[Obj] = asyncio.get_running_loop().create_future()
    previous = self.conversation_waiters.get(key)
    if previous is not None and not previous[0].done():
        previous[0].set_exception(RuntimeError("conversation superseded"))
    self.conversation_waiters[key] = (fut, filt)
    return fut


def conv_remove(self: AppCore, key: tuple[int | str, int | str | None], fut: asyncio.Future[Obj]) -> None:
    current = self.conversation_waiters.get(key)
    if current is not None and current[0] is fut:
        self.conversation_waiters.pop(key, None)


async def conv_wait(
    self: AppCore,
    chat_id: int | str,
    user_id: int | str | None = None,
    filt: FilterLike | None = None,
    timeout: float = 60.0,
) -> "Obj | None":
    """Wait for a matching message in a chat and return None on timeout."""
    key = await conv_key(self, chat_id, user_id)
    from goygram.filters import Filter

    matcher = cast("Filter", filt).matches if getattr(filt, "requires_async", False) and self.fsm.is_async else filt
    fut = conv_register(self, key, matcher)
    try:
        return await asyncio.wait_for(fut, timeout)
    except TimeoutError:
        return None
    finally:
        conv_remove(self, key, fut)


async def ask(
    self: AppCore,
    chat_id: int | str,
    text: str,
    *,
    user_id: int | str | None = None,
    timeout: float = 60.0,
    kbd: Any = None,
) -> "Obj | None":
    """Send a prompt and wait for the matching chat or user reply."""
    if not text:
        return await self.conv_wait(chat_id, user_id, timeout=timeout)
    key = await conv_key(self, chat_id, user_id)
    fut = conv_register(self, key, lambda msg: not (msg.is_me and msg.text == text))
    try:
        await self.send_msg(chat_id, text, kbd=kbd)
        try:
            return await asyncio.wait_for(fut, timeout)
        except TimeoutError:
            return None
    finally:
        conv_remove(self, key, fut)
        if not fut.done():
            fut.cancel()
        elif not fut.cancelled():
            fut.exception()


async def conv_dispatch(self: AppCore, msg: "Obj") -> None:
    if not self.conversation_waiters or msg.chat_id is None:
        return
    chat = conv_address(self, msg.chat_id)
    chats = [chat]
    chat_username = msg.username
    if chat_username:
        chat_alias = conv_address(self, chat_username)
        if chat_alias != chat:
            chats.append(chat_alias)
    senders: list[int | str] = []
    if msg.from_id is not None:
        senders.append(conv_address(self, msg.from_id))
        sender = msg.get("from")
        if isinstance(sender, dict):
            username: object = cast(dict[str, Any], sender).get("username")
            if isinstance(username, str) and username:
                alias = conv_address(self, username)
                if alias not in senders:
                    senders.append(alias)
    for key in [(peer, sender) for peer in chats for sender in senders] + [(peer, None) for peer in chats]:
        current = self.conversation_waiters.get(key)
        if current is None:
            continue
        target, filt = current
        if target.done():
            conv_remove(self, key, target)
            continue
        try:
            if filt is not None:
                matched = filt(msg)
                if not isinstance(matched, bool) and inspect.isawaitable(matched):
                    matched = await matched
                if not matched or target.done():
                    continue
        except Exception as error:
            conv_remove(self, key, target)
            if not target.done():
                target.set_exception(error)
            continue
        conv_remove(self, key, target)
        target.set_result(msg)
        return
