# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

from math import isfinite
from typing import Any, cast

from goygram.types.obj import Obj


def event_get(e: Obj, *keys: str) -> Any:
    if not keys:
        return None
    value: Any = e
    for key in keys:
        t = cast(type[object], type(value))
        if t is dict:
            value = value.get(key)
        else:
            g = getattr(t, "get", None)
            if g is not None:
                value = g(value, key)
            else:
                value = getattr(value, key, None)
        if value is None:
            return None
    return value


def event_chat_type(e: Obj) -> str | None:
    chat: dict[str, Any] | None = event_get(e, "chat")
    if isinstance(chat, dict) and chat.get("type"):
        return str(chat["type"])
    raw: dict[str, Any] | None = getattr(e, "raw", None)
    if isinstance(raw, dict):
        for src in (
            raw,
            raw.get("message") or {},
            raw.get("edited_message") or {},
            raw.get("callback_query", {}).get("message") or {},
        ):
            c: dict[str, str] | None = cast(dict[str, Any], src).get("chat") if isinstance(src, dict) else None
            if isinstance(c, dict) and c.get("type"):
                return c["type"]
    cid = getattr(e, "chat_id", None)
    if cid is not None:
        try:
            n = int(cid)
        except (TypeError, ValueError, OverflowError):
            return None
        if n > 0:
            return "private"
        if n > -1000000000000:
            return "group"
        return "channel"
    return None


def media_kind(e: Obj) -> str | None:
    for k in (
        "photo",
        "video",
        "audio",
        "document",
        "sticker",
        "animation",
        "voice",
        "video_note",
        "location",
        "contact",
        "venue",
        "dice",
        "game",
        "invoice",
        "story",
        "giveaway",
        "poll",
    ):
        if event_get(e, k):
            return k
    return None


def event_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def event_media_duration(e: Obj) -> float:
    for k in ("video", "audio", "animation", "voice", "video_note"):
        obj: dict[str, Any] | list[dict[str, Any] | None] | None = event_get(e, k)
        if isinstance(obj, dict):
            try:
                duration = float(obj.get("duration", 0))
                return duration if isfinite(duration) else 0
            except (TypeError, ValueError, OverflowError):
                return 0
    return 0


def media_bytes(e: Obj) -> int:
    for k in (
        "photo",
        "video",
        "audio",
        "document",
        "animation",
        "voice",
        "video_note",
        "sticker",
    ):
        obj: dict[str, Any] | list[dict[str, Any] | None] | None = event_get(e, k)
        sz = 0
        if isinstance(obj, dict):
            sz = event_int(obj.get("file_size")) or 0
        elif isinstance(obj, list):
            sz = max(
                ((event_int(x.get("file_size")) or 0) for x in obj if isinstance(x, dict)),
                default=0,
            )
        if sz > 0:
            return sz
    return 0


def event_media_mime(e: Obj) -> str:
    for k in (
        "document",
        "video",
        "audio",
        "animation",
        "voice",
        "video_note",
        "sticker",
    ):
        obj: dict[str, Any] | list[dict[str, Any] | None] | None = event_get(e, k)
        if isinstance(obj, dict):
            return str(obj.get("mime_type", ""))
    return ""


def event_has_entity(e: Obj, etype: str) -> bool:
    for src in ("entities", "caption_entities"):
        lst: list[dict[str, Any] | None] | None = event_get(e, src)
        if isinstance(lst, list):
            for ent in lst:
                if isinstance(ent, dict):
                    if ent.get("type", "").lower() == etype.lower():
                        return True
                    ctor = str(ent.get("_", ""))
                    if f"messageentity{etype}" in ctor.lower():
                        return True
    return False


def same_event_int(a: Any, b: Any) -> bool:
    try:
        return int(a) == int(b)
    except (TypeError, ValueError, OverflowError):
        return False
