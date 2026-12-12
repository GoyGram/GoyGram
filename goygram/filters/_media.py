# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import re as _re
from typing import Any, cast

from goygram.types.obj import Obj

from ._core import Filter
from ._event import (
    event_get,
    event_int,
    event_media_duration,
    event_media_mime,
    media_bytes,
    media_kind,
)

photo = Filter(lambda e: media_kind(e) == "photo", name="photo")


video = Filter(lambda e: media_kind(e) == "video", name="video")


audio = Filter(lambda e: media_kind(e) == "audio", name="audio")


document = Filter(lambda e: media_kind(e) == "document", name="document")


sticker = Filter(lambda e: media_kind(e) == "sticker", name="sticker")


animation = Filter(lambda e: media_kind(e) == "animation", name="animation")


voice = Filter(lambda e: media_kind(e) == "voice", name="voice")


video_note = Filter(lambda e: media_kind(e) == "video_note", name="video_note")


location = Filter(lambda e: media_kind(e) == "location", name="location")


contact = Filter(lambda e: media_kind(e) == "contact", name="contact")


venue = Filter(lambda e: media_kind(e) == "venue", name="venue")


dice = Filter(lambda e: media_kind(e) == "dice", name="dice")


game = Filter(lambda e: media_kind(e) == "game", name="game")


invoice = Filter(lambda e: media_kind(e) == "invoice", name="invoice")


story = Filter(lambda e: media_kind(e) == "story", name="story")


giveaway = Filter(lambda e: media_kind(e) == "giveaway", name="giveaway")


media = Filter(lambda e: media_kind(e) is not None, name="media")


media_group = Filter(lambda e: bool(event_get(e, "media_group_id")), name="media_group")


class media_size(Filter):
    def __init__(self, min_bytes: int | None = None, max_bytes: int | None = None):
        self._mn = min_bytes
        self._mx = max_bytes
        super().__init__(fn=self._matches_event, name=f"media_size({min_bytes},{max_bytes})")

    def _matches_event(self, e: Obj) -> bool:
        sz = media_bytes(e)
        if sz <= 0:
            return False
        if self._mn is not None and sz < self._mn:
            return False
        if self._mx is not None and sz > self._mx:
            return False
        return True


class media_duration(Filter):
    def __init__(self, min_secs: float | None = None, max_secs: float | None = None):
        self._mn = min_secs
        self._mx = max_secs
        super().__init__(fn=self._matches_event, name=f"media_duration({min_secs},{max_secs})")

    def _matches_event(self, e: Obj) -> bool:
        dur = event_media_duration(e)
        if dur <= 0:
            return False
        if self._mn is not None and dur < self._mn:
            return False
        if self._mx is not None and dur > self._mx:
            return False
        return True


class media_mime(Filter):
    def __init__(self, mime_prefix: str):
        self._mp = mime_prefix.lower()
        super().__init__(fn=self._matches_event, name=f"media_mime({mime_prefix})")

    def _matches_event(self, e: Obj) -> bool:
        return event_media_mime(e).lower().startswith(self._mp)


class media_width(Filter):
    def __init__(self, min_w: int | None = None, max_w: int | None = None):
        self._mn = min_w
        self._mx = max_w
        super().__init__(fn=self._matches_event, name=f"media_width({min_w},{max_w})")

    def _matches_event(self, e: Obj) -> bool:
        for k in ("photo", "video", "animation", "sticker", "video_note"):
            obj: dict[str, Any] | list[dict[str, Any] | None] | None = event_get(e, k)
            w = 0
            if isinstance(obj, dict):
                w = event_int(obj.get("width")) or 0
            elif isinstance(obj, list):
                w = max(
                    ((event_int(x.get("width")) or 0) for x in obj if isinstance(x, dict)),
                    default=0,
                )
            if w > 0:
                if self._mn is not None and w < self._mn:
                    return False
                if self._mx is not None and w > self._mx:
                    return False
                return True
        return False


class media_height(Filter):
    def __init__(self, min_h: int | None = None, max_h: int | None = None):
        self._mn = min_h
        self._mx = max_h
        super().__init__(fn=self._matches_event, name=f"media_height({min_h},{max_h})")

    def _matches_event(self, e: Obj) -> bool:
        for k in ("photo", "video", "animation", "sticker", "video_note"):
            obj: dict[str, Any] | list[dict[str, Any] | None] | None = event_get(e, k)
            h = 0
            if isinstance(obj, dict):
                h = event_int(obj.get("height")) or 0
            elif isinstance(obj, list):
                h = max(
                    ((event_int(x.get("height")) or 0) for x in obj if isinstance(x, dict)),
                    default=0,
                )
            if h > 0:
                if self._mn is not None and h < self._mn:
                    return False
                if self._mx is not None and h > self._mx:
                    return False
                return True
        return False


class file_name(Filter):
    def __init__(self, pattern: str, flags: int = 0):
        self._rx = _re.compile(pattern, flags)
        super().__init__(fn=self._matches_event, name=f"file_name({pattern!r})")

    def _matches_event(self, e: Obj) -> bool:
        for k in (
            "document",
            "audio",
            "video",
            "animation",
            "voice",
            "video_note",
            "sticker",
        ):
            obj: dict[str, Any] | list[dict[str, Any] | None] | None = event_get(e, k)
            if isinstance(obj, dict):
                fn = obj.get("file_name", "")
                if fn and self._rx.search(fn):
                    return True
        return False


class specific_media_group(Filter):
    def __init__(self, mgid: str | int):
        self._mg = str(mgid)
        super().__init__(fn=self._matches_event, name=f"specific_media_group({mgid})")

    def _matches_event(self, e: Obj) -> bool:
        mg = event_get(e, "media_group_id")
        return str(mg) == self._mg if mg is not None else False


class album_len(Filter):
    def __init__(self, min_n: int | None = None, max_n: int | None = None):
        self._mn = min_n
        self._mx = max_n
        super().__init__(fn=self._matches_event, name=f"album_len({min_n},{max_n})")

    def _matches_event(self, e: Obj) -> bool:
        arr: list[object] | dict[str, object] = event_get(e, "photo") or event_get(e, "media") or []
        if not isinstance(arr, list):
            return False
        n = len(arr)
        if self._mn is not None and n < self._mn:
            return False
        if self._mx is not None and n > self._mx:
            return False
        return True


class caption_regex(Filter):
    def __init__(self, pattern: str, flags: int = 0):
        self._rx = _re.compile(pattern, flags)
        super().__init__(fn=self._matches_event, name=f"caption_regex({pattern!r})")

    def _matches_event(self, e: Obj) -> bool:
        cap = event_get(e, "caption") or ""
        m = self._rx.search(str(cap))
        if m:
            try:
                object.__setattr__(e, "match", m)
            except (AttributeError, TypeError):
                pass
            return True
        return False


class caption_contains(Filter):
    def __init__(self, substring: str, ignore_case: bool = True):
        self._s = substring.lower() if ignore_case else substring
        self._ic = ignore_case
        super().__init__(fn=self._matches_event, name=f"caption_contains({substring!r})")

    def _matches_event(self, e: Obj) -> bool:
        cap = str(event_get(e, "caption") or "")
        return self._s in (cap.lower() if self._ic else cap)


class caption_len(Filter):
    def __init__(self, min_len: int | None = None, max_len: int | None = None):
        self._mn = min_len
        self._mx = max_len
        super().__init__(fn=self._matches_event, name=f"caption_len({min_len},{max_len})")

    def _matches_event(self, e: Obj) -> bool:
        n = len(str(event_get(e, "caption") or ""))
        if self._mn is not None and n < self._mn:
            return False
        if self._mx is not None and n > self._mx:
            return False
        return True


class has_photo(Filter):
    def __init__(self):
        super().__init__(fn=lambda e: media_kind(e) == "photo", name="has_photo")


class has_video(Filter):
    def __init__(self):
        super().__init__(fn=lambda e: media_kind(e) == "video", name="has_video")


class has_audio(Filter):
    def __init__(self):
        super().__init__(fn=lambda e: media_kind(e) == "audio", name="has_audio")


class has_voice(Filter):
    def __init__(self):
        super().__init__(fn=lambda e: media_kind(e) == "voice", name="has_voice")


class has_document(Filter):
    def __init__(self):
        super().__init__(fn=lambda e: media_kind(e) == "document", name="has_document")


class has_sticker(Filter):
    def __init__(self):
        super().__init__(fn=lambda e: media_kind(e) == "sticker", name="has_sticker")


class has_animation(Filter):
    def __init__(self):
        super().__init__(fn=lambda e: media_kind(e) == "animation", name="has_animation")


class has_video_note(Filter):
    def __init__(self):
        super().__init__(fn=lambda e: media_kind(e) == "video_note", name="has_video_note")


class has_contact(Filter):
    def __init__(self):
        super().__init__(fn=lambda e: media_kind(e) == "contact", name="has_contact")


class has_location(Filter):
    def __init__(self):
        super().__init__(fn=lambda e: media_kind(e) == "location", name="has_location")


class has_poll(Filter):
    def __init__(self):
        super().__init__(fn=lambda e: media_kind(e) == "poll", name="has_poll")


class has_dice(Filter):
    def __init__(self):
        super().__init__(fn=lambda e: media_kind(e) == "dice", name="has_dice")


class caption(Filter):
    def __init__(self, contains: str | None = None):
        if contains is not None:
            super().__init__(
                fn=lambda e: contains in (getattr(e, "caption", "") or ""),
                name=f"caption({contains})",
            )
        else:
            super().__init__(fn=lambda e: bool(getattr(e, "caption", "") or ""), name="caption")


class has_caption_entities(Filter):
    def __init__(self, etype: str | None = None):
        if etype is not None:
            super().__init__(
                fn=lambda e: any(
                    isinstance(x, dict) and x.get("type") == etype
                    for x in (
                        cast(
                            "list[dict[str, object] | None]",
                            e.get("caption_entities") or [],
                        )
                    )
                ),
                name=f"has_caption_entities({etype})",
            )
        else:
            super().__init__(
                fn=lambda e: bool(e.get("caption_entities")),
                name="has_caption_entities",
            )


class mime_is(Filter):
    def __init__(self, *mimes: str):
        ms = set(mimes)
        super().__init__(fn=lambda e: (event_media_mime(e) or "") in ms, name=f"mime_is({mimes})")


class mime_prefix(Filter):
    def __init__(self, prefix: str):
        super().__init__(
            fn=lambda e: (event_media_mime(e) or "").startswith(prefix),
            name=f"mime_prefix({prefix})",
        )


class file_ext(Filter):
    def __init__(self, *exts: str):
        es = {e.lower() if e.startswith(".") else "." + e.lower() for e in exts}

        def chk(e: Obj) -> bool:
            raw: dict[str, Any] | None = getattr(e, "raw", {})
            if not isinstance(raw, dict):
                return False
            for key in ("document", "video", "audio", "animation"):
                v: dict[str, str] | None = e.get(key)
                if isinstance(v, dict) and v.get("file_name"):
                    name = str(v["file_name"])
                    dot = name.rfind(".")
                    if dot > 0 and name[dot:].lower() in es:
                        return True
            return False

        super().__init__(fn=chk, name=f"file_ext({exts})")
