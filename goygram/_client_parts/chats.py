from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, cast
from goygram._client_parts.common import find_ctor
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from goygram._client_core import AppCore


async def get_chat(self: AppCore, chat_id: int | str, *, via: str | None = None, refresh: bool = False) -> Any:
    """Look up a chat and use cached data unless refresh is requested."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    key = (transport, target)
    if not refresh:
        cached = self.chat_cache.get(key)
        if cached is not None:
            return cached
    if transport == "bot":
        info = await self.bot_req("getChat", chat_id=target)
    else:
        if self.mt is None:
            raise RuntimeError("mt net is not configured")
        peer = await self.mt.resolve_peer(target)
        info = await self.mt_req("messages.getPeerDialogs", peers=[{"_": "inputDialogPeer", "peer": peer}])
    self.chat_cache.put(key, info)
    return info


async def typed_peer(self: AppCore, target: Any, kind: str) -> dict[str, Any]:
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    from goygram import ext

    peer = cast(dict[str, Any], ext.deserialize_constructor(await self.mt.resolve_peer(target)))
    ctor = peer.get("_")
    if kind == "user" and ctor == "inputPeerSelf":
        return {"_": "inputUserSelf"}
    expected = "inputPeerUser" if kind == "user" else "inputPeerChannel"
    if ctor != expected:
        raise ValueError("expected a " + kind + " peer")
    peer["_"] = "inputUser" if kind == "user" else "inputChannel"
    return peer


async def get_user(self: AppCore, user_id: int | str, *, via: str | None = None, refresh: bool = False) -> Any:
    """Look up a user and use cached data unless refresh is requested."""
    transport = self.via(user_id, via)
    target = self.raw_chat(user_id)
    key = (transport, target)
    if not refresh:
        cached = self.user_cache.get(key)
        if cached is not None:
            return cached
    if transport == "bot":
        info = await self.bot_req("getChat", chat_id=target)
    else:
        if self.mt is None:
            raise RuntimeError("mt net is not configured")
        info = await self.mt_req("users.getUsers", id=[await self.typed_peer(target, "user")])
        info = find_ctor(info, "user") or info
    self.user_cache.put(key, info)
    return info


async def iter_participants(
    self: AppCore, chat_id: int | str, *, limit: int = 0, batch: int = 200, search: str = ""
) -> AsyncIterator[Any]:
    """Iterate through MTProto participants, optionally matching a search."""
    if self.mt is None:
        raise RuntimeError("iter_participants requires the mtproto transport")
    target = self.raw_chat(chat_id)
    peer = await self.typed_peer(target, "channel")
    offset = 0
    seen = 0
    while True:
        res = await self.mt_req(
            "channels.getParticipants",
            channel=peer,
            filter={"_": "channelParticipantsSearch", "q": search},
            offset=offset,
            limit=batch,
            hash=0,
        )
        users: list[object] | None = None
        inner: dict[str, Any] | None = res.get("result") if isinstance(res.get("result"), dict) else res
        users = inner.get("participants") if isinstance(inner, dict) else None
        if not users:
            return
        for u in users:
            yield u
            seen += 1
            if limit and seen >= limit:
                return
        if len(users) < batch:
            return
        offset += len(users)


async def get_forum_topics(
    self: AppCore,
    chat_id: int | str,
    *,
    query: str | None = None,
    limit: int = 100,
    offset_topic: int = 0,
    via: str | None = None,
) -> Any:
    """Fetch a page of topics from an MTProto forum chat."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        data: dict[str, Any] = {"chat_id": target, "limit": min(limit, 100)}
        if query:
            data["search_query"] = query
        return await self.bot_req("getForumTopics", **data)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    data = {"peer": peer, "offset_date": 0, "offset_id": 0, "offset_topic": int(offset_topic), "limit": min(limit, 100)}
    if query:
        data["q"] = query
    else:
        data["q"] = ""
    return await self.mt_req("messages.getForumTopics", **data)


async def get_chat_info(self: AppCore, chat_id: int | str, *, full: bool = False, via: str | None = None) -> Any:
    """Get chat information and optional full MTProto details."""
    target = self.raw_chat(chat_id)
    transport = self.via(chat_id, via)
    if transport == "bot":
        return await self.bot_req("getChat", chat_id=target)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    if full:
        res = await self.mt_req("messages.getPeerDialogs", peers=[{"_": "inputDialogPeer", "peer": peer}])
        inner: dict[str, Any] | None = res.get("result", res)
        dialogs: list[object] | None = inner.get("dialogs") if isinstance(inner, dict) else None
        if dialogs:
            return dialogs[0]
        return res
    res = await self.mt_req("messages.getPeerDialogs", peers=[{"_": "inputDialogPeer", "peer": peer}])
    inner = res.get("result", res)
    chats: list[object] | None = inner.get("chats") if isinstance(inner, dict) else None
    users: list[object] | None = inner.get("users") if isinstance(inner, dict) else None
    if chats:
        return chats[0]
    if users:
        return users[0]
    return res


async def set_chat_title(self: AppCore, chat_id: int | str, title: str, *, via: str | None = None) -> Any:
    """Change the title of a chat."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        return await self.bot_req("setChatTitle", chat_id=target, title=title)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.typed_peer(target, "channel")
    return await self.mt_req("channels.editTitle", channel=peer, title=title)


async def set_chat_about(self: AppCore, chat_id: int | str, about: str, *, via: str | None = None) -> Any:
    """Change the description of a chat."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        return await self.bot_req("setChatDescription", chat_id=target, description=about)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    return await self.mt_req("messages.editChatAbout", peer=peer, about=about)


async def create_invite_link(
    self: AppCore,
    chat_id: int | str,
    *,
    name: str | None = None,
    expires: int | None = None,
    member_limit: int | None = None,
    via: str | None = None,
) -> Any:
    """Create a chat invite link with optional expiry or member limit."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        data: dict[str, Any] = {"chat_id": target}
        if name:
            data["name"] = name
        if expires:
            data["expire_date"] = expires
        if member_limit:
            data["member_limit"] = member_limit
        return await self.bot_req("createChatInviteLink", **data)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    return await self.mt_req(
        "messages.exportChatInvite", peer=peer, title=name, expire_date=expires, usage_limit=member_limit
    )


async def join_chat(self: AppCore, chat_id: int | str, *, via: str | None = None) -> Any:
    """Join a chat through a Telegram account using MTProto."""
    if self.mt is None:
        raise RuntimeError("join_chat requires the mtproto transport")
    target = self.raw_chat(chat_id)
    peer = await self.typed_peer(target, "channel")
    return await self.mt_req("channels.joinChannel", **{"channel": peer})


async def leave_chat(self: AppCore, chat_id: int | str, *, via: str | None = None) -> Any:
    """Leave a chat through the configured transport."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        return await self.bot_req("leaveChat", chat_id=target)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.typed_peer(target, "channel")
    return await self.mt_req("channels.leaveChannel", **{"channel": peer})


async def get_invite_links(
    self: AppCore,
    chat_id: int | str,
    *,
    admin_id: int | str | None = None,
    revoked: bool = False,
    limit: int = 100,
    via: str | None = None,
) -> Any:
    """List invite links through MTProto, optionally by creator."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        return await self.bot_req("getChat", chat_id=target)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    admin = await self.typed_peer(self.raw_chat(admin_id) if admin_id is not None else "me", "user")
    return await self.mt_req(
        "messages.getExportedChatInvites", peer=peer, admin_id=admin, limit=int(limit), revoked=revoked
    )


async def edit_invite_link(
    self: AppCore,
    chat_id: int | str,
    link: str,
    *,
    name: str | None = None,
    expires: int | None = None,
    member_limit: int | None = None,
    request_needed: bool | None = None,
    revoke: bool = False,
    via: str | None = None,
) -> Any:
    """Update the properties of a chat invite link."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        data: dict[str, Any] = {"chat_id": target, "invite_link": link}
        if name is not None:
            data["name"] = name
        if expires is not None:
            data["expire_date"] = expires
        if member_limit is not None:
            data["member_limit"] = member_limit
        if request_needed is not None:
            data["creates_join_request"] = request_needed
        if revoke:
            return await self.bot_req("revokeChatInviteLink", chat_id=target, invite_link=link)
        return await self.bot_req("editChatInviteLink", **data)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    data = {"peer": peer, "link": link}
    if name is not None:
        data["title"] = name
    if expires is not None:
        data["expire_date"] = expires
    if member_limit is not None:
        data["usage_limit"] = member_limit
    if request_needed is not None:
        data["request_needed"] = request_needed
    if revoke:
        data["revoked"] = True
    return await self.mt_req("messages.editExportedChatInvite", **data)


async def revoke_invite_link(self: AppCore, chat_id: int | str, link: str, *, via: str | None = None) -> Any:
    """Revoke an existing chat invite link."""
    return await self.edit_invite_link(chat_id, link, revoke=True, via=via)
