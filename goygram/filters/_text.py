# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import json as _json
import re as _re
from collections.abc import Callable
from importlib import import_module
from typing import Any, Protocol, cast

from goygram.types.obj import Obj
from goygram.utils import utf16_slice

from ._core import Filter
from ._event import event_has_entity, event_int, same_event_int


class _LanguageProbability(Protocol):
    lang: str
    prob: float


text = Filter(lambda e: bool(getattr(e, "text", None)), name="text")


class command(Filter):
    def __init__(
        self,
        *cmds: str,
        prefixes: tuple[str, ...] = ("/", "!"),
        ignore_case: bool = True,
        sep: str = " ",
    ):
        self._cmds = {c.lower() if ignore_case else c for c in cmds}
        self._pfx = prefixes
        self._ic = ignore_case
        self._sep = sep
        super().__init__(fn=self._matches_event, name=f"command({','.join(cmds)})")

    def _matches_event(self, e: Obj) -> bool:
        txt = (getattr(e, "text", "") or "").strip()
        if not txt:
            return False
        body = txt
        matched_pfx = ""
        for p in sorted(self._pfx, key=lambda x: -len(x)):
            if body.startswith(p):
                matched_pfx = p
                body = body[len(p) :]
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
        super().__init__(fn=self._matches_event, name=f"regex({pattern!r})")

    def _matches_event(self, e: Obj) -> bool:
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
        super().__init__(fn=self._matches_event, name=f"fullmatch({pattern!r})")

    def _matches_event(self, e: Obj) -> bool:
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
        super().__init__(fn=self._matches_event, name=f"findall({pattern!r})")

    def _matches_event(self, e: Obj) -> bool:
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
        super().__init__(fn=self._matches_event, name=f"finditer({pattern!r})")

    def _matches_event(self, e: Obj) -> bool:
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
        super().__init__(fn=self._matches_event, name=f"split({pattern!r})")

    def _matches_event(self, e: Obj) -> bool:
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
        super().__init__(fn=self._matches_event, name=f"contains({substring!r})")

    def _matches_event(self, e: Obj) -> bool:
        txt = getattr(e, "text", None) or ""
        return self._s in (txt.lower() if self._ic else txt)


class contains_any(Filter):
    def __init__(self, *substrings: str, ignore_case: bool = True):
        self._ss = tuple(s.lower() if ignore_case else s for s in substrings)
        self._ic = ignore_case
        super().__init__(fn=self._matches_event, name=f"contains_any({substrings})")

    def _matches_event(self, e: Obj) -> bool:
        txt = getattr(e, "text", None) or ""
        t = txt.lower() if self._ic else txt
        return any(s in t for s in self._ss)


class contains_all(Filter):
    def __init__(self, *substrings: str, ignore_case: bool = True):
        self._ss = tuple(s.lower() if ignore_case else s for s in substrings)
        self._ic = ignore_case
        super().__init__(fn=self._matches_event, name=f"contains_all({substrings})")

    def _matches_event(self, e: Obj) -> bool:
        txt = getattr(e, "text", None) or ""
        t = txt.lower() if self._ic else txt
        return all(s in t for s in self._ss)


class startswith(Filter):
    def __init__(self, prefix: str, ignore_case: bool = False):
        self._p = prefix.lower() if ignore_case else prefix
        self._ic = ignore_case
        super().__init__(fn=self._matches_event, name=f"startswith({prefix!r})")

    def _matches_event(self, e: Obj) -> bool:
        txt = getattr(e, "text", None) or ""
        return (txt.lower() if self._ic else txt).startswith(self._p)


class endswith(Filter):
    def __init__(self, suffix: str, ignore_case: bool = False):
        self._s = suffix.lower() if ignore_case else suffix
        self._ic = ignore_case
        super().__init__(fn=self._matches_event, name=f"endswith({suffix!r})")

    def _matches_event(self, e: Obj) -> bool:
        txt = getattr(e, "text", None) or ""
        return (txt.lower() if self._ic else txt).endswith(self._s)


class text_len(Filter):
    def __init__(self, min_len: int | None = None, max_len: int | None = None):
        self._mn = min_len
        self._mx = max_len
        super().__init__(fn=self._matches_event, name=f"text_len({min_len},{max_len})")

    def _matches_event(self, e: Obj) -> bool:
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
        super().__init__(fn=self._matches_event, name=f"word_count({min_w},{max_w})")

    def _matches_event(self, e: Obj) -> bool:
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
        super().__init__(fn=self._matches_event, name=f"line_count({min_l},{max_l})")

    def _matches_event(self, e: Obj) -> bool:
        n = (getattr(e, "text", None) or "").count("\n") + 1
        if self._mn is not None and n < self._mn:
            return False
        if self._mx is not None and n > self._mx:
            return False
        return True


numeric = Filter(
    lambda e: (getattr(e, "text", None) or "").strip().lstrip("-").replace(".", "", 1).isdigit(),
    name="numeric",
)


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
        super().__init__(fn=self._matches_event, name=f"is_language({lang})")

    def _matches_event(self, e: Obj) -> bool:
        txt = getattr(e, "text", None) or ""
        if len(txt) < 4:
            return False
        try:
            detect_langs = cast(
                Callable[[str], list[_LanguageProbability]],
                getattr(import_module("langdetect"), "detect_langs"),
            )
            for r in detect_langs(txt):
                if r.lang == self._lang and r.prob >= self._conf:
                    return True
        except Exception:
            pass
        return False


class has_entity(Filter):
    def __init__(self, entity_type: str):
        self._et = entity_type
        super().__init__(
            fn=lambda e: event_has_entity(e, entity_type),
            name=f"has_entity({entity_type})",
        )


has_url = Filter(lambda e: event_has_entity(e, "url"), name="has_url")


has_mention = Filter(lambda e: event_has_entity(e, "mention"), name="has_mention")


has_hashtag = Filter(lambda e: event_has_entity(e, "hashtag"), name="has_hashtag")


has_cashtag = Filter(lambda e: event_has_entity(e, "cashtag"), name="has_cashtag")


has_email = Filter(lambda e: event_has_entity(e, "email"), name="has_email")


has_phone = Filter(lambda e: event_has_entity(e, "phone"), name="has_phone")


has_bold = Filter(lambda e: event_has_entity(e, "bold"), name="has_bold")


has_italic = Filter(lambda e: event_has_entity(e, "italic"), name="has_italic")


has_code = Filter(lambda e: event_has_entity(e, "code"), name="has_code")


has_pre = Filter(lambda e: event_has_entity(e, "pre"), name="has_pre")


has_spoiler = Filter(lambda e: event_has_entity(e, "spoiler"), name="has_spoiler")


has_custom_emoji = Filter(lambda e: event_has_entity(e, "custom_emoji"), name="has_custom_emoji")


has_blockquote = Filter(lambda e: event_has_entity(e, "blockquote"), name="has_blockquote")


has_underline = Filter(lambda e: event_has_entity(e, "underline"), name="has_underline")


has_strikethrough = Filter(lambda e: event_has_entity(e, "strikethrough"), name="has_strikethrough")


has_text_link = Filter(lambda e: event_has_entity(e, "text_link"), name="has_text_link")


has_text_mention = Filter(lambda e: event_has_entity(e, "text_mention"), name="has_text_mention")


has_bank_card = Filter(lambda e: event_has_entity(e, "bank_card"), name="has_bank_card")


class _mentioned(Filter):
    def __init__(self, user_id: int | None = None):
        self._uid = user_id
        super().__init__(fn=self._matches_event, name=f"mentioned({user_id})" if user_id else "mentioned")

    def _matches_event(self, e: Obj) -> bool:
        raw: dict[str, Any] | None = getattr(e, "raw", None)
        if not isinstance(raw, dict):
            return False
        for src in ("entities", "caption_entities"):
            lst: list[dict[str, Any] | None] | None = e.get(src)
            if isinstance(lst, list):
                for ent in lst:
                    if not isinstance(ent, dict):
                        continue
                    if self._matches_entity(e, ent):
                        return True
        return False

    def _matches_entity(self, e: Obj, ent: dict[str, Any]) -> bool:
        if ent.get("type") == "text_mention" or "textMention" in str(ent.get("_", "")):
            if self._uid is None:
                return True
            user: dict[str, Any] | None = ent.get("user")
            uid = ent.get("user_id") or (user.get("id") if isinstance(user, dict) else None)
            if same_event_int(uid, self._uid):
                return True
        if not (ent.get("type") == "mention" or "Mention" in str(ent.get("_", ""))) or self._uid is not None:
            return False
        txt = getattr(e, "text", "") or ""
        try:
            offset = int(ent.get("offset", 0))
            length = int(ent.get("length", 0))
            return utf16_slice(txt, offset, length).startswith("@")
        except Exception:
            return False


mentioned = _mentioned()


class args_count(Filter):
    def __init__(self, n: int):
        super().__init__(
            fn=lambda e: len([a for a in str(getattr(e, "args", "") or "").split() if a]) == n,
            name=f"args_count({n})",
        )


class args_n(Filter):
    def __init__(self, n: int):
        super().__init__(
            fn=lambda e: len([a for a in str(getattr(e, "args", "") or "").split() if a]) >= n,
            name=f"args_n({n})",
        )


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


class text_lower(Filter):
    def __init__(self, s: str):
        super().__init__(
            fn=lambda e: str(getattr(e, "text", "") or "").lower() == s.lower(),
            name=f"text_lower({s})",
        )


class has_digits(Filter):
    def __init__(self):
        super().__init__(
            fn=lambda e: any(c.isdigit() for c in str(getattr(e, "text", "") or "")),
            name="has_digits",
        )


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
                        off = event_int(ent.get("offset"))
                        ln = event_int(ent.get("length"))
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
