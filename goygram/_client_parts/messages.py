from __future__ import annotations

import secrets
from collections.abc import Sequence
from typing import Any, cast
from goygram.api.types import dump
from goygram.utils import parse_decimal_int
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from goygram._client_core import AppCore


TYPING_ACTIONS = {
    "typing": "sendMessageTypingAction",
    "upload_photo": "sendMessageUploadPhotoAction",
    "record_video": "sendMessageRecordVideoAction",
    "upload_video": "sendMessageUploadVideoAction",
    "record_voice": "sendMessageRecordAudioAction",
    "upload_voice": "sendMessageUploadAudioAction",
    "upload_document": "sendMessageUploadDocumentAction",
    "choose_sticker": "sendMessageChooseStickerAction",
    "find_location": "sendMessageGeoLocationAction",
    "record_video_note": "sendMessageRecordRoundAction",
    "upload_video_note": "sendMessageUploadRoundAction",
}


async def send_msg(
    self: AppCore,
    chat_id: int | str,
    text: str,
    *,
    via: str | None = None,
    reply_to: int | None = None,
    kbd: Any | None = None,
    **kw: Any,
) -> Any:
    """Send text through the selected transport, with optional reply or keyboard."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        bot = self.bot
        if bot is None:
            raise RuntimeError("bot net is not configured")
        return await bot.send_msg(target, text, reply_to=reply_to, kbd=kbd, **kw)
    mt = self.mt
    if mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await mt.resolve_peer(target)
    data = dict(kw)
    if reply_to is not None:
        data["reply_to"] = reply_to
    if kbd is not None:
        from goygram.types.kbd import kbd_to_tl

        tl_kbd = kbd_to_tl(kbd)
        if tl_kbd is not None:
            data["reply_markup"] = tl_kbd
    data["_dispatch_chat_id"] = target
    data["_dispatch_message_text"] = text
    return await self.mt_req("messages.sendMessage", peer=peer, message=text, random_id=secrets.randbits(63), **data)


async def send_action(
    self: AppCore, chat_id: int | str, action: str = "typing", progress: int = 0, via: str | None = None
) -> Any:
    """Send a chat action such as typing or uploading."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        return await self.bot_req("sendChatAction", chat_id=target, action=action)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    ctor = action if action.startswith("sendMessage") else TYPING_ACTIONS.get(action, "sendMessageTypingAction")
    act: dict[str, Any] = {"_": ctor}
    if (
        ctor
        in {
            "sendMessageUploadPhotoAction",
            "sendMessageUploadVideoAction",
            "sendMessageUploadAudioAction",
            "sendMessageUploadDocumentAction",
            "sendMessageUploadRoundAction",
        }
        and progress
    ):
        act["progress"] = int(progress)
    return await self.mt_req("messages.setTyping", peer=peer, action=act)


async def edit_msg(
    self: AppCore,
    chat_id: int | str,
    msg_id: int,
    text: str,
    *,
    via: str | None = None,
    kbd: Any | None = None,
    **kw: Any,
) -> Any:
    """Edit an existing text message and optionally replace its keyboard."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        data = dict(kw)
        if kbd is not None:
            data["reply_markup"] = dump(kbd)
        return await self.bot_req("editMessageText", chat_id=target, message_id=msg_id, text=text, **data)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    data = dict(kw)
    if kbd is not None:
        from goygram.types.kbd import kbd_to_tl

        tl_kbd = kbd_to_tl(kbd)
        if tl_kbd is not None:
            data["reply_markup"] = tl_kbd
    return await self.mt_req("messages.editMessage", peer=peer, id=msg_id, message=text, **data)


async def delete_msg(
    self: AppCore,
    chat_id: int | str,
    msg_ids: int | str | Sequence[int | str],
    *,
    via: str | None = None,
    revoke: bool = True,
) -> Any:
    """Delete one or more messages without splitting a string ID."""
    values = (msg_ids,) if isinstance(msg_ids, (int, str)) else msg_ids
    ids: list[int] = []
    for value in values:
        parsed = parse_decimal_int(value) if isinstance(value, str) else value
        if parsed is None or type(parsed) is bool or parsed <= 0:
            raise ValueError("message IDs must be positive decimal integers")
        ids.append(parsed)
    if not ids:
        return True
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        for mid in ids:
            await self.bot_req("deleteMessage", chat_id=target, message_id=mid)
        return True
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    from goygram import ext

    decoded = cast(dict[str, Any], ext.deserialize_constructor(peer))
    if decoded.get("_") == "inputPeerChannel":
        return await self.mt_req("channels.deleteMessages", channel=await self.typed_peer(peer, "channel"), id=ids)
    return await self.mt_req("messages.deleteMessages", id=ids, revoke=revoke)


async def copy_msg(
    self: AppCore, from_chat: int | str, msg_id: int, *, to: int | str, via: str | None = None, **kw: Any
) -> Any:
    """Copy a message to another chat without a forwarded-message header."""
    transport = self.via(to, via)
    src_target = self.raw_chat(from_chat)
    to_target = self.raw_chat(to)
    if transport == "bot":
        return await self.bot_req("copyMessage", chat_id=to_target, from_chat_id=src_target, message_id=msg_id, **kw)
    kw.setdefault("drop_author", True)
    return await self.forward_msg(from_chat, msg_id, to=to, via=via, **kw)


async def forward_msg(
    self: AppCore, from_chat: int | str, msg_id: int, *, to: int | str, via: str | None = None, **kw: Any
) -> Any:
    """Forward a message to another chat."""
    transport = self.via(to, via)
    src_target = self.raw_chat(from_chat)
    to_target = self.raw_chat(to)
    if transport == "bot":
        return await self.bot_req("forwardMessage", chat_id=to_target, from_chat_id=src_target, message_id=msg_id, **kw)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    from_peer = await self.mt.resolve_peer(src_target)
    to_peer = await self.mt.resolve_peer(to_target)
    return await self.mt_req(
        "messages.forwardMessages",
        from_peer=from_peer,
        to_peer=to_peer,
        id=[int(msg_id)],
        random_id=[secrets.randbits(63)],
        **kw,
    )


async def mark_read(self: AppCore, chat_id: int | str, max_id: int | None = None, via: str | None = None) -> Any:
    """Mark a chat as read through the selected transport when supported."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        bot_data: dict[str, Any] = {"chat_id": target}
        if max_id is not None:
            bot_data["message_id"] = max_id
        return await self.bot_req("readMessage", **bot_data)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    from goygram import ext

    decoded = cast(dict[str, Any], ext.deserialize_constructor(peer))
    if decoded.get("_") == "inputPeerChannel":
        return await self.mt_req(
            "channels.readHistory", channel=await self.typed_peer(peer, "channel"), max_id=int(max_id or 0)
        )
    return await self.mt_req("messages.readHistory", peer=peer, max_id=int(max_id or 0))


async def send_reaction(
    self: AppCore, chat_id: int | str, msg_id: int, emoji: str = "👍", *, big: bool = False, via: str | None = None
) -> Any:
    """Set an emoji reaction on an existing message."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        return await self.bot_req(
            "setMessageReaction",
            chat_id=target,
            message_id=msg_id,
            reaction=[{"type": "emoji", "emoji": emoji}],
            is_big=big,
        )
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    return await self.mt_req(
        "messages.sendReaction",
        peer=peer,
        msg_id=int(msg_id),
        reaction=[{"_": "reactionEmoji", "emoticon": emoji}],
        add_to_recent=False,
    )


async def pin_msg(
    self: AppCore, chat_id: int | str, msg_id: int, *, notify: bool = False, via: str | None = None
) -> Any:
    """Pin a message and optionally notify chat members."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        return await self.bot_req("pinChatMessage", chat_id=target, message_id=msg_id, disable_notification=not notify)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    return await self.mt_req("messages.updatePinnedMessage", peer=peer, id=int(msg_id), unpin=False, silent=not notify)


async def unpin_msg(self: AppCore, chat_id: int | str, msg_id: int, via: str | None = None) -> Any:
    """Unpin a particular message."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        return await self.bot_req("unpinChatMessage", chat_id=target, message_id=msg_id)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    return await self.mt_req("messages.updatePinnedMessage", peer=peer, id=int(msg_id), unpin=True)


async def unpin_all(self: AppCore, chat_id: int | str, via: str | None = None) -> Any:
    """Remove every pin from a chat."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        return await self.bot_req("unpinAllChatMessages", chat_id=target)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    return await self.mt_req("messages.unpinAllMessages", peer=peer)


async def get_msg(self: AppCore, chat_id: int | str, msg_id: int, via: str | None = None) -> Any:
    """Retrieve an existing message through MTProto."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        raise NotImplementedError("get_msg requires the mtproto transport")
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    from goygram import ext

    decoded = cast(dict[str, Any], ext.deserialize_constructor(peer))
    ids = [{"_": "inputMessageID", "id": int(msg_id)}]
    if decoded.get("_") == "inputPeerChannel":
        res = await self.mt_req("channels.getMessages", channel=await self.typed_peer(peer, "channel"), id=ids)
    else:
        res = await self.mt_req("messages.getMessages", id=ids)
    msgs: list[object] = res.get("messages", [])
    if not msgs:
        inner = cast(dict[str, Any], res.get("result")) if isinstance(res.get("result"), dict) else {}
        msgs = inner.get("messages", [])
    return msgs[0] if msgs else None
