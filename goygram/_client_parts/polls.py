from __future__ import annotations

import secrets
from collections.abc import Sequence
from typing import Any, cast
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from goygram._client_core import AppCore


async def send_poll(
    self: AppCore,
    chat_id: int | str,
    question: str,
    options: list[str],
    *,
    anonymous: bool = True,
    via: str | None = None,
    reply_to: int | None = None,
    **kw: Any,
) -> Any:
    """Create a Telegram poll through the configured transport."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        data = dict(kw)
        data["question"] = question
        data["options"] = [{"text": o, "voter_count": 0} for o in options]
        data["is_anonymous"] = anonymous
        if reply_to is not None:
            data["reply_parameters"] = {"message_id": reply_to}
        return await self.bot_req("sendPoll", chat_id=target, **data)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    media: dict[str, Any] = {
        "_": "inputMediaPoll",
        "question": {"_": "textWithEntities", "text": question, "entities": []},
        "answers": [
            {"_": "pollAnswer", "text": {"_": "textWithEntities", "text": o, "entities": []}, "option": bytes([i])}
            for i, o in enumerate(options)
        ],
    }
    media["poll"] = {
        "_": "poll",
        "id": 0,
        "hash": 0,
        "question": media.pop("question"),
        "answers": media.pop("answers"),
        "public_voters": not anonymous,
    }
    data = dict(kw)
    if reply_to is not None:
        data["reply_to"] = {"_": "inputReplyToMessage", "reply_to_msg_id": int(reply_to)}
    return await self.mt_req(
        "messages.sendMedia", peer=peer, media=media, message="", random_id=secrets.randbits(63), **data
    )


async def vote_poll(self: AppCore, chat_id: int | str, msg_id: int, options: Sequence[int | bytes]) -> Any:
    """Vote in an MTProto poll using option indexes or exact option IDs."""
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    if isinstance(options, (str, bytes, bytearray, memoryview)):
        raise TypeError("pass poll options as a sequence of zero-based indexes or byte IDs")
    indexed = False
    choices = tuple(options)
    for option in cast(Sequence[object], choices):
        if isinstance(option, bytes):
            continue
        if not isinstance(option, int) or isinstance(option, bool):
            raise TypeError("poll options must be zero-based indexes or byte IDs")
        if option < 0:
            raise ValueError("poll option index must be non-negative")
        indexed = True
    peer = await self.mt.resolve_peer(self.raw_chat(chat_id))
    message_id = int(msg_id)
    if not indexed:
        return await self.mt_req("messages.sendVote", peer=peer, msg_id=message_id, options=list(choices))

    from goygram import ext

    decoded = cast(dict[str, Any], ext.deserialize_constructor(peer))
    ids = [{"_": "inputMessageID", "id": message_id}]
    if decoded.get("_") == "inputPeerChannel":
        res = await self.mt_req("channels.getMessages", channel=dict(decoded, _="inputChannel"), id=ids)
    else:
        res = await self.mt_req("messages.getMessages", id=ids)
    if res.get("ok") is False:
        return res
    payload: object = res.get("result", res)
    messages = cast(dict[str, object], payload).get("messages") if isinstance(payload, dict) else None
    answers: list[object] | None = None
    if isinstance(messages, list):
        for row in cast(list[object], messages):
            if not isinstance(row, dict):
                continue
            message = cast(dict[str, object], row)
            if message.get("id") != message_id:
                continue
            media_obj = message.get("media")
            if not isinstance(media_obj, dict):
                break
            media = cast(dict[str, object], media_obj)
            if media.get("_") != "messageMediaPoll":
                break
            poll = media.get("poll")
            if isinstance(poll, dict):
                values = cast(dict[str, object], poll).get("answers")
                if isinstance(values, list):
                    answers = cast(list[object], values)
            break
    if answers is None:
        raise ValueError("the specified message does not contain a poll")
    resolved: list[bytes] = []
    for option in choices:
        if isinstance(option, bytes):
            resolved.append(option)
            continue
        if option >= len(answers):
            raise ValueError(f"poll option index {option} is out of range for {len(answers)} answers")
        answer = answers[option]
        option_id = cast(dict[str, object], answer).get("option") if isinstance(answer, dict) else None
        if not isinstance(option_id, bytes):
            raise ValueError(f"poll answer at index {option} has no byte option ID")
        resolved.append(option_id)
    return await self.mt_req("messages.sendVote", peer=peer, msg_id=message_id, options=resolved)
