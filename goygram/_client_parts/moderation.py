from __future__ import annotations

from typing import Any, cast
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from goygram._client_core import AppCore


async def mt_moderation_peer(self: AppCore, target: int | str) -> dict[str, Any]:
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    from goygram import ext

    peer = cast(dict[str, Any], ext.deserialize_constructor(await self.mt.resolve_peer(target)))
    if peer.get("_") not in {"inputPeerChat", "inputPeerChannel"}:
        raise ValueError("expected a basic group, supergroup, or channel peer")
    return peer


async def mt_remove_basic_member(self: AppCore, peer: dict[str, Any], user_id: int | str) -> Any:
    user = await self.typed_peer(self.raw_chat(user_id), "user")
    return await self.mt_req("messages.deleteChatUser", chat_id=peer["chat_id"], user_id=user)


async def mt_edit_member_banned(
    self: AppCore, peer: dict[str, Any], user_id: int | str, rights: dict[str, Any]
) -> dict[str, Any]:
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    participant = await self.mt.resolve_peer(self.raw_chat(user_id))
    return await self.mt_req(
        "channels.editBanned", channel=dict(peer, _="inputChannel"), participant=participant, banned_rights=rights
    )


async def ban_member(
    self: AppCore, chat_id: int | str, user_id: int | str, *, until: int | None = None, via: str | None = None
) -> Any:
    """Ban a member where supported, or remove them from a basic group."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        data: dict[str, Any] = {"chat_id": target, "user_id": self.raw_chat(user_id)}
        if until is not None:
            data["until_date"] = until
        return await self.bot_req("banChatMember", **data)
    peer = await mt_moderation_peer(self, target)
    if peer["_"] == "inputPeerChat":
        if until:
            raise NotImplementedError("Timed bans are not supported in a basic group; only removal is available")
        return await mt_remove_basic_member(self, peer, user_id)
    return await mt_edit_member_banned(
        self,
        peer,
        user_id,
        {
            "_": "chatBannedRights",
            "until_date": int(until or 0),
            "view_messages": True,
        },
    )


async def unban_member(self: AppCore, chat_id: int | str, user_id: int | str, *, via: str | None = None) -> Any:
    """Lift a ban where the chat supports a separate unban operation."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        return await self.bot_req(
            "unbanChatMember", chat_id=target, user_id=self.raw_chat(user_id), only_if_banned=True
        )
    peer = await mt_moderation_peer(self, target)
    if peer["_"] == "inputPeerChat":
        raise NotImplementedError("There is no separate unban operation for a basic group")
    return await mt_edit_member_banned(
        self,
        peer,
        user_id,
        {
            "_": "chatBannedRights",
            "until_date": 0,
            "view_messages": False,
        },
    )


async def kick_member(self: AppCore, chat_id: int | str, user_id: int | str, *, via: str | None = None) -> Any:
    """Remove a participant while allowing rejoining where supported."""
    if self.via(chat_id, via) == "bot":
        await self.ban_member(chat_id, user_id, via=via)
        return await self.unban_member(chat_id, user_id, via=via)
    peer = await mt_moderation_peer(self, self.raw_chat(chat_id))
    if peer["_"] == "inputPeerChat":
        return await mt_remove_basic_member(self, peer, user_id)
    result = await mt_edit_member_banned(
        self,
        peer,
        user_id,
        {
            "_": "chatBannedRights",
            "until_date": 0,
            "view_messages": True,
        },
    )
    if result.get("ok") is False:
        return result
    return await mt_edit_member_banned(
        self,
        peer,
        user_id,
        {
            "_": "chatBannedRights",
            "until_date": 0,
            "view_messages": False,
        },
    )


async def promote_member(
    self: AppCore,
    chat_id: int | str,
    user_id: int | str,
    *,
    rights: dict[str, bool] | None = None,
    title: str | None = None,
    via: str | None = None,
) -> Any:
    """Grant supported administrator rights to a participant."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    r = rights or {}
    if transport == "bot":
        data: dict[str, Any] = {"chat_id": target, "user_id": self.raw_chat(user_id)}
        mapping = {
            "can_change_info": "can_change_info",
            "can_delete_messages": "can_delete_messages",
            "can_invite_users": "can_invite_users",
            "can_pin_messages": "can_pin_messages",
            "can_promote_members": "can_promote_members",
            "can_restrict_members": "can_restrict_members",
            "can_manage_video_chats": "can_manage_video_chats",
            "can_manage_chat": "can_manage_chat",
        }
        for k, bk in mapping.items():
            if k in r:
                data[bk] = bool(r[k])
        if title:
            data["custom_title"] = title
        return await self.bot_req("promoteChatMember", **data)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.typed_peer(target, "channel")
    uper = await self.typed_peer(self.raw_chat(user_id), "user")
    admin: dict[str, Any] = {"_": "chatAdminRights"}
    for k, v in r.items():
        admin[k] = bool(v)
    data = {"channel": peer, "user_id": uper, "admin_rights": admin}
    if title:
        data["rank"] = title
    return await self.mt_req("channels.editAdmin", **data)


async def restrict_member(
    self: AppCore,
    chat_id: int | str,
    user_id: int | str,
    rights: dict[str, bool] | None = None,
    *,
    until: int | None = None,
    via: str | None = None,
) -> Any:
    """Set supported per-member restrictions in a chat."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    r = rights or {}
    if transport == "bot":
        data: dict[str, Any] = {"chat_id": target, "user_id": self.raw_chat(user_id)}
        mapping = {
            "send_messages": "can_send_messages",
            "send_polls": "can_send_polls",
            "add_members": "can_invite_users",
            "pin_messages": "can_pin_messages",
            "invite_members": "can_invite_users",
            "change_info": "can_change_info",
        }
        data["permissions"] = {bk: not bool(r[k]) for k, bk in mapping.items() if k in r}
        if "send_media" in r:
            data["permissions"].update(
                {
                    "can_send_" + kind: not bool(r["send_media"])
                    for kind in ("audios", "documents", "photos", "videos", "video_notes", "voice_notes")
                }
            )
        if until is not None:
            data["until_date"] = until
        return await self.bot_req("restrictChatMember", **data)
    peer = await mt_moderation_peer(self, target)
    if peer["_"] == "inputPeerChat":
        raise NotImplementedError("Per-member restrictions are not supported in a basic group")
    banned = {"_": "chatBannedRights", "until_date": int(until or 0)}
    for k, v in r.items():
        banned[k] = bool(v)
    return await mt_edit_member_banned(self, peer, user_id, banned)


async def demote_member(self: AppCore, chat_id: int | str, user_id: int | str, *, via: str | None = None) -> Any:
    """Remove a participant's administrator rights."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        data = {"chat_id": target, "user_id": self.raw_chat(user_id)}
        for k in (
            "can_change_info",
            "can_delete_messages",
            "can_invite_users",
            "can_pin_messages",
            "can_promote_members",
            "can_restrict_members",
            "can_manage_video_chats",
            "can_manage_chat",
        ):
            data[k] = False
        return await self.bot_req("promoteChatMember", **data)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.typed_peer(target, "channel")
    uper = await self.typed_peer(self.raw_chat(user_id), "user")
    return await self.mt_req("channels.editAdmin", channel=peer, user_id=uper, admin_rights={"_": "chatAdminRights"})


async def set_slow_mode(self: AppCore, chat_id: int | str, seconds: int, *, via: str | None = None) -> Any:
    """Set a group's slow-mode interval through MTProto."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        raise NotImplementedError("set_slow_mode requires the mtproto transport")
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.typed_peer(target, "channel")
    return await self.mt_req("channels.editSlowMode", channel=peer, slowmode_seconds=int(seconds))


async def approve_join_request(self: AppCore, chat_id: int | str, user_id: int | str, *, via: str | None = None) -> Any:
    """Approve a pending request to join a chat."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        return await self.bot_req("approveChatJoinRequest", chat_id=target, user_id=self.raw_chat(user_id))
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    return await self.mt_req(
        "messages.hideChatJoinRequest",
        peer=peer,
        user_id=await self.typed_peer(self.raw_chat(user_id), "user"),
        approved=True,
    )


async def decline_join_request(self: AppCore, chat_id: int | str, user_id: int | str, *, via: str | None = None) -> Any:
    """Decline a pending request to join a chat."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        return await self.bot_req("declineChatJoinRequest", chat_id=target, user_id=self.raw_chat(user_id))
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    return await self.mt_req(
        "messages.hideChatJoinRequest",
        peer=peer,
        user_id=await self.typed_peer(self.raw_chat(user_id), "user"),
        approved=False,
    )
