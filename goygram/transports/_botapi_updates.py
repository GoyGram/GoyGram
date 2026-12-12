from __future__ import annotations

from typing import Any, cast


def _object_id(value: object) -> object:
    return cast(dict[str, object], value).get("id") if isinstance(value, dict) else None


_EXTENDED_UPDATE_KINDS = {
    "poll_answer": "poll",
    "chat_join_request": "member",
    "pre_checkout_query": "update",
    "shipping_query": "update",
    "message_reaction": "update",
    "message_reaction_count": "update",
}


def normalize_poll(update: dict[str, Any], poll: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "poll",
        "src": "bot",
        "upd_id": update.get("update_id"),
        "poll_id": poll.get("id"),
        "question": poll.get("question", ""),
        "is_closed": bool(poll.get("is_closed", False)),
        "raw": update,
    }


def normalize_member(update: dict[str, Any], member: dict[str, Any]) -> dict[str, Any]:
    chat: dict[str, object] = member.get("chat") or {}
    sender: dict[str, object] = member.get("from") or {}
    previous_member: dict[str, Any] = member.get("old_chat_member") or {}
    current_member: dict[str, Any] = member.get("new_chat_member") or {}
    target: dict[str, object] = current_member.get("user") or previous_member.get("user") or {}
    return {
        "kind": "member",
        "src": "bot",
        "update_type": "chat_member" if "chat_member" in update else "my_chat_member",
        "upd_id": update.get("update_id"),
        "chat_id": chat.get("id"),
        "from_id": sender.get("id"),
        "user_id": target.get("id"),
        "old_status": previous_member.get("status"),
        "new_status": current_member.get("status"),
        "raw": update,
    }


def normalize_callback(update: dict[str, Any], callback: dict[str, Any]) -> dict[str, Any]:
    message: dict[str, Any] = callback.get("message") or {}
    chat: dict[str, Any] = message.get("chat") or {}
    sender: dict[str, Any] = callback.get("from") or {}
    return {
        "kind": "cb",
        "src": "bot",
        "update_type": "callback_query",
        "upd_id": update.get("update_id"),
        "query_id": callback.get("id"),
        "msg_id": message.get("message_id"),
        "chat_id": chat.get("id"),
        "from_id": sender.get("id"),
        "inline_message_id": callback.get("inline_message_id"),
        "data": callback.get("data", ""),
        "text": (message.get("text") or message.get("caption") or ""),
        "raw": update,
    }


def normalize_inline(update: dict[str, Any], inline: dict[str, Any]) -> dict[str, Any]:
    sender: dict[str, Any] = inline.get("from") or {}
    return {
        "kind": "inline",
        "src": "bot",
        "update_type": "inline_query",
        "upd_id": update.get("update_id"),
        "query_id": inline.get("id"),
        "from_id": sender.get("id"),
        "query": inline.get("query", ""),
        "offset": inline.get("offset", ""),
        "chat_type": inline.get("chat_type"),
        "location": inline.get("location"),
        "raw": update,
    }


def normalize_chosen_inline_result(update: dict[str, Any], chosen: dict[str, Any]) -> dict[str, Any]:
    sender: dict[str, Any] = chosen.get("from") or {}
    return {
        "kind": "update",
        "src": "bot",
        "update_type": "chosen_inline_result",
        "upd_id": update.get("update_id"),
        "result_id": chosen.get("result_id"),
        "from_id": sender.get("id"),
        "query": chosen.get("query", ""),
        "inline_message_id": chosen.get("inline_message_id"),
        "raw": update,
    }


def normalize_extended(update: dict[str, Any]) -> dict[str, Any]:
    update_type = next((key for key in update if key != "update_id"), "unknown")
    event: dict[str, Any] = {
        "kind": "update",
        "src": "bot",
        "upd_id": update.get("update_id"),
        "update_type": update_type,
        "raw": update,
    }
    kind = _EXTENDED_UPDATE_KINDS.get(update_type)
    if kind is None:
        return event
    payload: dict[str, Any] | None = update.get(update_type)
    if not isinstance(payload, dict) or not payload:
        return event
    event["kind"] = kind
    event["raw_update"] = payload
    if update_type == "poll_answer":
        voter = _object_id(payload.get("user"))
        event.update(
            poll_id=payload.get("poll_id"),
            from_id=voter,
            user_id=voter,
            voter_chat_id=_object_id(payload.get("voter_chat")),
            option_ids=payload.get("option_ids"),
        )
    elif update_type == "chat_join_request":
        requester = _object_id(payload.get("from"))
        event.update(chat_id=_object_id(payload.get("chat")), from_id=requester, user_id=requester)
    elif update_type in ("pre_checkout_query", "shipping_query"):
        event.update(query_id=payload.get("id"), from_id=_object_id(payload.get("from")))
    else:
        event.update(
            chat_id=_object_id(payload.get("chat")),
            msg_id=payload.get("message_id"),
            reactions=payload.get("new_reaction" if update_type == "message_reaction" else "reactions"),
            from_id=_object_id(payload.get("user")),
            actor_chat_id=_object_id(payload.get("actor_chat")),
        )
    return event


def normalize_update(update: dict[str, Any]) -> dict[str, Any] | None:
    poll: dict[str, Any] | None = update.get("poll")
    if isinstance(poll, dict):
        return normalize_poll(update, poll)
    member: dict[str, Any] | None = update.get("chat_member") or update.get("my_chat_member")
    if isinstance(member, dict):
        return normalize_member(update, member)
    callback: dict[str, Any] | None = update.get("callback_query")
    if isinstance(callback, dict):
        return normalize_callback(update, callback)
    inline: dict[str, Any] | None = update.get("inline_query")
    if isinstance(inline, dict):
        return normalize_inline(update, inline)
    chosen: dict[str, Any] | None = update.get("chosen_inline_result")
    if isinstance(chosen, dict):
        return normalize_chosen_inline_result(update, chosen)
    for message_key in ("message", "edited_message", "channel_post", "edited_channel_post"):
        if not isinstance(update.get(message_key), dict):
            continue
        message = update[message_key]
        chat: dict[str, Any] = message.get("chat") or {}
        sender: dict[str, Any] = message.get("from") or {}
        text = message.get("text")
        if text is None:
            text = message.get("caption") or ""
        return {
            "kind": "edit" if message_key.startswith("edited_") else "msg",
            "src": "bot",
            "update_type": message_key,
            "upd_id": update.get("update_id"),
            "msg_id": message.get("message_id"),
            "chat_id": chat.get("id"),
            "from_id": sender.get("id"),
            "text": text,
            "raw": update,
        }
    return normalize_extended(update)
