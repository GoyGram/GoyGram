# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import json as _json
from math import isfinite
import re as _re
import time as _time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from importlib import import_module
from operator import eq, ge, le
from collections.abc import Awaitable, Callable, Hashable, Iterable
from typing import Any, Literal, Protocol, cast

from goygram.core.fsm import FSMEngine
from goygram.types.obj import Obj
from goygram.utils import parse_decimal_int, utf16_slice


class _LanguageProbability(Protocol):
    lang: str
    prob: float


@dataclass
class Filter:
    fn: Callable[[Obj], bool]
    name: str | None = None
    _left: Filter | None = field(default=None, repr=False)
    _right: Filter | None = field(default=None, repr=False)
    _op: str | None = field(default=None, repr=False)
    _async_fn: Callable[[Obj], Awaitable[bool]] | None = field(default=None, repr=False, kw_only=True)

    @property
    def requires_async(self) -> bool:
        return self._async_fn is not None

    async def matches(self, event: Obj) -> bool:
        fn = self._async_fn
        return await fn(event) if fn is not None else self(event)

    def __call__(self, event: Obj) -> bool:
        return bool(self.fn(event))

    def __and__(self, other: FilterLike) -> Filter:
        other = _as_filter(other)
        f = Filter(lambda e: self(e) and other(e), name="and")
        f._left = self
        f._right = other
        f._op = "&"

        async def check(e: Obj) -> bool:
            return await self.matches(e) and await other.matches(e)

        f._async_fn = _async_if(check, self, other)
        return f

    def __or__(self, other: FilterLike) -> Filter:
        other = _as_filter(other)
        f = Filter(lambda e: self(e) or other(e), name="or")
        f._left = self
        f._right = other
        f._op = "|"

        async def check(e: Obj) -> bool:
            return await self.matches(e) or await other.matches(e)

        f._async_fn = _async_if(check, self, other)
        return f

    def __invert__(self) -> Filter:
        f = Filter(lambda e: not self(e), name=f"not({self.name or '?'})")
        f._left = self
        f._op = "~"

        async def check(e: Obj) -> bool:
            return not await self.matches(e)

        f._async_fn = _async_if(check, self)
        return f

    def __xor__(self, other: FilterLike) -> Filter:
        other = _as_filter(other)
        f = Filter(lambda e: self(e) ^ other(e), name="xor")
        f._left = self
        f._right = other
        f._op = "^"

        async def check(e: Obj) -> bool:
            return await self.matches(e) ^ await other.matches(e)

        f._async_fn = _async_if(check, self, other)
        return f

    def __sub__(self, other: FilterLike) -> Filter:
        return self & ~_as_filter(other)

    def __repr__(self) -> str:
        if self.name:
            return f"Filter({self.name})"
        return "Filter(<lambda>)"

    def explain(self, event: Obj) -> str:
        lines: list[str] = []
        ok = self._explain(event, lines, 0)
        lines.append(f"RESULT: {'✓' if ok else '✗'}")
        return "\n".join(lines)

    def _explain(self, event: Obj, lines: list[str], depth: int) -> bool:
        prefix = "  " * depth
        if self._op == "&":
            la = self._left._explain(event, lines, depth) if self._left else False
            lines.append(f"{prefix}{la} & ...")
            rb = self._right._explain(event, lines, depth) if self._right else False
            ok = la and rb
            lines.append(f"{prefix}= {'✓' if ok else '✗'}")
            return ok
        if self._op == "|":
            la = self._left._explain(event, lines, depth) if self._left else False
            lines.append(f"{prefix}{la} | ...")
            rb = self._right._explain(event, lines, depth) if self._right else False
            ok = la or rb
            lines.append(f"{prefix}= {'✓' if ok else '✗'}")
            return ok
        if self._op == "~":
            la = self._left._explain(event, lines, depth) if self._left else False
            ok = not la
            lines.append(f"{prefix}~{la} = {'✓' if ok else '✗'}")
            return ok
        if self._op == "^":
            la = self._left._explain(event, lines, depth) if self._left else False
            lines.append(f"{prefix}{la} ^ ...")
            rb = self._right._explain(event, lines, depth) if self._right else False
            ok = la ^ rb
            lines.append(f"{prefix}= {'✓' if ok else '✗'}")
            return ok
        ok = self(event)
        name = self.name or "custom"
        lines.append(f"{prefix}{name}: {'✓' if ok else '✗'}")
        return ok

    def tree(self, depth: int = 0) -> str:
        prefix = "  " * depth
        if self._op == "&":
            out = f"{prefix}And\n"
            if self._left:
                out += self._left.tree(depth + 1)
            if self._right:
                out += self._right.tree(depth + 1)
            return out
        if self._op == "|":
            out = f"{prefix}Or\n"
            if self._left:
                out += self._left.tree(depth + 1)
            if self._right:
                out += self._right.tree(depth + 1)
            return out
        if self._op == "~":
            out = f"{prefix}Not\n"
            if self._left:
                out += self._left.tree(depth + 1)
            return out
        if self._op == "^":
            out = f"{prefix}Xor\n"
            if self._left:
                out += self._left.tree(depth + 1)
            if self._right:
                out += self._right.tree(depth + 1)
            return out
        return f"{prefix}{self.name or 'custom'}\n"


type FilterLike = Filter | Callable[[Obj], bool]


def _as_filter(value: FilterLike) -> Filter:
    return value if isinstance(value, Filter) else Filter(value)


def _async_if(
    fn: Callable[[Obj], Awaitable[bool]], *parts: Filter
) -> Callable[[Obj], Awaitable[bool]] | None:
    return fn if any(part.requires_async for part in parts) else None


def _rget(e: Obj, *keys: str) -> Any:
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


def _ct(e: Obj) -> str | None:
    chat = _rget(e, "chat")
    if isinstance(chat, dict) and cast(dict[str, Any], chat).get("type"):
        return str(cast(dict[str, Any], chat)["type"])
    raw: dict[str, Any] | None = getattr(e, "raw", None)
    if isinstance(raw, dict):
        for src in (raw, raw.get("message") or {}, raw.get("edited_message") or {}, raw.get("callback_query", {}).get("message") or {}):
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
    for k in ("photo", "video", "audio", "document", "sticker", "animation",
              "voice", "video_note", "location", "contact", "venue", "dice",
              "game", "invoice", "story", "giveaway", "poll"):
        if _rget(e, k):
            return k
    return None


def _event_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _mdur(e: Obj) -> float:
    for k in ("video", "audio", "animation", "voice", "video_note"):
        obj: dict[str, Any] | list[dict[str, Any] | None] | None = _rget(e, k)
        if isinstance(obj, dict):
            try:
                duration = float(obj.get("duration", 0))
                return duration if isfinite(duration) else 0
            except (TypeError, ValueError, OverflowError):
                return 0
    return 0


def media_bytes(e: Obj) -> int:
    for k in ("photo", "video", "audio", "document", "animation", "voice", "video_note", "sticker"):
        obj: dict[str, Any] | list[dict[str, Any] | None] | None = _rget(e, k)
        sz = 0
        if isinstance(obj, dict):
            sz = _event_int(obj.get("file_size")) or 0
        elif isinstance(obj, list):
            sz = max(((_event_int(x.get("file_size")) or 0) for x in obj if isinstance(x, dict)), default=0)
        if sz > 0:
            return sz
    return 0


def _mime(e: Obj) -> str:
    for k in ("document", "video", "audio", "animation", "voice", "video_note", "sticker"):
        obj: dict[str, Any] | list[dict[str, Any] | None] | None = _rget(e, k)
        if isinstance(obj, dict):
            return str(obj.get("mime_type", ""))
    return ""


def _has_entity(e: Obj, etype: str) -> bool:
    for src in ("entities", "caption_entities"):
        lst: list[dict[str, Any] | None] | None = _rget(e, src)
        if isinstance(lst, list):
            for ent in lst:
                if isinstance(ent, dict):
                    if ent.get("type", "").lower() == etype.lower():
                        return True
                    ctor = str(ent.get("_", ""))
                    if f"messageentity{etype}" in ctor.lower():
                        return True
    return False


def _same_int(a: Any, b: Any) -> bool:
    try:
        return int(a) == int(b)
    except (TypeError, ValueError, OverflowError):
        return False


text = Filter(lambda e: bool(getattr(e, "text", None)), name="text")


class command(Filter):
    def __init__(self, *cmds: str, prefixes: tuple[str, ...] = ("/", "!"), ignore_case: bool = True, sep: str = " "):
        self._cmds = {c.lower() if ignore_case else c for c in cmds}
        self._pfx = prefixes
        self._ic = ignore_case
        self._sep = sep
        super().__init__(fn=self._chk, name=f"command({','.join(cmds)})")

    def _chk(self, e: Obj) -> bool:
        txt = (getattr(e, "text", "") or "").strip()
        if not txt:
            return False
        body = txt
        matched_pfx = ""
        for p in sorted(self._pfx, key=lambda x: -len(x)):
            if body.startswith(p):
                matched_pfx = p
                body = body[len(p):]
                break
        if not matched_pfx and not any(txt.startswith(p) for p in self._pfx):
            return False
        parts = body.split(self._sep, 1) if self._sep else [body]
        head = parts[0]
        base = head.split("@", 1)[0]
        if self._ic:
            base = base.lower()
        if base not in self._cmds:
            return False
        raw: dict[str, Any] | None = getattr(e, "raw", None)
        if isinstance(raw, dict):
            raw["cmd"] = base
            raw["args"] = parts[1].strip() if len(parts) > 1 else ""
        return True


class regex(Filter):
    def __init__(self, pattern: str, flags: int = 0):
        self._rx = _re.compile(pattern, flags)
        super().__init__(fn=self._chk, name=f"regex({pattern!r})")

    def _chk(self, e: Obj) -> bool:
        txt = getattr(e, "text", None) or ""
        m = self._rx.search(txt)
        if m:
            try:
                object.__setattr__(e, "match", m)
            except (AttributeError, TypeError):
                pass
            return True
        return False


class fullmatch(Filter):
    def __init__(self, pattern: str, flags: int = 0):
        self._rx = _re.compile(pattern, flags)
        super().__init__(fn=self._chk, name=f"fullmatch({pattern!r})")

    def _chk(self, e: Obj) -> bool:
        txt = getattr(e, "text", None) or ""
        m = self._rx.fullmatch(txt)
        if m:
            try:
                object.__setattr__(e, "match", m)
            except (AttributeError, TypeError):
                pass
            return True
        return False


class findall(Filter):
    def __init__(self, pattern: str, flags: int = 0):
        self._rx = _re.compile(pattern, flags)
        super().__init__(fn=self._chk, name=f"findall({pattern!r})")

    def _chk(self, e: Obj) -> bool:
        txt = getattr(e, "text", None) or ""
        res = self._rx.findall(txt)
        if res:
            try:
                object.__setattr__(e, "finds", res)
            except (AttributeError, TypeError):
                pass
            return True
        return False


class finditer(Filter):
    def __init__(self, pattern: str, flags: int = 0):
        self._rx = _re.compile(pattern, flags)
        super().__init__(fn=self._chk, name=f"finditer({pattern!r})")

    def _chk(self, e: Obj) -> bool:
        txt = getattr(e, "text", None) or ""
        it = self._rx.finditer(txt)
        try:
            first = next(it)
        except StopIteration:
            return False
        try:
            object.__setattr__(e, "finds", [first] + list(it))
        except (AttributeError, TypeError):
            pass
        return True


class split(Filter):
    def __init__(self, pattern: str, maxsplit: int = 0, flags: int = 0):
        self._rx = _re.compile(pattern, flags)
        self._ms = maxsplit
        super().__init__(fn=self._chk, name=f"split({pattern!r})")

    def _chk(self, e: Obj) -> bool:
        txt = getattr(e, "text", None) or ""
        parts = self._rx.split(txt, maxsplit=self._ms)
        try:
            object.__setattr__(e, "parts", parts)
        except (AttributeError, TypeError):
            pass
        return True


class contains(Filter):
    def __init__(self, substring: str, ignore_case: bool = True):
        self._s = substring.lower() if ignore_case else substring
        self._ic = ignore_case
        super().__init__(fn=self._chk, name=f"contains({substring!r})")

    def _chk(self, e: Obj) -> bool:
        txt = getattr(e, "text", None) or ""
        return self._s in (txt.lower() if self._ic else txt)


class contains_any(Filter):
    def __init__(self, *substrings: str, ignore_case: bool = True):
        self._ss = tuple(s.lower() if ignore_case else s for s in substrings)
        self._ic = ignore_case
        super().__init__(fn=self._chk, name=f"contains_any({substrings})")

    def _chk(self, e: Obj) -> bool:
        txt = getattr(e, "text", None) or ""
        t = txt.lower() if self._ic else txt
        return any(s in t for s in self._ss)


class contains_all(Filter):
    def __init__(self, *substrings: str, ignore_case: bool = True):
        self._ss = tuple(s.lower() if ignore_case else s for s in substrings)
        self._ic = ignore_case
        super().__init__(fn=self._chk, name=f"contains_all({substrings})")

    def _chk(self, e: Obj) -> bool:
        txt = getattr(e, "text", None) or ""
        t = txt.lower() if self._ic else txt
        return all(s in t for s in self._ss)


class startswith(Filter):
    def __init__(self, prefix: str, ignore_case: bool = False):
        self._p = prefix.lower() if ignore_case else prefix
        self._ic = ignore_case
        super().__init__(fn=self._chk, name=f"startswith({prefix!r})")

    def _chk(self, e: Obj) -> bool:
        txt = getattr(e, "text", None) or ""
        return (txt.lower() if self._ic else txt).startswith(self._p)


class endswith(Filter):
    def __init__(self, suffix: str, ignore_case: bool = False):
        self._s = suffix.lower() if ignore_case else suffix
        self._ic = ignore_case
        super().__init__(fn=self._chk, name=f"endswith({suffix!r})")

    def _chk(self, e: Obj) -> bool:
        txt = getattr(e, "text", None) or ""
        return (txt.lower() if self._ic else txt).endswith(self._s)


class text_len(Filter):
    def __init__(self, min_len: int | None = None, max_len: int | None = None):
        self._mn = min_len
        self._mx = max_len
        super().__init__(fn=self._chk, name=f"text_len({min_len},{max_len})")

    def _chk(self, e: Obj) -> bool:
        n = len(getattr(e, "text", None) or "")
        if self._mn is not None and n < self._mn:
            return False
        if self._mx is not None and n > self._mx:
            return False
        return True


class word_count(Filter):
    def __init__(self, min_w: int | None = None, max_w: int | None = None):
        self._mn = min_w
        self._mx = max_w
        super().__init__(fn=self._chk, name=f"word_count({min_w},{max_w})")

    def _chk(self, e: Obj) -> bool:
        n = len((getattr(e, "text", None) or "").split())
        if self._mn is not None and n < self._mn:
            return False
        if self._mx is not None and n > self._mx:
            return False
        return True


class line_count(Filter):
    def __init__(self, min_l: int | None = None, max_l: int | None = None):
        self._mn = min_l
        self._mx = max_l
        super().__init__(fn=self._chk, name=f"line_count({min_l},{max_l})")

    def _chk(self, e: Obj) -> bool:
        n = (getattr(e, "text", None) or "").count("\n") + 1
        if self._mn is not None and n < self._mn:
            return False
        if self._mx is not None and n > self._mx:
            return False
        return True


numeric = Filter(lambda e: (getattr(e, "text", None) or "").strip().lstrip("-").replace(".", "", 1).isdigit(), name="numeric")
def _json_text(e: Obj) -> bool:
    try:
        _json.loads(e.text)
        return True
    except (TypeError, ValueError, OverflowError):
        return False


json_text = Filter(_json_text, name="json_text")


class is_language(Filter):
    def __init__(self, lang: str, min_confidence: float = 0.7):
        self._lang = lang.lower()
        self._conf = min_confidence
        super().__init__(fn=self._chk, name=f"is_language({lang})")

    def _chk(self, e: Obj) -> bool:
        txt = getattr(e, "text", None) or ""
        if len(txt) < 4:
            return False
        try:
            detect_langs = cast(Callable[[str], list[_LanguageProbability]], getattr(import_module("langdetect"), "detect_langs"))
            for r in detect_langs(txt):
                if r.lang == self._lang and r.prob >= self._conf:
                    return True
        except Exception:
            pass
        return False



class has_entity(Filter):
    def __init__(self, entity_type: str):
        self._et = entity_type
        super().__init__(fn=lambda e: _has_entity(e, entity_type), name=f"has_entity({entity_type})")


has_url = Filter(lambda e: _has_entity(e, "url"), name="has_url")
has_mention = Filter(lambda e: _has_entity(e, "mention"), name="has_mention")
has_hashtag = Filter(lambda e: _has_entity(e, "hashtag"), name="has_hashtag")
has_cashtag = Filter(lambda e: _has_entity(e, "cashtag"), name="has_cashtag")
has_email = Filter(lambda e: _has_entity(e, "email"), name="has_email")
has_phone = Filter(lambda e: _has_entity(e, "phone"), name="has_phone")
has_bold = Filter(lambda e: _has_entity(e, "bold"), name="has_bold")
has_italic = Filter(lambda e: _has_entity(e, "italic"), name="has_italic")
has_code = Filter(lambda e: _has_entity(e, "code"), name="has_code")
has_pre = Filter(lambda e: _has_entity(e, "pre"), name="has_pre")
has_spoiler = Filter(lambda e: _has_entity(e, "spoiler"), name="has_spoiler")
has_custom_emoji = Filter(lambda e: _has_entity(e, "custom_emoji"), name="has_custom_emoji")
has_blockquote = Filter(lambda e: _has_entity(e, "blockquote"), name="has_blockquote")
has_underline = Filter(lambda e: _has_entity(e, "underline"), name="has_underline")
has_strikethrough = Filter(lambda e: _has_entity(e, "strikethrough"), name="has_strikethrough")
has_text_link = Filter(lambda e: _has_entity(e, "text_link"), name="has_text_link")
has_text_mention = Filter(lambda e: _has_entity(e, "text_mention"), name="has_text_mention")
has_bank_card = Filter(lambda e: _has_entity(e, "bank_card"), name="has_bank_card")


class _mentioned(Filter):
    def __init__(self, user_id: int | None = None):
        self._uid = user_id
        super().__init__(fn=self._chk, name=f"mentioned({user_id})" if user_id else "mentioned")

    def _chk(self, e: Obj) -> bool:
        raw: dict[str, Any] | None = getattr(e, "raw", None)
        if not isinstance(raw, dict):
            return False
        for src in ("entities", "caption_entities"):
            lst: list[dict[str, Any] | None] | None = e.get(src)
            if isinstance(lst, list):
                for ent in lst:
                    if not isinstance(ent, dict):
                        continue
                    if ent.get("type") == "text_mention" or "textMention" in str(ent.get("_", "")):
                        if self._uid is None:
                            return True
                        user: object = ent.get("user")
                        uid = ent.get("user_id") or (cast(dict[str, Any], user).get("id") if isinstance(user, dict) else None)
                        if _same_int(uid, self._uid):
                            return True
                    if ent.get("type") == "mention" or "Mention" in str(ent.get("_", "")):
                        if self._uid is None:
                            txt = getattr(e, "text", "") or ""
                            try:
                                offset = int(ent.get("offset", 0))
                                length = int(ent.get("length", 0))
                                mention = utf16_slice(txt, offset, length)
                                if mention.startswith("@"):
                                    return True
                            except Exception:
                                pass
        return False


mentioned = _mentioned()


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
media_group = Filter(lambda e: bool(_rget(e, "media_group_id")), name="media_group")


class media_size(Filter):
    def __init__(self, min_bytes: int | None = None, max_bytes: int | None = None):
        self._mn = min_bytes
        self._mx = max_bytes
        super().__init__(fn=self._chk, name=f"media_size({min_bytes},{max_bytes})")

    def _chk(self, e: Obj) -> bool:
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
        super().__init__(fn=self._chk, name=f"media_duration({min_secs},{max_secs})")

    def _chk(self, e: Obj) -> bool:
        dur = _mdur(e)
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
        super().__init__(fn=self._chk, name=f"media_mime({mime_prefix})")

    def _chk(self, e: Obj) -> bool:
        return _mime(e).lower().startswith(self._mp)


class media_width(Filter):
    def __init__(self, min_w: int | None = None, max_w: int | None = None):
        self._mn = min_w
        self._mx = max_w
        super().__init__(fn=self._chk, name=f"media_width({min_w},{max_w})")

    def _chk(self, e: Obj) -> bool:
        for k in ("photo", "video", "animation", "sticker", "video_note"):
            obj: dict[str, Any] | list[dict[str, Any] | None] | None = _rget(e, k)
            w = 0
            if isinstance(obj, dict):
                w = _event_int(obj.get("width")) or 0
            elif isinstance(obj, list):
                w = max(((_event_int(x.get("width")) or 0) for x in obj if isinstance(x, dict)), default=0)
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
        super().__init__(fn=self._chk, name=f"media_height({min_h},{max_h})")

    def _chk(self, e: Obj) -> bool:
        for k in ("photo", "video", "animation", "sticker", "video_note"):
            obj: dict[str, Any] | list[dict[str, Any] | None] | None = _rget(e, k)
            h = 0
            if isinstance(obj, dict):
                h = _event_int(obj.get("height")) or 0
            elif isinstance(obj, list):
                h = max(((_event_int(x.get("height")) or 0) for x in obj if isinstance(x, dict)), default=0)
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
        super().__init__(fn=self._chk, name=f"file_name({pattern!r})")

    def _chk(self, e: Obj) -> bool:
        for k in ("document", "audio", "video", "animation", "voice", "video_note", "sticker"):
            obj: dict[str, Any] | list[dict[str, Any] | None] | None = _rget(e, k)
            if isinstance(obj, dict):
                fn = obj.get("file_name", "")
                if fn and self._rx.search(fn):
                    return True
        return False


class specific_media_group(Filter):
    def __init__(self, mgid: str | int):
        self._mg = str(mgid)
        super().__init__(fn=self._chk, name=f"specific_media_group({mgid})")

    def _chk(self, e: Obj) -> bool:
        mg = _rget(e, "media_group_id")
        return str(mg) == self._mg if mg is not None else False


class album_len(Filter):
    def __init__(self, min_n: int | None = None, max_n: int | None = None):
        self._mn = min_n
        self._mx = max_n
        super().__init__(fn=self._chk, name=f"album_len({min_n},{max_n})")

    def _chk(self, e: Obj) -> bool:
        arr: list[object] | dict[str, object] = _rget(e, "photo") or _rget(e, "media") or []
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
        super().__init__(fn=self._chk, name=f"caption_regex({pattern!r})")

    def _chk(self, e: Obj) -> bool:
        cap = _rget(e, "caption") or ""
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
        super().__init__(fn=self._chk, name=f"caption_contains({substring!r})")

    def _chk(self, e: Obj) -> bool:
        cap = str(_rget(e, "caption") or "")
        return self._s in (cap.lower() if self._ic else cap)


class caption_len(Filter):
    def __init__(self, min_len: int | None = None, max_len: int | None = None):
        self._mn = min_len
        self._mx = max_len
        super().__init__(fn=self._chk, name=f"caption_len({min_len},{max_len})")

    def _chk(self, e: Obj) -> bool:
        n = len(str(_rget(e, "caption") or ""))
        if self._mn is not None and n < self._mn:
            return False
        if self._mx is not None and n > self._mx:
            return False
        return True



private = Filter(lambda e: _ct(e) == "private", name="private")
group = Filter(lambda e: _ct(e) == "group", name="group")
supergroup = Filter(lambda e: _ct(e) == "supergroup", name="supergroup")
channel = Filter(lambda e: _ct(e) == "channel", name="channel")
forum = Filter(lambda e: bool(_rget(e, "is_forum") or _rget(e, "chat", "is_forum")), name="forum")


class chat_type(Filter):
    def __init__(self, ct: str):
        self._ct = ct
        super().__init__(fn=lambda e: _ct(e) == ct, name=f"chat_type({ct})")


class chat(Filter):
    def __init__(self, chat_id: int | str):
        self._cid = chat_id
        super().__init__(fn=self._chk, name=f"chat({chat_id})")

    def _chk(self, e: Obj) -> bool:
        cid = getattr(e, "chat_id", None)
        if cid is None:
            return False
        try:
            return int(cid) == int(self._cid)
        except (TypeError, ValueError, OverflowError):
            return str(cid) == str(self._cid)


class any_chat(Filter):
    def __init__(self, *chat_ids: int | str):
        self._ids = {str(c) for c in chat_ids}
        super().__init__(fn=self._chk, name=f"any_chat({chat_ids})")

    def _chk(self, e: Obj) -> bool:
        cid = getattr(e, "chat_id", None)
        return str(cid) in self._ids if cid is not None else False


class not_chat(Filter):
    def __init__(self, *chat_ids: int | str):
        self._ids = {str(c) for c in chat_ids}
        super().__init__(fn=self._chk, name=f"not_chat({chat_ids})")

    def _chk(self, e: Obj) -> bool:
        cid = getattr(e, "chat_id", None)
        return str(cid) not in self._ids if cid is not None else True


class topic(Filter):
    def __init__(self, topic_id: int):
        self._tid = topic_id
        super().__init__(fn=self._chk, name=f"topic({topic_id})")

    def _chk(self, e: Obj) -> bool:
        tid = _rget(e, "message_thread_id")
        if tid is None:
            return False
        try:
            return int(tid) == int(self._tid)
        except (TypeError, ValueError, OverflowError):
            return False



me = Filter(
    lambda e: bool(getattr(e, "is_me", False) or (getattr(e, "from_id", None) is not None and getattr(e, "from_id", None) == getattr(getattr(e, "app", None), "self_id", object()))),
    name="me"
)


class from_user(Filter):
    def __init__(self, user_id: int):
        self._uid = user_id
        super().__init__(fn=self._chk, name=f"from_user({user_id})")

    def _chk(self, e: Obj) -> bool:
        fid = getattr(e, "from_id", None)
        if fid is None:
            return False
        return _same_int(fid, self._uid)


class from_any(Filter):
    def __init__(self, *user_ids: int):
        self._ids = set(user_ids)
        super().__init__(fn=self._chk, name=f"from_any({user_ids})")

    def _chk(self, e: Obj) -> bool:
        fid = getattr(e, "from_id", None)
        if fid is None:
            return False
        try:
            return int(fid) in self._ids
        except (TypeError, ValueError, OverflowError):
            return False


class not_from(Filter):
    def __init__(self, *user_ids: int):
        self._ids = set(user_ids)
        super().__init__(fn=self._chk, name=f"not_from({user_ids})")

    def _chk(self, e: Obj) -> bool:
        fid = getattr(e, "from_id", None)
        if fid is None:
            return True
        try:
            return int(fid) not in self._ids
        except (TypeError, ValueError, OverflowError):
            return True


is_bot = Filter(lambda e: bool(_rget(e, "from", "is_bot")), name="is_bot")
is_premium = Filter(lambda e: bool(_rget(e, "from", "is_premium")), name="is_premium")
is_verified = Filter(lambda e: bool(_rget(e, "from", "is_verified")), name="is_verified")
is_scam = Filter(lambda e: bool(_rget(e, "from", "is_scam")), name="is_scam")
is_fake = Filter(lambda e: bool(_rget(e, "from", "is_fake")), name="is_fake")
is_support = Filter(lambda e: bool(_rget(e, "from", "is_support")), name="is_support")
is_contact = Filter(lambda e: bool(_rget(e, "from", "is_contact")), name="is_contact")
is_mutual_contact = Filter(lambda e: bool(_rget(e, "from", "is_mutual_contact")), name="is_mutual_contact")


class lang_code(Filter):
    def __init__(self, lang: str):
        self._lang = lang.lower()
        super().__init__(fn=self._chk, name=f"lang_code({lang})")

    def _chk(self, e: Obj) -> bool:
        lc = _rget(e, "from", "language_code")
        return str(lc or "").lower() == self._lang



edited = Filter(lambda e: bool(_rget(e, "edit_date")), name="edited")
forwarded = Filter(
    lambda e: bool(_rget(e, "forward_date") or _rget(e, "forward_from") or _rget(e, "forward_from_chat") or _rget(e, "forward_from_message_id")),
    name="forwarded"
)
reply = Filter(lambda e: bool(_rget(e, "reply_to_message") or _rget(e, "reply_to")), name="reply")
pinned = Filter(lambda e: bool(_rget(e, "pinned_message")), name="pinned")
has_protected_content = Filter(lambda e: bool(_rget(e, "has_protected_content")), name="has_protected_content")
has_media_spoiler = Filter(lambda e: bool(_rget(e, "has_media_spoiler")), name="has_media_spoiler")
via_bot = Filter(lambda e: bool(_rget(e, "via_bot")), name="via_bot")
is_topic_message = Filter(lambda e: bool(_rget(e, "is_topic_message") or _rget(e, "message_thread_id")), name="is_topic_message")
has_markup = Filter(lambda e: bool(_rget(e, "reply_markup")), name="has_markup")
has_inline_kbd = Filter(
    lambda e: bool(cast(dict[str, object], _rget(e, "reply_markup") or {}).get("inline_keyboard")),
    name="has_inline_kbd"
)
has_reply_kbd = Filter(
    lambda e: bool(cast(dict[str, object], _rget(e, "reply_markup") or {}).get("keyboard")),
    name="has_reply_kbd"
)
silent = Filter(lambda e: bool(_rget(e, "disable_notification")), name="silent")
from_offline = Filter(lambda e: bool(_rget(e, "from_offline")), name="from_offline")
effect = Filter(lambda e: bool(_rget(e, "effect_id")), name="effect")
has_web_preview = Filter(lambda e: bool(_rget(e, "web_page")), name="has_web_preview")
noforwards = Filter(lambda e: bool(_rget(e, "noforwards")), name="noforwards")



class views(Filter):
    def __init__(self, min_views: int):
        self._min = min_views
        super().__init__(fn=self._chk, name=f"views({min_views})")

    def _chk(self, e: Obj) -> bool:
        v = _rget(e, "views")
        value = _event_int(v if v is not None else 0)
        return value is not None and value >= self._min


class forwards(Filter):
    def __init__(self, min_forwards: int):
        self._min = min_forwards
        super().__init__(fn=self._chk, name=f"forwards({min_forwards})")

    def _chk(self, e: Obj) -> bool:
        f = _rget(e, "forwards")
        value = _event_int(f if f is not None else 0)
        return value is not None and value >= self._min


reaction = Filter(lambda e: bool(_rget(e, "reactions")) or e.update_type in ("message_reaction", "message_reaction_count"), name="reaction")
has_sender_name = Filter(lambda e: bool(_rget(e, "sender_name")), name="has_sender_name")
signature = Filter(lambda e: bool(_rget(e, "author_signature")), name="signature")


class message_id(Filter):
    def __init__(self, msg_id: int):
        self._mid = msg_id
        super().__init__(fn=self._chk, name=f"message_id({msg_id})")

    def _chk(self, e: Obj) -> bool:
        mid = getattr(e, "id", None) or getattr(e, "msg_id", None)
        return _same_int(mid, self._mid)



new_chat_members = Filter(lambda e: bool(_rget(e, "new_chat_members")), name="new_chat_members")
left_chat_member = Filter(lambda e: bool(_rget(e, "left_chat_member")), name="left_chat_member")
new_chat_title = Filter(lambda e: bool(_rget(e, "new_chat_title")), name="new_chat_title")
new_chat_photo = Filter(lambda e: bool(_rget(e, "new_chat_photo")), name="new_chat_photo")
delete_chat_photo = Filter(lambda e: bool(_rget(e, "delete_chat_photo")), name="delete_chat_photo")
group_created = Filter(lambda e: bool(_rget(e, "group_chat_created")), name="group_created")
supergroup_created = Filter(lambda e: bool(_rget(e, "supergroup_chat_created")), name="supergroup_created")
channel_created = Filter(lambda e: bool(_rget(e, "channel_chat_created")), name="channel_created")
migrate_to = Filter(lambda e: bool(_rget(e, "migrate_to_chat_id")), name="migrate_to")
migrate_from = Filter(lambda e: bool(_rget(e, "migrate_from_chat_id")), name="migrate_from")
pinned_msg = Filter(lambda e: bool(_rget(e, "pinned_message")), name="pinned_msg")
connected_website = Filter(lambda e: bool(_rget(e, "connected_website")), name="connected_website")
proximity_alert = Filter(lambda e: bool(_rget(e, "proximity_alert_triggered")), name="proximity_alert")
video_chat_started = Filter(lambda e: bool(_rget(e, "video_chat_started")), name="video_chat_started")
video_chat_ended = Filter(lambda e: bool(_rget(e, "video_chat_ended")), name="video_chat_ended")
video_chat_scheduled = Filter(lambda e: bool(_rget(e, "video_chat_scheduled")), name="video_chat_scheduled")
message_auto_delete_timer = Filter(lambda e: bool(_rget(e, "message_auto_delete_timer_changed")), name="message_auto_delete_timer")
successful_payment = Filter(lambda e: bool(_rget(e, "successful_payment")), name="successful_payment")
refunded_payment = Filter(lambda e: bool(_rget(e, "refunded_payment")), name="refunded_payment")
users_shared = Filter(lambda e: bool(_rget(e, "users_shared")), name="users_shared")
chat_shared = Filter(lambda e: bool(_rget(e, "chat_shared")), name="chat_shared")
write_access_allowed = Filter(lambda e: bool(_rget(e, "write_access_allowed")), name="write_access_allowed")
boost_added = Filter(lambda e: bool(_rget(e, "boost_added")), name="boost_added")
forum_topic_created = Filter(lambda e: bool(_rget(e, "forum_topic_created")), name="forum_topic_created")
forum_topic_edited = Filter(lambda e: bool(_rget(e, "forum_topic_edited")), name="forum_topic_edited")
forum_topic_closed = Filter(lambda e: bool(_rget(e, "forum_topic_closed")), name="forum_topic_closed")
forum_topic_reopened = Filter(lambda e: bool(_rget(e, "forum_topic_reopened")), name="forum_topic_reopened")
general_forum_topic_hidden = Filter(lambda e: bool(_rget(e, "general_forum_topic_hidden")), name="general_forum_topic_hidden")
general_forum_topic_unhidden = Filter(lambda e: bool(_rget(e, "general_forum_topic_unhidden")), name="general_forum_topic_unhidden")
giveaway_created = Filter(lambda e: bool(_rget(e, "giveaway_created")), name="giveaway_created")
giveaway_completed = Filter(lambda e: bool(_rget(e, "giveaway_completed")), name="giveaway_completed")
giveaway_winners = Filter(lambda e: bool(_rget(e, "giveaway_winners")), name="giveaway_winners")

service = Filter(
    lambda e: any(_rget(e, k) for k in (
        "new_chat_members", "left_chat_member", "new_chat_title", "new_chat_photo",
        "delete_chat_photo", "group_chat_created", "supergroup_chat_created",
        "channel_chat_created", "migrate_to_chat_id", "migrate_from_chat_id",
        "pinned_message", "connected_website", "proximity_alert_triggered",
        "video_chat_started", "video_chat_ended", "video_chat_scheduled",
        "message_auto_delete_timer_changed", "successful_payment",
        "forum_topic_created", "forum_topic_edited", "forum_topic_closed",
        "forum_topic_reopened", "general_forum_topic_hidden", "general_forum_topic_unhidden",
        "boost_added", "giveaway_created", "giveaway_completed", "giveaway_winners",
        "write_access_allowed", "users_shared", "chat_shared",
    )),
    name="service"
)



class cb_data(Filter):
    def __init__(self, data: str):
        self._d = data
        super().__init__(fn=self._chk, name=f"cb_data({data!r})")

    def _chk(self, e: Obj) -> bool:
        return getattr(e, "data", None) == self._d


class cb_startswith(Filter):
    def __init__(self, prefix: str):
        self._p = prefix
        super().__init__(fn=self._chk, name=f"cb_startswith({prefix!r})")

    def _chk(self, e: Obj) -> bool:
        d = getattr(e, "data", None) or ""
        return d.startswith(self._p)


class cb_endswith(Filter):
    def __init__(self, suffix: str):
        self._s = suffix
        super().__init__(fn=self._chk, name=f"cb_endswith({suffix!r})")

    def _chk(self, e: Obj) -> bool:
        d = getattr(e, "data", None) or ""
        return d.endswith(self._s)


class cb_contains(Filter):
    def __init__(self, substring: str):
        self._s = substring
        super().__init__(fn=self._chk, name=f"cb_contains({substring!r})")

    def _chk(self, e: Obj) -> bool:
        d = getattr(e, "data", None) or ""
        return self._s in d


class cb_regex(Filter):
    def __init__(self, pattern: str, flags: int = 0):
        self._rx = _re.compile(pattern, flags)
        super().__init__(fn=self._chk, name=f"cb_regex({pattern!r})")

    def _chk(self, e: Obj) -> bool:
        d = getattr(e, "data", None) or ""
        m = self._rx.search(d)
        if m:
            try:
                object.__setattr__(e, "match", m)
            except (AttributeError, TypeError):
                pass
            return True
        return False


class cb_payload(Filter):
    def __init__(self, prefix: str, sep: str = ":"):
        self._p = prefix + sep
        super().__init__(fn=self._chk, name=f"cb_payload({prefix!r})")

    def _chk(self, e: Obj) -> bool:
        d = getattr(e, "data", None) or ""
        if d.startswith(self._p):
            try:
                object.__setattr__(e, "payload", d[len(self._p):])
            except (AttributeError, TypeError):
                pass
            return True
        return False


class cb_json(Filter):
    def __init__(self, key: str, value: Any = None):
        self._key = key
        self._val = value
        super().__init__(fn=self._chk, name=f"cb_json({key!r})")

    def _chk(self, e: Obj) -> bool:
        d = getattr(e, "data", None) or ""
        try:
            obj = _json.loads(d)
            if not isinstance(obj, dict):
                return False
            if self._val is not None:
                ok = cast(dict[str, object], obj).get(self._key) == self._val
            else:
                ok = self._key in obj
            if ok:
                try:
                    object.__setattr__(e, "json_data", obj)
                except (AttributeError, TypeError):
                    pass
            return ok
        except Exception:
            return False


class cb_kvp(Filter):
    def __init__(self, key: str, sep: str = "=", pair_sep: str = "&"):
        self._key = key
        self._sep = sep
        self._ps = pair_sep
        super().__init__(fn=self._chk, name=f"cb_kvp({key!r})")

    def _chk(self, e: Obj) -> bool:
        d = getattr(e, "data", None) or ""
        for pair in d.split(self._ps):
            if self._sep in pair:
                k, v = pair.split(self._sep, 1)
                if k == self._key:
                    try:
                        object.__setattr__(e, "payload", v)
                    except (AttributeError, TypeError):
                        pass
                    return True
        return False


class cb_from(Filter):
    def __init__(self, user_id: int):
        self._uid = user_id
        super().__init__(fn=self._chk, name=f"cb_from({user_id})")

    def _chk(self, e: Obj) -> bool:
        fid = getattr(e, "from_id", None)
        return _same_int(fid, self._uid)


class cb_chat(Filter):
    def __init__(self, chat_id: int):
        self._cid = chat_id
        super().__init__(fn=self._chk, name=f"cb_chat({chat_id})")

    def _chk(self, e: Obj) -> bool:
        cid = getattr(e, "chat_id", None)
        return _same_int(cid, self._cid)


class cb_msg(Filter):
    def __init__(self, msg_id: int):
        self._mid = msg_id
        super().__init__(fn=self._chk, name=f"cb_msg({msg_id})")

    def _chk(self, e: Obj) -> bool:
        mid = getattr(e, "msg_id", None)
        return _same_int(mid, self._mid)


cb_game = Filter(lambda e: bool(_rget(e, "game_short_name")), name="cb_game")
cb_any = Filter(lambda e: True, name="cb_any")



poll_filter = Filter(lambda e: True, name="poll_filter")
poll_closed = Filter(lambda e: bool(getattr(e, "closed", False)), name="poll_closed")
poll_open = Filter(lambda e: e.update_type != "poll_answer" and not bool(getattr(e, "closed", True)), name="poll_open")


class poll_question(Filter):
    def __init__(self, question: str):
        self._q = question
        super().__init__(fn=self._chk, name=f"poll_question({question!r})")

    def _chk(self, e: Obj) -> bool:
        return (getattr(e, "question", None) or "") == self._q


class poll_contains(Filter):
    def __init__(self, text: str):
        self._t = text.lower()
        super().__init__(fn=self._chk, name=f"poll_contains({text!r})")

    def _chk(self, e: Obj) -> bool:
        q = (getattr(e, "question", None) or "").lower()
        return self._t in q


class poll_regex(Filter):
    def __init__(self, pattern: str, flags: int = 0):
        self._rx = _re.compile(pattern, flags)
        super().__init__(fn=self._chk, name=f"poll_regex({pattern!r})")

    def _chk(self, e: Obj) -> bool:
        q = getattr(e, "question", None) or ""
        return bool(self._rx.search(q))


class poll_type(Filter):
    def __init__(self, pt: str):
        self._pt = pt
        super().__init__(fn=self._chk, name=f"poll_type({pt})")

    def _chk(self, e: Obj) -> bool:
        return _rget(e, "type") == self._pt


class poll_chat(Filter):
    def __init__(self, chat_id: int):
        self._cid = chat_id
        super().__init__(fn=self._chk, name=f"poll_chat({chat_id})")

    def _chk(self, e: Obj) -> bool:
        cid = getattr(e, "chat_id", None)
        return _same_int(cid, self._cid)


class poll_option(Filter):
    def __init__(self, idx: int):
        self._idx = idx
        super().__init__(fn=self._chk, name=f"poll_option({idx})")

    def _chk(self, e: Obj) -> bool:
        raw: dict[str, Any] | None = getattr(e, "raw", None)
        if not isinstance(raw, dict):
            return False
        for src in ("options", "chosen_options", "option_ids"):
            opts: list[int | str | dict[str, object]] | None = e.get(src)
            if isinstance(opts, list):
                for o in opts:
                    v = o if not isinstance(o, dict) else (o.get("option_id") or o.get("option") or o.get("id"))
                    if _same_int(v, self._idx):
                        return True
        return False


poll_any = poll_filter
poll_answer = Filter(lambda e: getattr(e, "update_type", None) == "poll_answer", name="poll_answer")



def _mtrans(e: Obj, old_s: str | None, new_s: str | None) -> bool:
    old_ok = old_s is None or getattr(e, "old", None) == old_s
    new_ok = new_s is None or getattr(e, "new", None) == new_s
    return old_ok and new_ok


member_joined = Filter(lambda e: _mtrans(e, None, "member"), name="member_joined")
member_left = Filter(
    lambda e: _mtrans(e, "member", "left") or _mtrans(e, "member", "kicked"),
    name="member_left"
)
member_banned = Filter(lambda e: _mtrans(e, None, "kicked"), name="member_banned")
member_unbanned = Filter(
    lambda e: _mtrans(e, "kicked", "member") or _mtrans(e, "restricted", "member"),
    name="member_unbanned"
)
member_promoted = Filter(lambda e: _mtrans(e, "member", "administrator"), name="member_promoted")
member_demoted = Filter(lambda e: _mtrans(e, "administrator", "member"), name="member_demoted")
member_restricted = Filter(lambda e: _mtrans(e, "member", "restricted"), name="member_restricted")
member_unrestricted = Filter(lambda e: _mtrans(e, "restricted", "member"), name="member_unrestricted")


class member_status(Filter):
    def __init__(self, status: str):
        self._st = status
        super().__init__(fn=self._chk, name=f"member_status({status})")

    def _chk(self, e: Obj) -> bool:
        return getattr(e, "new", None) == self._st


class member_chat(Filter):
    def __init__(self, chat_id: int):
        self._cid = chat_id
        super().__init__(fn=self._chk, name=f"member_chat({chat_id})")

    def _chk(self, e: Obj) -> bool:
        cid = getattr(e, "chat_id", None)
        return _same_int(cid, self._cid)


class member_user(Filter):
    def __init__(self, user_id: int):
        self._uid = user_id
        super().__init__(fn=self._chk, name=f"member_user({user_id})")

    def _chk(self, e: Obj) -> bool:
        uid = getattr(e, "user_id", None)
        return _same_int(uid, self._uid)


class member_by(Filter):
    def __init__(self, admin_id: int):
        self._aid = admin_id
        super().__init__(fn=self._chk, name=f"member_by({admin_id})")

    def _chk(self, e: Obj) -> bool:
        fid = getattr(e, "from_id", None)
        return _same_int(fid, self._aid)


member_self = Filter(
    lambda e: getattr(e, "user_id", None) is not None and getattr(e, "user_id", None) == getattr(getattr(e, "app", None), "self_id", object()),
    name="member_self"
)
member_any = Filter(lambda e: True, name="member_any")



class update_type(Filter):
    _MAP = {"msg": "msg", "cb": "cb", "poll": "poll", "member": "member", "inline": "inline", "update": "update", "edit": "edit"}

    def __init__(self, *types: str):
        self._ts = {self._MAP.get(t, t) for t in types}
        super().__init__(fn=self._chk, name=f"update_type({types})")

    def _chk(self, e: Obj) -> bool:
        return getattr(e, "kind", None) in self._ts or getattr(e, "update_type", None) in self._ts


class network(Filter):
    def __init__(self, net: str):
        self._net = net
        super().__init__(fn=self._chk, name=f"network({net})")

    def _chk(self, e: Obj) -> bool:
        return getattr(e, "src", None) == self._net


class user(Filter):
    def __init__(self, user_id: int):
        self._uid = user_id
        super().__init__(fn=self._chk, name=f"user({user_id})")

    def _chk(self, e: Obj) -> bool:
        fid = getattr(e, "from_id", None) or getattr(e, "user_id", None)
        return _same_int(fid, self._uid)


def _state_key(e: Obj) -> tuple[int, int] | None:
    chat_id, user_id = e.chat_id, e.from_id
    if chat_id is None or user_id is None:
        return None
    try:
        return int(chat_id), int(user_id)
    except (TypeError, ValueError, OverflowError):
        return None


class state_any(Filter):
    def __init__(self, *names: str):
        self._names = set(names)
        super().__init__(fn=self._chk, name=f"state_any({names})", _async_fn=self._achk)

    def _chk(self, e: Obj) -> bool:
        key = _state_key(e)
        fsm = getattr(e.app, "fsm", None)
        return key is not None and fsm is not None and fsm.get(*key) in self._names

    async def _achk(self, e: Obj) -> bool:
        key = _state_key(e)
        fsm = getattr(e.app, "fsm", None)
        if key is None or fsm is None:
            return False
        if type(fsm) is FSMEngine:
            return await fsm.aget_event_state(e, key) in self._names
        return await fsm.aget(*key) in self._names


class state(state_any):
    def __init__(self, name: str):
        super().__init__(name)
        self.name = f"state({name!r})"


any_filter = Filter(lambda e: True, name="any")
none_filter = Filter(lambda e: False, name="none")


class func(Filter):
    def __init__(self, fn: Callable[[Obj], bool], name: str | None = None):
        super().__init__(fn=fn, name=name or f"func({getattr(fn, '__name__', 'λ')})")


def all_of(*filters: FilterLike) -> Filter:
    if not filters:
        return any_filter
    r = _as_filter(filters[0])
    for f in filters[1:]:
        r = r & f
    r.name = f"all_of({len(filters)})"
    return r


def any_of(*filters: FilterLike) -> Filter:
    if not filters:
        return none_filter
    r = _as_filter(filters[0])
    for f in filters[1:]:
        r = r | f
    r.name = f"any_of({len(filters)})"
    return r


def none_of(*filters: FilterLike) -> Filter:
    return ~any_of(*filters)


def _count_filters(
    name: str, op: Callable[[int, int], bool], n: int, filters: tuple[Filter, ...]
) -> Filter:
    async def check(e: Obj) -> bool:
        total = 0
        for f in filters:
            total += await f.matches(e)
        return op(total, n)

    return Filter(lambda e: op(sum(1 for f in filters if f(e)), n),
                  name=f"{name}({n},{len(filters)})", _async_fn=_async_if(check, *filters))


def at_least(n: int, *filters: Filter) -> Filter:
    return _count_filters("at_least", ge, n, filters)


def at_most(n: int, *filters: Filter) -> Filter:
    return _count_filters("at_most", le, n, filters)


def exactly(n: int, *filters: Filter) -> Filter:
    return _count_filters("exactly", eq, n, filters)


def invert(f: Filter) -> Filter:
    return ~f



def if_(cond: Filter, then_f: Filter, else_f: Filter | None = None) -> Filter:
    ef = else_f or none_filter
    async def check(e: Obj) -> bool:
        return await (then_f if await cond.matches(e) else ef).matches(e)

    return Filter(lambda e: then_f(e) if cond(e) else ef(e), name="if_(...)",
                  _async_fn=_async_if(check, cond, then_f, ef))

def unless(filter_a: Filter, filter_b: Filter) -> Filter:
    return if_(~filter_b, filter_a)



def _async_inner(inner: FilterLike | None) -> Filter | None:
    return inner if isinstance(inner, Filter) and inner.requires_async else None


class once(Filter):
    def __init__(self, inner: FilterLike | None = None):
        self._ok = False
        self._inner = inner
        self._async_inner = _async_inner(inner)
        super().__init__(fn=self._chk, name="once", _async_fn=self._achk if self._async_inner is not None else None)

    def _chk(self, e: Obj) -> bool:
        if self._ok:
            return False
        ok = self._inner(e) if self._inner else True
        if ok:
            self._ok = True
        return ok

    async def _achk(self, e: Obj) -> bool:
        inner = self._async_inner
        if inner is None:
            return self._chk(e)
        if self._ok or not await inner.matches(e) or self._ok:
            return False
        self._ok = True
        return True


class limit(Filter):
    def __init__(self, n: int, inner: FilterLike | None = None):
        self._max = n
        self._cnt = 0
        self._inner = inner
        self._async_inner = _async_inner(inner)
        super().__init__(fn=self._chk, name=f"limit({n})", _async_fn=self._achk if self._async_inner is not None else None)

    def _chk(self, e: Obj) -> bool:
        if self._cnt >= self._max:
            return False
        ok = self._inner(e) if self._inner else True
        if ok:
            self._cnt += 1
        return ok

    async def _achk(self, e: Obj) -> bool:
        inner = self._async_inner
        if inner is None:
            return self._chk(e)
        if self._cnt >= self._max or not await inner.matches(e) or self._cnt >= self._max:
            return False
        self._cnt += 1
        return True


class every_n(Filter):
    def __init__(self, n: int, inner: FilterLike | None = None):
        if type(n) is not int or n < 1:
            raise ValueError("every_n requires an integer n >= 1")
        self._n = n
        self._cnt = 0
        self._inner = inner
        self._async_inner = _async_inner(inner)
        super().__init__(fn=self._chk, name=f"every_n({n})", _async_fn=self._achk if self._async_inner is not None else None)

    def _chk(self, e: Obj) -> bool:
        ok = self._inner(e) if self._inner else True
        if not ok:
            return False
        self._cnt = (self._cnt + 1) % self._n
        return not self._cnt

    async def _achk(self, e: Obj) -> bool:
        inner = self._async_inner
        if inner is None:
            return self._chk(e)
        if not await inner.matches(e):
            return False
        self._cnt = (self._cnt + 1) % self._n
        return not self._cnt


_MAX_RATE_KEYS = 4096
_RATE_PRUNE_LIMIT = 16


class _RateBuckets[T](OrderedDict[str, tuple[float, T]]):
    _sweep_at = float("inf")

    def __init__(self, overflow: Literal["reject", "evict"]) -> None:
        super().__init__()
        if overflow not in ("reject", "evict"):
            raise ValueError("rate overflow must be 'reject' or 'evict'")
        self.evict = overflow == "evict"

    def age(self, now: float, *, inclusive: bool = False) -> None:
        if now < self._sweep_at or (now == self._sweep_at and not inclusive):
            return
        for _ in range(_RATE_PRUNE_LIMIT):
            if not self:
                self._sweep_at = float("inf")
                return
            first = next(iter(self))
            expires = self[first][0]
            if now < expires or (now == expires and not inclusive):
                self._sweep_at = expires
                return
            self.popitem(last=False)

    def remember(self, key: str, expires: float, value: T) -> bool:
        if len(self) >= _MAX_RATE_KEYS and key not in self:
            if not self.evict or not self:
                return False
            self.popitem(last=False)
        if not self:
            self._sweep_at = expires
        self[key] = (expires, value)
        self.move_to_end(key)
        return True


class cooldown(Filter):
    """At capacity, reject new keys unless overflow="evict" forgets the oldest limit."""

    def __init__(self, seconds: float, inner: FilterLike | None = None, key: str = "chat_id", *, overflow: Literal["reject", "evict"] = "reject"):
        self._secs = seconds
        self._last = _RateBuckets[None](overflow)
        self._inner = inner
        self._async_inner = _async_inner(inner)
        self._key = key
        super().__init__(fn=self._chk, name=f"cooldown({seconds}s)", _async_fn=self._achk if self._async_inner is not None else None)

    def _ready(self, key: str, now: float) -> bool:
        if self._secs <= 0:
            return True
        self._last.age(now, inclusive=True)
        previous = self._last.get(key)
        return now >= previous[0] if previous is not None else len(self._last) < _MAX_RATE_KEYS or self._last.evict

    def _chk(self, e: Obj) -> bool:
        key = str(getattr(e, self._key, "__g__"))
        now = _time.monotonic()
        if not self._ready(key, now) or (self._inner is not None and not self._inner(e)):
            return False
        return self._secs <= 0 or self._last.remember(key, now + self._secs, None)

    async def _achk(self, e: Obj) -> bool:
        inner = self._async_inner
        if inner is None:
            return self._chk(e)
        key = str(getattr(e, self._key, "__g__"))
        if not self._ready(key, _time.monotonic()) or not await inner.matches(e):
            return False
        now = _time.monotonic()
        return self._ready(key, now) and (self._secs <= 0 or self._last.remember(key, now + self._secs, None))


class throttled(Filter):
    """At capacity, reject new keys unless overflow="evict" forgets the oldest limit."""

    def __init__(self, rate: int, per: float, inner: FilterLike | None = None, key: str = "chat_id", *, overflow: Literal["reject", "evict"] = "reject"):
        self._rate = rate
        self._per = per
        self._win = _RateBuckets[deque[float]](overflow)
        self._inner = inner
        self._async_inner = _async_inner(inner)
        self._key = key
        super().__init__(fn=self._chk, name=f"throttled({rate}/{per}s)", _async_fn=self._achk if self._async_inner is not None else None)

    def _ready(self, key: str, now: float) -> bool:
        if self._rate <= 0:
            return False
        self._win.age(now)
        previous = self._win.get(key)
        if previous is None:
            return len(self._win) < _MAX_RATE_KEYS or self._win.evict
        ts = previous[1]
        cutoff = now - self._per
        while ts and ts[0] < cutoff:
            ts.popleft()
        return len(ts) < self._rate

    def _record(self, key: str, now: float) -> bool:
        previous = self._win.get(key)
        ts = previous[1] if previous is not None else deque[float]()
        ts.append(now)
        return self._win.remember(key, now + self._per, ts)

    def _chk(self, e: Obj) -> bool:
        key = str(getattr(e, self._key, "__g__"))
        now = _time.monotonic()
        if not self._ready(key, now) or (self._inner is not None and not self._inner(e)):
            return False
        return self._record(key, now)

    async def _achk(self, e: Obj) -> bool:
        inner = self._async_inner
        if inner is None:
            return self._chk(e)
        key = str(getattr(e, self._key, "__g__"))
        if not self._ready(key, _time.monotonic()) or not await inner.matches(e):
            return False
        now = _time.monotonic()
        return self._ready(key, now) and self._record(key, now)


def _safe_cmp(a: Any, b: Any, op: str) -> bool:
    try:
        if op == ">":
            return a > b
        if op == "<":
            return a < b
        if op == ">=":
            return a >= b
        return a <= b
    except TypeError:
        return False


class _MagicAttr:
    __slots__ = ("_path",)

    def __init__(self, path: tuple[str | tuple[object], ...] = ()) -> None:
        self._path = path

    def __getattr__(self, name: str) -> "_MagicAttr":
        if name.startswith("_") and name != "_":
            raise AttributeError(name)
        return _MagicAttr(self._path + (name,))

    def __getitem__(self, key: Any) -> "_MagicAttr":
        return _MagicAttr(self._path + ((key,),))

    def _resolve(self, e: Obj) -> Any:
        cur: Any = e
        for step in self._path:
            if isinstance(step, tuple):
                try:
                    cur = cur[step[0]]
                except (KeyError, IndexError, TypeError):
                    return None
            else:
                cur = getattr(cur, step, None)
                if cur is None:
                    return None
        return cur

    def _wrap(self, fn: Callable[[Obj], bool], name: str) -> Filter:
        return Filter(fn=fn, name=name)

    def __eq__(self, other: object) -> Any:
        return self._wrap(lambda e: self._resolve(e) == other, f"F{'.'.join(str(s) for s in self._path)} == {other!r}")

    def __ne__(self, other: object) -> Any:
        return self._wrap(lambda e: self._resolve(e) != other, f"F{'.'.join(str(s) for s in self._path)} != {other!r}")

    def __gt__(self, other: Any) -> Filter:
        return self._wrap(lambda e: _safe_cmp(self._resolve(e), other, ">"), f"F.{'.'.join(str(s) for s in self._path)} > {other!r}")

    def __lt__(self, other: Any) -> Filter:
        return self._wrap(lambda e: _safe_cmp(self._resolve(e), other, "<"), f"F.{'.'.join(str(s) for s in self._path)} < {other!r}")

    def __ge__(self, other: Any) -> Filter:
        return self._wrap(lambda e: _safe_cmp(self._resolve(e), other, ">="), f"F.{'.'.join(str(s) for s in self._path)} >= {other!r}")

    def __le__(self, other: Any) -> Filter:
        return self._wrap(lambda e: _safe_cmp(self._resolve(e), other, "<="), f"F.{'.'.join(str(s) for s in self._path)} <= {other!r}")

    def __invert__(self) -> Filter:
        return self._wrap(lambda e: not bool(self._resolve(e)), f"~F.{'.'.join(str(s) for s in self._path)}")

    def contains(self, other: Any) -> Filter:
        def chk(e: Obj) -> bool:
            try:
                return other in (self._resolve(e) or "")
            except (TypeError, ValueError):
                return False
        return self._wrap(chk, f"F.{'.'.join(str(s) for s in self._path)}.contains({other!r})")

    def startswith(self, p: str) -> Filter:
        return self._wrap(lambda e: isinstance(value := self._resolve(e), str) and value.startswith(p), f"F.{'.'.join(str(s) for s in self._path)}.startswith({p!r})")

    def endswith(self, p: str) -> Filter:
        return self._wrap(lambda e: isinstance(value := self._resolve(e), str) and value.endswith(p), f"F.{'.'.join(str(s) for s in self._path)}.endswith({p!r})")

    def matches(self, pattern: str, flags: int = 0) -> Filter:
        rx = _re.compile(pattern, flags)
        return self._wrap(lambda e: isinstance(value := self._resolve(e), str) and rx.search(value) is not None, f"F.{'.'.join(str(s) for s in self._path)}.matches({pattern!r})")

    def in_(self, others: Any) -> Filter:
        seq = tuple(cast(Iterable[object], others)) if isinstance(others, (list, tuple, set)) else others
        return self._wrap(lambda e: self._resolve(e) in seq, f"F.{'.'.join(str(s) for s in self._path)}.in_({others!r})")


F = _MagicAttr()


class filter_data(Filter):
    def __init__(self, **kwargs: Any):
        self._spec = kwargs
        has_async = any(isinstance(v, Filter) and v.requires_async for v in kwargs.values())
        super().__init__(fn=self._chk, name=f"filter_data({kwargs})", _async_fn=self._achk if has_async else None)

    def _chk(self, e: Obj) -> bool:
        for k, v in self._spec.items():
            if isinstance(v, Filter):
                if not v(e):
                    return False
            elif getattr(e, k, None) != v:
                return False
        return True

    async def _achk(self, e: Obj) -> bool:
        for k, v in self._spec.items():
            if isinstance(v, Filter):
                if not await v.matches(e):
                    return False
            elif getattr(e, k, None) != v:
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
            super().__init__(fn=lambda e: contains in (getattr(e, "caption", "") or ""), name=f"caption({contains})")
        else:
            super().__init__(fn=lambda e: bool(getattr(e, "caption", "") or ""), name="caption")


class args_count(Filter):
    def __init__(self, n: int):
        super().__init__(fn=lambda e: len([a for a in str(getattr(e, "args", "") or "").split() if a]) == n, name=f"args_count({n})")


class args_n(Filter):
    def __init__(self, n: int):
        super().__init__(fn=lambda e: len([a for a in str(getattr(e, "args", "") or "").split() if a]) >= n, name=f"args_n({n})")


class arg_is(Filter):
    def __init__(self, idx: int, value: str, ignore_case: bool = False):
        def chk(e: Obj) -> bool:
            args = [a for a in str(getattr(e, "args", "") or "").split() if a]
            if idx >= len(args):
                return False
            a = args[idx]
            return a.lower() == value.lower() if ignore_case else a == value
        super().__init__(fn=chk, name=f"arg_is({idx},{value})")


class arg_int(Filter):
    def __init__(self, idx: int = 0):
        def chk(e: Obj) -> bool:
            args = [a for a in str(getattr(e, "args", "") or "").split() if a]
            if not -len(args) <= idx < len(args):
                return False
            try:
                int(args[idx])
                return True
            except ValueError:
                return False
        super().__init__(fn=chk, name=f"arg_int({idx})")


class arg_float(Filter):
    def __init__(self, idx: int = 0):
        def chk(e: Obj) -> bool:
            args = [a for a in str(getattr(e, "args", "") or "").split() if a]
            if not -len(args) <= idx < len(args):
                return False
            try:
                float(args[idx])
                return True
            except ValueError:
                return False
        super().__init__(fn=chk, name=f"arg_float({idx})")


class in_chat(Filter):
    def __init__(self, *chats: Hashable):
        def normalize(value: Hashable) -> Hashable:
            if isinstance(value, str):
                parsed = parse_decimal_int(value.strip())
                if parsed is not None:
                    return parsed
            return value

        ids = {normalize(value) for value in chats}

        def chk(e: Obj) -> bool:
            try:
                return normalize(e.chat_id) in ids
            except TypeError:
                return False
        super().__init__(fn=chk, name=f"in_chat({chats})")


class chat_id_range(Filter):
    def __init__(self, lo: int, hi: int):
        def chk(e: Obj) -> bool:
            cid = getattr(e, "chat_id", None)
            if cid is None:
                return False
            try:
                return lo <= int(cid) <= hi
            except (TypeError, ValueError, OverflowError):
                return False
        super().__init__(fn=chk, name=f"chat_id_range({lo},{hi})")


class reply_to_me(Filter):
    def __init__(self):
        def chk(e: Obj) -> bool:
            raw: dict[str, Any] | None = getattr(e, "raw", {})
            r: dict[str, int] | None = raw.get("reply_to_message") if isinstance(raw, dict) else None
            if not isinstance(r, dict):
                return False
            app = getattr(e, "app", None)
            self_id = getattr(app, "self_id", None) if app is not None else None
            if self_id is None:
                return False
            rf = r.get("from_id")
            return _same_int(rf, self_id)
        super().__init__(fn=chk, name="reply_to_me")


class forwarded_from(Filter):
    def __init__(self, uid: int):
        def chk(e: Obj) -> bool:
            raw: dict[str, Any] | None = getattr(e, "raw", {})
            fwd: dict[str, int] | int | None = raw.get("forward_from") or raw.get("forward_from_id") if isinstance(raw, dict) else None
            u = fwd.get("id") if isinstance(fwd, dict) else fwd
            try:
                return u is not None and int(u) == int(uid)
            except (TypeError, ValueError, OverflowError):
                return False
        super().__init__(fn=chk, name=f"forwarded_from({uid})")


class edited_recently(Filter):
    def __init__(self, within: float = 300.0):
        def chk(e: Obj) -> bool:
            raw: dict[str, Any] | None = getattr(e, "raw", {})
            if not isinstance(raw, dict):
                return False
            d = raw.get("edit_date")
            o = raw.get("date")
            edited = _event_int(d)
            original = _event_int(o)
            return edited is not None and original is not None and 0 <= edited - original <= within
        super().__init__(fn=chk, name=f"edited_recently({within})")


class time_window(Filter):
    def __init__(self, start_hour: int, end_hour: int, tz: int = 0):
        def chk(e: Obj) -> bool:
            import time as _t
            h = (_t.gmtime().tm_hour + tz) % 24
            if start_hour <= end_hour:
                return start_hour <= h < end_hour
            return h >= start_hour or h < end_hour
        super().__init__(fn=chk, name=f"time_window({start_hour}-{end_hour})")


class weekday(Filter):
    def __init__(self, *days: int):
        ds = set(days)
        def chk(e: Obj) -> bool:
            import time as _t
            return _t.gmtime().tm_wday in ds
        super().__init__(fn=chk, name=f"weekday({days})")


class random_chance(Filter):
    def __init__(self, p: float):
        def chk(e: Obj) -> bool:
            import random as _r
            return _r.random() < p
        super().__init__(fn=chk, name=f"random_chance({p})")


class silent_msg(Filter):
    def __init__(self):
        super().__init__(fn=lambda e: bool(getattr(e, "raw", {}).get("has_silent_silent", False) or getattr(e, "raw", {}).get("silent", False) or getattr(e, "raw", {}).get("disable_notification", False)), name="silent_msg")


class outgoing(Filter):
    def __init__(self):
        def chk(e: Obj) -> bool:
            raw: dict[str, Any] | None = getattr(e, "raw", {})
            if not isinstance(raw, dict):
                return False
            if raw.get("out") is not None:
                return bool(raw["out"])
            app = getattr(e, "app", None)
            sid = getattr(app, "self_id", None) if app is not None else None
            f = raw.get("from_id")
            return _same_int(f, sid)
        super().__init__(fn=chk, name="outgoing")


class incoming(Filter):
    def __init__(self):
        def chk(e: Obj) -> bool:
            raw: dict[str, Any] | None = getattr(e, "raw", {})
            if not isinstance(raw, dict):
                return False
            if raw.get("out") is not None:
                return not raw["out"]
            app = getattr(e, "app", None)
            sid = getattr(app, "self_id", None) if app is not None else None
            f = raw.get("from_id")
            return not _same_int(f, sid)
        super().__init__(fn=chk, name="incoming")


class from_chat_type(Filter):
    def __init__(self, *types: str):
        ts = set(types)
        super().__init__(fn=lambda e: (getattr(e, "chat_type", None) or "") in ts, name=f"from_chat_type({types})")


class has_caption_entities(Filter):
    def __init__(self, etype: str | None = None):
        if etype is not None:
            super().__init__(fn=lambda e: any(isinstance(x, dict) and x.get("type") == etype for x in (cast("list[dict[str, object] | None]", e.get("caption_entities") or []))), name=f"has_caption_entities({etype})")
        else:
            super().__init__(fn=lambda e: bool(e.get("caption_entities")), name="has_caption_entities")


class mime_is(Filter):
    def __init__(self, *mimes: str):
        ms = set(mimes)
        super().__init__(fn=lambda e: (_mime(e) or "") in ms, name=f"mime_is({mimes})")


class mime_prefix(Filter):
    def __init__(self, prefix: str):
        super().__init__(fn=lambda e: (_mime(e) or "").startswith(prefix), name=f"mime_prefix({prefix})")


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


class poll_answered_by(Filter):
    def __init__(self, uid: int):
        def chk(e: Obj) -> bool:
            raw: dict[str, Any] | None = getattr(e, "raw", {})
            if not isinstance(raw, dict):
                return False
            data: dict[str, int] | str | None = raw.get("data")
            d = data if isinstance(data, dict) else {}
            user: dict[str, int] | None = e.get("user")
            u = user.get("id") if isinstance(user, dict) else None
            return _same_int(u or d.get("user_id"), uid)
        super().__init__(fn=chk, name=f"poll_answered_by({uid})")


class text_lower(Filter):
    def __init__(self, s: str):
        super().__init__(fn=lambda e: str(getattr(e, "text", "") or "").lower() == s.lower(), name=f"text_lower({s})")


class has_digits(Filter):
    def __init__(self):
        super().__init__(fn=lambda e: any(c.isdigit() for c in str(getattr(e, "text", "") or "")), name="has_digits")


class only_digits(Filter):
    def __init__(self):
        def chk(e: Obj) -> bool:
            t = str(getattr(e, "text", "") or "").strip()
            return bool(t) and t.isdigit()
        super().__init__(fn=chk, name="only_digits")


class is_command(Filter):
    def __init__(self):
        def chk(e: Obj) -> bool:
            t = str(getattr(e, "text", "") or "").strip()
            return bool(t) and t[0] in "/!.#$+"
        super().__init__(fn=chk, name="is_command")


class url_contains(Filter):
    def __init__(self, s: str):
        def chk(e: Obj) -> bool:
            urls = getattr(e, "urls", None)
            if urls:
                return any(s in u for u in urls)
            raw: dict[str, Any] | None = getattr(e, "raw", {})
            ents: list[dict[str, Any]] | None = e.entities if isinstance(raw, dict) else None
            if isinstance(ents, list):
                for ent in ents:
                    if ent.get("type") in ("url", "text_link"):
                        url = ent.get("url") or ""
                        if s in url:
                            return True
            return False
        super().__init__(fn=chk, name=f"url_contains({s})")


class hashtag(Filter):
    def __init__(self, *tags: str):
        ts = {t.lstrip("#").lower() for t in tags}
        def chk(e: Obj) -> bool:
            raw: dict[str, Any] | None = getattr(e, "raw", {})
            ents: object = e.entities if isinstance(raw, dict) else None
            txt = str(getattr(e, "text", "") or "")
            if isinstance(ents, list):
                for item in cast(list[object], ents):
                    ent = cast(dict[str, Any], item) if isinstance(item, dict) else None
                    if ent is not None and ent.get("type") == "hashtag":
                        off = _event_int(ent.get("offset"))
                        ln = _event_int(ent.get("length"))
                        if off is None or ln is None or off < 0 or ln < 1:
                            continue
                        try:
                            tag = utf16_slice(txt, off, ln)[1:].lower()
                        except UnicodeError:
                            continue
                        if tag in ts:
                            return True
            return False
        super().__init__(fn=chk, name=f"hashtag({tags})")


class cmd_group(Filter):
    def __init__(self, *names: str):
        ns = {n.lower() for n in names}
        def chk(e: Obj) -> bool:
            c = getattr(e, "cmd", None)
            return c is not None and c.lower() in ns
        super().__init__(fn=chk, name=f"cmd_group({names})")


__all__ = [
    "Filter",
    "text", "command", "regex", "fullmatch", "findall", "finditer", "split",
    "contains", "contains_any", "contains_all", "startswith", "endswith",
    "text_len", "word_count", "line_count", "numeric", "json_text", "is_language",
    "has_entity", "has_url", "has_mention", "has_hashtag", "has_cashtag",
    "has_email", "has_phone", "has_bold", "has_italic", "has_code", "has_pre",
    "has_spoiler", "has_custom_emoji", "has_blockquote", "has_underline",
    "has_strikethrough", "has_text_link", "has_text_mention", "has_bank_card",
    "mentioned",
    "photo", "video", "audio", "document", "sticker", "animation", "voice",
    "video_note", "location", "contact", "venue", "dice", "game", "invoice",
    "story", "giveaway", "media", "media_group", "caption",
    "media_size", "media_duration", "media_mime", "media_width", "media_height",
    "file_name", "specific_media_group", "album_len",
    "caption_regex", "caption_contains", "caption_len",
    "private", "group", "supergroup", "channel", "chat_type", "forum",
    "chat", "any_chat", "not_chat", "topic",
    "me", "from_user", "from_any", "not_from",
    "is_bot", "is_premium", "is_verified", "is_scam", "is_fake", "is_support",
    "is_contact", "is_mutual_contact", "lang_code",
    "edited", "forwarded", "reply", "pinned",
    "has_protected_content", "has_media_spoiler", "via_bot",
    "is_topic_message", "has_markup", "has_inline_kbd", "has_reply_kbd",
    "has_web_preview", "silent", "from_offline", "effect", "noforwards",
    "views", "forwards", "reaction", "has_sender_name", "signature", "message_id",
    "new_chat_members", "left_chat_member", "new_chat_title", "new_chat_photo",
    "delete_chat_photo", "group_created", "supergroup_created", "channel_created",
    "migrate_to", "migrate_from", "pinned_msg", "connected_website",
    "proximity_alert", "video_chat_started", "video_chat_ended",
    "video_chat_scheduled", "message_auto_delete_timer",
    "successful_payment", "refunded_payment", "users_shared", "chat_shared",
    "write_access_allowed", "boost_added",
    "forum_topic_created", "forum_topic_edited", "forum_topic_closed",
    "forum_topic_reopened", "general_forum_topic_hidden", "general_forum_topic_unhidden",
    "giveaway_created", "giveaway_completed", "giveaway_winners", "service",
    "cb_data", "cb_startswith", "cb_endswith", "cb_contains", "cb_regex",
    "cb_payload", "cb_json", "cb_kvp", "cb_from", "cb_chat", "cb_msg",
    "cb_game", "cb_any",
    "poll_filter", "poll_closed", "poll_open", "poll_question", "poll_contains",
    "poll_regex", "poll_type", "poll_chat", "poll_option", "poll_any", "poll_answer",
    "member_joined", "member_left", "member_banned", "member_unbanned",
    "member_promoted", "member_demoted", "member_restricted", "member_unrestricted",
    "member_status", "member_chat", "member_user", "member_by",
    "member_self", "member_any",
    "update_type", "network", "user", "state", "state_any",
    "any_filter", "none_filter", "func",
    "all_of", "any_of", "none_of", "at_least", "at_most", "exactly", "invert",
    "if_", "unless",
    "once", "limit", "every_n", "cooldown", "throttled",
    "filter_data",
    "F",
    "has_photo",
    "has_video",
    "has_audio",
    "has_voice",
    "has_document",
    "has_sticker",
    "has_animation",
    "has_video_note",
    "has_contact",
    "has_location",
    "has_poll",
    "has_dice",
    "caption",
    "args_count",
    "args_n",
    "arg_is",
    "arg_int",
    "arg_float",
    "in_chat",
    "chat_id_range",
    "reply_to_me",
    "forwarded_from",
    "edited_recently",
    "time_window",
    "weekday",
    "random_chance",
    "silent_msg",
    "outgoing",
    "incoming",
    "from_chat_type",
    "has_caption_entities",
    "mime_is",
    "mime_prefix",
    "file_ext",
    "poll_answered_by",
    "text_lower",
    "has_digits",
    "only_digits",
    "is_command",
    "url_contains",
    "hashtag",
    "cmd_group",
]
