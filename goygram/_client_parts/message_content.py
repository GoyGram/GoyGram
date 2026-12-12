from __future__ import annotations

import secrets
from typing import Any
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from goygram._client_core import AppCore


async def send_contact(
    self: AppCore,
    chat_id: int | str,
    phone: str,
    first_name: str,
    *,
    last_name: str | None = None,
    via: str | None = None,
    reply_to: int | None = None,
    **kw: Any,
) -> Any:
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        data = dict(kw)
        data["phone_number"] = phone
        data["first_name"] = first_name
        if last_name:
            data["last_name"] = last_name
        if reply_to is not None:
            data["reply_parameters"] = {"message_id": reply_to}
        return await self.bot_req("sendContact", chat_id=target, **data)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    media = {"_": "inputMediaContact", "phone_number": phone, "first_name": first_name, "last_name": last_name or ""}
    data = dict(kw)
    if reply_to is not None:
        data["reply_to"] = {"_": "inputReplyToMessage", "reply_to_msg_id": int(reply_to)}
    return await self.mt_req(
        "messages.sendMedia", peer=peer, media=media, message="", random_id=secrets.randbits(63), **data
    )


async def send_location(
    self: AppCore,
    chat_id: int | str,
    lat: float,
    long: float,
    *,
    via: str | None = None,
    reply_to: int | None = None,
    **kw: Any,
) -> Any:
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        data = dict(kw)
        data["latitude"] = lat
        data["longitude"] = long
        if reply_to is not None:
            data["reply_parameters"] = {"message_id": reply_to}
        return await self.bot_req("sendLocation", chat_id=target, **data)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    geo = {"_": "inputGeoPoint", "long": long, "lat": lat}
    media = {"_": "inputMediaGeoPoint", "geo_point": geo}
    data = dict(kw)
    if reply_to is not None:
        data["reply_to"] = {"_": "inputReplyToMessage", "reply_to_msg_id": int(reply_to)}
    return await self.mt_req(
        "messages.sendMedia", peer=peer, media=media, message="", random_id=secrets.randbits(63), **data
    )


async def send_venue(
    self: AppCore,
    chat_id: int | str,
    lat: float,
    long: float,
    title: str,
    address: str,
    *,
    via: str | None = None,
    reply_to: int | None = None,
    **kw: Any,
) -> Any:
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        data = dict(kw)
        data.update({"latitude": lat, "longitude": long, "title": title, "address": address})
        if reply_to is not None:
            data["reply_parameters"] = {"message_id": reply_to}
        return await self.bot_req("sendVenue", chat_id=target, **data)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    geo = {"_": "inputGeoPoint", "long": long, "lat": lat}
    media = {
        "_": "inputMediaVenue",
        "geo_point": geo,
        "title": title,
        "address": address,
        "provider": "",
        "venue_id": "",
        "venue_type": "",
    }
    data = dict(kw)
    if reply_to is not None:
        data["reply_to"] = {"_": "inputReplyToMessage", "reply_to_msg_id": int(reply_to)}
    return await self.mt_req(
        "messages.sendMedia", peer=peer, media=media, message="", random_id=secrets.randbits(63), **data
    )


async def send_dice(
    self: AppCore,
    chat_id: int | str,
    emoji: str = "🎲",
    *,
    via: str | None = None,
    reply_to: int | None = None,
    **kw: Any,
) -> Any:
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        data = dict(kw)
        data["emoji"] = emoji
        if reply_to is not None:
            data["reply_parameters"] = {"message_id": reply_to}
        return await self.bot_req("sendDice", chat_id=target, **data)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    media = {"_": "inputMediaDice", "emoticon": emoji}
    data = dict(kw)
    if reply_to is not None:
        data["reply_to"] = {"_": "inputReplyToMessage", "reply_to_msg_id": int(reply_to)}
    return await self.mt_req(
        "messages.sendMedia", peer=peer, media=media, message="", random_id=secrets.randbits(63), **data
    )


async def send_rich(
    self: AppCore, chat_id: int | str, rich: Any, *, via: str | None = None, reply_to: int | None = None, **kw: Any
) -> Any:
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    from goygram.rich import Rich, rich_html

    if isinstance(rich, Rich):
        payload_bot = rich.to_msg()
        payload_mt = rich.to_tl()
    elif isinstance(rich, str):
        payload_bot = rich_html(rich)
        payload_mt = {"_": "inputRichMessageHTML", **rich_html(rich)}
    else:
        payload_bot = rich
        payload_mt = rich
    if transport == "bot":
        data = dict(kw)
        data["rich_message"] = payload_bot
        if reply_to is not None:
            data["reply_parameters"] = {"message_id": reply_to}
        return await self.bot_req("sendRichMessage", chat_id=target, **data)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    data = dict(kw)
    data["message"] = ""
    data["rich_message"] = payload_mt
    if reply_to is not None:
        data["reply_to"] = {"_": "inputReplyToMessage", "reply_to_msg_id": int(reply_to)}
    return await self.mt_req("messages.sendMessage", peer=peer, random_id=secrets.randbits(63), **data)


async def edit_rich(
    self: AppCore, chat_id: int | str, msg_id: int, rich: Any, *, via: str | None = None, **kw: Any
) -> Any:
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    from goygram.rich import Rich, rich_html

    if isinstance(rich, Rich):
        payload_bot = rich.to_msg()
        payload_mt = rich.to_tl()
    elif isinstance(rich, str):
        payload_bot = rich_html(rich)
        payload_mt = {"_": "inputRichMessageHTML", **rich_html(rich)}
    else:
        payload_bot = rich
        payload_mt = rich
    if transport == "bot":
        data = dict(kw)
        data["rich_message"] = payload_bot
        data["message_id"] = msg_id
        return await self.bot_req("editMessageText", chat_id=target, **data)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    data = dict(kw)
    data["message"] = ""
    data["rich_message"] = payload_mt
    return await self.mt_req("messages.editMessage", peer=peer, id=int(msg_id), **data)


async def send_draft(
    self: AppCore, chat_id: int | str, draft_id: Any, text: str, *, via: str | None = None, **kw: Any
) -> Any:
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        data = dict(kw)
        return await self.bot_req("sendMessageDraft", chat_id=target, draft_id=draft_id, text=text, **data)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    action: dict[str, Any] = {"_": "sendMessageTextDraftAction", "can_stop": True, "random_id": int(draft_id or 0)}
    if text:
        action["text"] = {"_": "textWithEntities", "text": text, "entities": []}
    return await self.mt_req("messages.setTyping", peer=peer, action=action)
