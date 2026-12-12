from __future__ import annotations

from typing import Any
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from goygram._client_core import AppCore


async def save_draft(
    self: AppCore, chat_id: int | str, text: str, *, reply_to: int | None = None, via: str | None = None
) -> Any:
    """Save an MTProto message draft without sending it."""
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(self.raw_chat(chat_id))
    data: dict[str, Any] = {"peer": peer, "message": text}
    if reply_to is not None:
        data["reply_to"] = {"_": "inputReplyToMessage", "reply_to_msg_id": int(reply_to)}
    return await self.mt_req("messages.saveDraft", **data)


async def get_all_drafts(self: AppCore, *, via: str | None = None) -> Any:
    """Retrieve account drafts through MTProto."""
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    return await self.mt_req("messages.getAllDrafts")


async def get_scheduled_messages(self: AppCore, chat_id: int | str, *, via: str | None = None) -> Any:
    """Retrieve the scheduled message history for a chat."""
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(self.raw_chat(chat_id))
    return await self.mt_req("messages.getScheduledHistory", peer=peer, hash=0)


async def send_scheduled(
    self: AppCore,
    chat_id: int | str,
    text: str,
    schedule_date: int,
    *,
    via: str | None = None,
    reply_to: int | None = None,
    kbd: Any | None = None,
    **kw: Any,
) -> Any:
    """Schedule a message for a future Unix timestamp."""
    return await self.send_msg(
        chat_id, text, via=via, reply_to=reply_to, kbd=kbd, schedule_date=int(schedule_date), **kw
    )


async def delete_scheduled(
    self: AppCore, chat_id: int | str, msg_ids: list[int] | int, *, via: str | None = None
) -> Any:
    """Remove scheduled messages from a chat before delivery."""
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(self.raw_chat(chat_id))
    ids = [int(msg_ids)] if isinstance(msg_ids, int) else [int(i) for i in msg_ids]
    return await self.mt_req("messages.deleteScheduledMessages", peer=peer, id=ids)


async def start_takeout(self: AppCore, *, files: bool = False, via: str | None = None) -> Any:
    """Start an MTProto takeout session and return its response."""
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    return await self.mt_req("account.initTakeoutSession", files=files)


async def finish_takeout(self: AppCore, takeout_id: int, *, success: bool = True, via: str | None = None) -> Any:
    """Finish an MTProto takeout session with its success status."""
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    return await self.mt_req("account.finishTakeoutSession", success=success, takeout_id=takeout_id)
