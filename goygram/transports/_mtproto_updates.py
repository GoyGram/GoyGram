from __future__ import annotations

from typing import Any, cast


def _participant(update: dict[str, Any], update_type: str) -> dict[str, Any]:
    chat_id = update.get("chat_id")
    if update_type == "updateChannelParticipant" and chat_id is None:
        channel_id = update.get("channel_id")
        chat_id = -1000000000000 - int(channel_id) if channel_id is not None else None
    return {
        "kind": "member",
        "chat_id": chat_id,
        "from_id": update.get("actor_id"),
        "user_id": update.get("user_id"),
        "old_status": update.get("prev_participant"),
        "new_status": update.get("new_participant"),
        "invite": update.get("invite"),
        "date": update.get("date"),
        "qts": update.get("qts"),
        "via_chatlist": update.get("via_chatlist", False),
        "update_type": update_type,
        "raw_update": update,
    }


def _callback(update: dict[str, Any], update_type: str) -> dict[str, Any]:
    peer: dict[str, Any] | None = update.get("peer") or {}
    if not isinstance(peer, dict):
        peer = {}
    peer_kind = peer.get("_")
    chat_id = (
        peer.get("user_id")
        if peer_kind == "peerUser"
        else -(peer.get("chat_id") or 0)
        if peer_kind == "peerChat"
        else -1000000000000 - peer.get("channel_id", 0)
        if peer_kind == "peerChannel"
        else None
    )
    payload = update.get("data")
    if isinstance(payload, str):
        try:
            payload = bytes.fromhex(payload)
        except ValueError:
            payload = payload.encode()
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", "replace")
    return {
        "kind": "cb",
        "src": "mt",
        "update_type": update_type,
        "query_id": update.get("query_id"),
        "msg_id": update.get("msg_id"),
        "chat_id": chat_id,
        "from_id": update.get("user_id"),
        "data": payload,
        "chat_instance": update.get("chat_instance"),
        "raw_update": update,
    }


def _inline_query(update: dict[str, Any], update_type: str) -> dict[str, Any]:
    return {
        "kind": "inline",
        "src": "mt",
        "update_type": update_type,
        "query_id": update.get("query_id"),
        "from_id": update.get("user_id"),
        "query": update.get("query", ""),
        "offset": update.get("offset", ""),
        "raw_update": update,
    }


def _inline_send(update: dict[str, Any], update_type: str) -> dict[str, Any]:
    return {
        "kind": "update",
        "src": "mt",
        "update_type": update_type,
        "result_id": update.get("id"),
        "from_id": update.get("user_id"),
        "query": update.get("query", ""),
        "msg_id": update.get("msg_id"),
        "raw_update": update,
    }


def _typing(update: dict[str, Any], update_type: str) -> dict[str, Any]:
    action: dict[str, object] | None = update.get("action")
    typing_kind = "typing"
    if isinstance(action, dict):
        typing_kind = "cancel" if action.get("_") == "sendMessageCancelAction" else "typing"
    chat_id = update.get("chat_id") or update.get("channel_id") or update.get("user_id")
    if update_type == "updateChannelUserTyping" and isinstance(update.get("channel_id"), int):
        chat_id = -1000000000000 - update["channel_id"]
    elif update_type == "updateChatUserTyping" and isinstance(chat_id, int):
        chat_id = -chat_id
    return {
        "kind": "update",
        "src": "mt",
        "update_type": update_type,
        "typing": typing_kind,
        "chat_id": chat_id,
        "from_id": update.get("user_id") or update.get("from_id"),
        "action": action,
        "raw_update": update,
    }


def _story(update: dict[str, Any], update_type: str) -> dict[str, Any]:
    story: dict[str, object] | None = update.get("story")
    peer: dict[str, Any] | None = update.get("peer") or {}
    if not isinstance(peer, dict):
        peer = {}
    peer_kind = peer.get("_")
    peer_user_id = peer.get("user_id")
    peer_channel_id = peer.get("channel_id")
    owner_id = (
        peer_user_id
        if peer_kind == "peerUser"
        else -peer_channel_id
        if peer_kind == "peerChannel" and isinstance(peer_channel_id, int)
        else update.get("user_id")
    )
    return {
        "kind": "update",
        "src": "mt",
        "update_type": update_type,
        "owner_id": owner_id,
        "story_id": (story.get("id") if isinstance(story, dict) else None)
        or update.get("story_id")
        or update.get("max_id"),
        "story": story,
        "raw_update": update,
    }


def _folder(update: dict[str, Any], update_type: str) -> dict[str, Any]:
    return {
        "kind": "update",
        "src": "mt",
        "update_type": update_type,
        "folder_id": update.get("folder_id") or update.get("id"),
        "order": update.get("order"),
        "peers": update.get("peers"),
        "raw_update": update,
    }


def _boost(update: dict[str, Any], update_type: str) -> dict[str, Any]:
    boost = update.get("boost")
    channel_id = update.get("channel_id")
    return {
        "kind": "update",
        "src": "mt",
        "update_type": update_type,
        "boost": boost,
        "chat_id": -1000000000000 - channel_id if isinstance(channel_id, int) else None,
        "from_id": update.get("user_id"),
        "raw_update": update,
    }


def _reaction(update: dict[str, Any], update_type: str) -> dict[str, Any]:
    reactor = update.get("actor_id") or update.get("user_id") or update.get("from_id")
    channel_id = update.get("channel_id")
    return {
        "kind": "update",
        "src": "mt",
        "update_type": update_type,
        "chat_id": -1000000000000 - channel_id if isinstance(channel_id, int) else update.get("chat_id"),
        "msg_id": update.get("msg_id") or update.get("message_id") or update.get("id"),
        "reactions": update.get("reactions") or update.get("new_reactions"),
        "from_id": reactor,
        "raw_update": update,
    }


def _join_request(update: dict[str, Any], update_type: str) -> dict[str, Any]:
    peer: dict[str, Any] | None = update.get("peer") or {}
    if not isinstance(peer, dict):
        peer = {}
    peer_kind = peer.get("_")
    peer_chat_id = peer.get("chat_id")
    peer_channel_id = peer.get("channel_id")
    chat_id = (
        peer_chat_id
        if peer_kind == "peerChat"
        else -1000000000000 - peer_channel_id
        if peer_kind == "peerChannel" and isinstance(peer_channel_id, int)
        else None
    )
    if isinstance(chat_id, int) and peer_kind == "peerChat":
        chat_id = -chat_id
    return {
        "kind": "update",
        "src": "mt",
        "update_type": update_type,
        "chat_id": chat_id,
        "from_id": update.get("user_id") or update.get("actor_id"),
        "invite": update.get("invite") or update.get("invite_about"),
        "recent_requesters": update.get("recent_requesters"),
        "raw_update": update,
    }


def _draft(update: dict[str, Any], update_type: str) -> dict[str, Any]:
    peer: dict[str, Any] | None = update.get("peer") or {}
    if not isinstance(peer, dict):
        peer = {}
    peer_kind = peer.get("_")
    peer_user_id = peer.get("user_id")
    peer_chat_id = peer.get("chat_id")
    peer_channel_id = peer.get("channel_id")
    draft_chat = (
        peer_user_id
        if peer_kind == "peerUser"
        else -peer_chat_id
        if peer_kind == "peerChat" and isinstance(peer_chat_id, int)
        else -1000000000000 - peer_channel_id
        if peer_kind == "peerChannel" and isinstance(peer_channel_id, int)
        else None
    )
    return {
        "kind": "update",
        "src": "mt",
        "update_type": update_type,
        "chat_id": draft_chat,
        "draft": update.get("draft"),
        "raw_update": update,
    }


def _pinned(update: dict[str, Any], update_type: str) -> dict[str, Any]:
    channel_id = update.get("channel_id")
    return {
        "kind": "update",
        "src": "mt",
        "update_type": update_type,
        "chat_id": -1000000000000 - channel_id if isinstance(channel_id, int) else update.get("chat_id"),
        "msg_ids": update.get("messages"),
        "pinned": bool(update.get("pinned", True)),
        "pts": update.get("pts"),
        "raw_update": update,
    }


def _read_history(update: dict[str, Any], update_type: str) -> dict[str, Any]:
    peer: dict[str, Any] | None = update.get("peer") or {}
    if not isinstance(peer, dict):
        peer = {}
    peer_kind = peer.get("_")
    peer_user_id = peer.get("user_id")
    peer_chat_id = peer.get("chat_id")
    peer_channel_id = peer.get("channel_id")
    read_chat = (
        peer_user_id
        if peer_kind == "peerUser"
        else -peer_chat_id
        if peer_kind == "peerChat" and isinstance(peer_chat_id, int)
        else -1000000000000 - peer_channel_id
        if peer_kind == "peerChannel" and isinstance(peer_channel_id, int)
        else None
    )
    channel_id = update.get("channel_id")
    return {
        "kind": "update",
        "src": "mt",
        "update_type": update_type,
        "chat_id": -1000000000000 - channel_id if isinstance(channel_id, int) else read_chat,
        "max_id": update.get("max_id") or update.get("max_read_id"),
        "raw_update": update,
    }


def _user(update: dict[str, Any], update_type: str) -> dict[str, Any]:
    return {
        "kind": "update",
        "src": "mt",
        "update_type": update_type,
        "user_id": update.get("user_id") or update.get("user")
        if not isinstance(update.get("user"), dict)
        else cast(dict[str, object], update.get("user") or {}).get("id"),
        "status": update.get("status"),
        "raw_update": update,
    }


def _service(update: dict[str, Any], update_type: str) -> dict[str, Any]:
    return {
        "kind": "update",
        "src": "mt",
        "update_type": update_type,
        "type": update.get("type"),
        "text": update.get("message", {}).get("message", "")
        if isinstance(update.get("message"), dict)
        else update.get("message", ""),
        "msg": update.get("message"),
        "inbox_date": update.get("inbox_date"),
        "raw_update": update,
    }


def _delete(update: dict[str, Any], update_type: str) -> dict[str, Any]:
    channel_id = update.get("channel_id")
    return {
        "kind": "update",
        "src": "mt",
        "update_type": update_type,
        "chat_id": -1000000000000 - channel_id if isinstance(channel_id, int) else None,
        "msg_ids": update.get("messages"),
        "pts": update.get("pts"),
        "raw_update": update,
    }


_NORMALIZERS = {
    "updateChatParticipant": _participant,
    "updateChannelParticipant": _participant,
    "updateBotCallbackQuery": _callback,
    "updateInlineBotCallbackQuery": _callback,
    "updateBotInlineQuery": _inline_query,
    "updateBotInlineSend": _inline_send,
    "updateUserTyping": _typing,
    "updateChatUserTyping": _typing,
    "updateChannelUserTyping": _typing,
    "updateEncryptedChatTyping": _typing,
    "updateStory": _story,
    "updateReadStories": _story,
    "updateStoryID": _story,
    "updateStoriesStealthMode": _story,
    "updateSentStoryReaction": _story,
    "updateFolderPeers": _folder,
    "updateDialogFilter": _folder,
    "updateDialogFilterOrder": _folder,
    "updateDialogFilters": _folder,
    "updateBotChatBoost": _boost,
    "updateMessageReactions": _reaction,
    "updateBotMessageReaction": _reaction,
    "updateBotMessageReactions": _reaction,
    "updatePendingJoinRequests": _join_request,
    "updateBotChatInviteRequester": _join_request,
    "updateDraftMessage": _draft,
    "updatePinnedMessages": _pinned,
    "updatePinnedChannelMessages": _pinned,
    "updateReadHistoryInbox": _read_history,
    "updateReadHistoryOutbox": _read_history,
    "updateReadChannelInbox": _read_history,
    "updateReadChannelOutbox": _read_history,
    "updateReadMessagesContents": _read_history,
    "updateReadChannelDiscussionInbox": _read_history,
    "updateReadChannelDiscussionOutbox": _read_history,
    "updateUserStatus": _user,
    "updateUserName": _user,
    "updateUserPhone": _user,
    "updateUserEmojiStatus": _user,
    "updatePeerBlocked": _user,
    "updatePrivacy": _user,
    "updateUser": _user,
    "updateServiceNotification": _service,
    "updateDeleteMessages": _delete,
    "updateDeleteChannelMessages": _delete,
}


def normalize_update(update: dict[str, Any], update_type: str) -> dict[str, Any]:
    normalize = _NORMALIZERS.get(update_type)
    if normalize is not None:
        return normalize(update, update_type)
    return {"kind": "update", "update_type": update_type, "raw": update}


def normalize_message(decoded: dict[str, Any], self_id: int) -> dict[str, Any] | None:
    kind = decoded.get("_")
    if kind in {"updateNewMessage", "updateNewChannelMessage", "updateEditMessage", "updateEditChannelMessage"}:
        decoded = cast(dict[str, Any], decoded.get("message", {}))
        kind = decoded.get("_")
    is_out = bool(decoded.get("out"))
    if kind == "updateShortSentMessage":
        return {
            "kind": "msg",
            "msg_id": decoded["id"],
            "chat_id": decoded.get("chat_id", self_id),
            "from_id": self_id,
            "text": decoded.get("message", ""),
            "is_me": True,
            "media": decoded.get("media"),
            "reply_to": decoded.get("reply_to"),
        }
    if kind == "updateShortMessage":
        peer_id = decoded.get("user_id")
        is_out = is_out or bool(int(decoded.get("flags") or 0) & 2)
        return {
            "kind": "msg",
            "msg_id": decoded["id"],
            "chat_id": peer_id,
            "from_id": self_id if is_out else peer_id,
            "text": decoded.get("message", ""),
            "is_me": is_out or peer_id == self_id,
        }
    if kind == "updateShortChatMessage":
        chat_id = decoded.get("chat_id")
        if not isinstance(chat_id, (int, str)):
            return None
        return {
            "kind": "msg",
            "msg_id": decoded["id"],
            "chat_id": -int(chat_id),
            "from_id": self_id if is_out else decoded.get("from_id"),
            "text": decoded.get("message", ""),
            "is_me": is_out or decoded.get("from_id") == self_id,
        }
    if kind == "message":
        peer = decoded.get("peer_id", {})
        peer_kind = peer.get("_")
        peer_id = (
            peer.get("user_id")
            if peer_kind == "peerUser"
            else peer.get("chat_id")
            if peer_kind == "peerChat"
            else peer.get("channel_id")
        )
        if peer_id is None:
            return None
        chat_id = (
            int(peer_id)
            if peer_kind == "peerUser"
            else -int(peer_id)
            if peer_kind == "peerChat"
            else -1000000000000 - int(peer_id)
        )
        from_peer: dict[str, int] | int | None = decoded.get("from_id")
        if isinstance(from_peer, dict):
            from_id = from_peer.get("user_id")
        else:
            from_id = from_peer if isinstance(from_peer, int) else None
        is_out = is_out or from_id == self_id or (peer_kind == "peerUser" and int(peer_id) == self_id)
        if from_peer is None and peer_kind == "peerUser" and not is_out:
            from_id = int(peer_id)
        return {
            "kind": "msg",
            "msg_id": decoded["id"],
            "chat_id": chat_id,
            "from_id": self_id if is_out else from_id,
            "text": decoded.get("message", ""),
            "is_me": is_out,
            "media": decoded.get("media"),
            "reply_to": decoded.get("reply_to"),
        }
    return None
