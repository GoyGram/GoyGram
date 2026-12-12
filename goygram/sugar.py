# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import re as _re
import importlib
from bisect import bisect_left as _bisect_left, bisect_right as _bisect_right
from html import unescape as _unescape
from html.entities import html5 as _HTML5_ENTITIES
from collections.abc import Callable, Iterable
from functools import cache
from itertools import chain
from typing import Any, cast


def human_size(n: Any) -> str:
    try:
        v = float(n)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(v) < 1024 or unit == "TB":
            return f"{v:.1f} {unit}" if unit != "B" else f"{int(v)} B"
        v /= 1024
    return f"{v:.1f} TB"


def human_duration(seconds: Any) -> str:
    try:
        s = int(seconds)
    except (TypeError, ValueError, OverflowError):
        return "?"
    sign = "-" if s < 0 else ""
    s = abs(s)
    if s < 60:
        return f"{sign}{s}s"
    m, sec = divmod(s, 60)
    if m < 60:
        return f"{sign}{m}m {sec}s"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{sign}{h}h {m}m"
    d, h = divmod(h, 24)
    return f"{sign}{d}d {h}h"


def chunk_text(text: str, size: int = 4096, tail: str = "\n\n") -> list[str]:
    if size <= 0:
        raise ValueError("size must be positive")
    out: list[str] = []
    start = 0
    end = len(text)
    while start < end:
        stop = min(start + size, end)
        if stop < end:
            lower = start + size // 2
            split = text.rfind("\n", lower, stop)
            if split < 0:
                split = max(text.rfind(" ", lower, stop), text.rfind("\t", lower, stop))
            if split >= start:
                stop = split + 1
        out.append(text[start:stop])
        start = stop
    return out


class _HtmlMarkup(str):
    __slots__ = ()


def _html_value(value: Any) -> str:
    return value if isinstance(value, _HtmlMarkup) else _esc(str(value))


class Html:
    __slots__ = ()

    def raw(self, markup: str) -> str:
        return _HtmlMarkup(markup)

    def text(self, value: Any) -> str:
        return _HtmlMarkup(_esc(str(value)))

    escape = text

    def b(self, s: Any) -> str:
        return _HtmlMarkup(f"<b>{_html_value(s)}</b>")

    bold = b

    def i(self, s: Any) -> str:
        return _HtmlMarkup(f"<i>{_html_value(s)}</i>")

    italic = i

    def u(self, s: Any) -> str:
        return _HtmlMarkup(f"<u>{_html_value(s)}</u>")

    underline = u

    def s(self, s: Any) -> str:
        return _HtmlMarkup(f"<s>{_html_value(s)}</s>")

    strike = s
    strikethrough = s

    def code(self, s: Any) -> str:
        return _HtmlMarkup(f"<code>{_html_value(s)}</code>")

    def pre(self, s: Any, lang: str | None = None) -> str:
        body = _html_value(s)
        if lang:
            return _HtmlMarkup(f'<pre><code class="language-{_attr(lang)}">{body}</code></pre>')
        return _HtmlMarkup(f"<pre>{body}</pre>")

    def link(self, s: Any, url: str) -> str:
        return _HtmlMarkup(_link(_html_value(s), url))

    def mention(self, uid: Any, name: str) -> str:
        return _HtmlMarkup(_link(_html_value(name), f"tg://user?id={uid}"))

    def spoiler(self, s: Any) -> str:
        return _HtmlMarkup(f"<tg-spoiler>{_html_value(s)}</tg-spoiler>")

    def quote(self, s: Any, expandable: bool = False) -> str:
        expanded = " expandable" if expandable else ""
        return _HtmlMarkup(f"<blockquote{expanded}>{_html_value(s)}</blockquote>")

    def emoji(self, eid: Any) -> str:
        return _HtmlMarkup(f'<tg-emoji emoji-id="{_attr(eid)}">❤</tg-emoji>')

    def join(self, *parts: Any, sep: str = " ") -> str:
        return _HtmlMarkup(_html_value(sep).join(_html_value(p) for p in parts if p not in (None, "")))


html = Html()


def md5(s: str) -> str:
    import hashlib
    return hashlib.md5(s.encode()).hexdigest()


def now_ts() -> int:
    import time
    return int(time.time())


def plural_ru(n: int, one: str, few: str, many: str) -> str:
    n = abs(n) % 100
    if 11 <= n <= 14:
        return many
    d = n % 10
    if d == 1:
        return one
    if 2 <= d <= 4:
        return few
    return many


_TL_HTML_TYPES = {
    "messageEntityBold": "bold",
    "messageEntityItalic": "italic",
    "messageEntityUnderline": "underline",
    "messageEntityStrike": "strikethrough",
    "messageEntityCode": "code",
    "messageEntityPre": "pre",
    "messageEntityTextUrl": "text_link",
    "messageEntityUrl": "url",
    "messageEntityEmail": "email",
    "messageEntityPhone": "phone_number",
    "messageEntityMentionName": "text_mention",
    "inputMessageEntityMentionName": "text_mention",
    "messageEntitySpoiler": "spoiler",
    "messageEntityBlockquote": "blockquote",
    "messageEntityCustomEmoji": "custom_emoji",
}


def parse_entities_html(text: str, entities: list[Any] | None) -> str:
    if not entities:
        return _HtmlMarkup(_esc(text))
    encoded = None if text.isascii() else text.encode("utf-16-le", "surrogatepass")
    limit = len(text) if encoded is None else len(encoded) // 2
    marks: list[tuple[int, int, str, dict[str, Any]]] = []
    for value in entities:
        if not isinstance(value, dict):
            continue
        ent = cast(dict[str, Any], value)
        ctor = ent.get("_")
        et = ent.get("type") or (_TL_HTML_TYPES.get(ctor, "") if isinstance(ctor, str) else "")
        if not isinstance(et, str) or not et:
            continue
        off, length = ent.get("offset"), ent.get("length")
        if not isinstance(off, int) or not isinstance(length, int) or off < 0 or length <= 0:
            continue
        end = off + length
        if end > limit:
            continue
        if encoded is not None and (
            off > 0 and 0xD8 <= encoded[off * 2 - 1] <= 0xDB and 0xDC <= encoded[off * 2 + 1] <= 0xDF
            or end < limit and 0xD8 <= encoded[end * 2 - 1] <= 0xDB and 0xDC <= encoded[end * 2 + 1] <= 0xDF
        ):
            continue
        marks.append((off, end, et, ent))
    marks.sort(key=lambda m: (m[0], -m[1]))
    def fragment(start: int, end: int) -> str:
        return text[start:end] if encoded is None else encoded[start * 2:end * 2].decode("utf-16-le", "surrogatepass")

    spans: list[tuple[int, int, str, str]] = []
    link_end = -1
    shifted = False
    for left, right, et, ent in marks:
        content = fragment(left, right) if et in ("url", "email", "phone", "phone_number") else ""
        opening, closing = _ent_tags(et, ent, content)
        if not opening:
            continue
        if closing == "</a>":
            if right <= link_end:
                continue
            if left < link_end:
                left = link_end
                shifted = True
            link_end = right
        spans.append((left, right, opening, closing))
    if shifted:
        spans.sort(key=lambda span: (span[0], -span[1]))

    out: list[str] = []
    stack: list[tuple[int, str, str, int]] = []
    pos = index = 0
    while index < len(spans) or stack:
        point = min(spans[index][0] if index < len(spans) else limit,
                    stack[-1][3] if stack else limit)
        if point > pos:
            out.append(_esc(fragment(pos, point)))
            pos = point
        while stack and stack[-1][0] == point:
            out.append(stack.pop()[2])
        if stack and stack[-1][3] == point:
            reopen: list[tuple[int, str, str]] = []
            while stack and stack[-1][3] == point:
                right, opening, closing, _ = stack.pop()
                out.append(closing)
                if right > point:
                    reopen.append((right, opening, closing))
            for right, opening, closing in reversed(reopen):
                out.append(opening)
                stack.append((right, opening, closing, min(right, stack[-1][3]) if stack else right))
        while index < len(spans) and spans[index][0] == point:
            _, right, opening, closing = spans[index]
            out.append(opening)
            stack.append((right, opening, closing, min(right, stack[-1][3]) if stack else right))
            index += 1
    if pos < limit:
        out.append(_esc(fragment(pos, limit)))
    return _HtmlMarkup("".join(out))


_ENTITY_TAGS = {
    "bold": "b", "italic": "i", "underline": "u", "strikethrough": "s",
    "code": "code", "spoiler": "tg-spoiler",
}


def _ent_tags(et: str, ent: dict[str, Any], content: str) -> tuple[str, str]:
    tag = _ENTITY_TAGS.get(et)
    if tag:
        return f"<{tag}>", f"</{tag}>"
    if et == "pre":
        language = ent.get("language")
        if language:
            return f'<pre><code class="language-{_attr(language)}">', "</code></pre>"
        return "<pre>", "</pre>"
    url: object
    if et in ("text_link", "text_url"):
        url = ent.get("url")
    elif et == "url":
        url = content
    elif et == "email":
        url = f"mailto:{content}"
    elif et in ("phone", "phone_number"):
        url = f"tel:{content}"
    elif et == "text_mention":
        user = ent.get("user") or ent.get("user_id")
        user_id = cast(dict[str, Any], user).get("id") if isinstance(user, dict) else user
        if isinstance(user_id, dict):
            user_id = cast(dict[str, Any], user_id).get("user_id")
        url = f"tg://user?id={user_id}" if user_id else None
    elif et == "custom_emoji":
        emoji_id = ent.get("custom_emoji_id") or ent.get("document_id")
        return (f'<tg-emoji emoji-id="{_attr(emoji_id)}">', "</tg-emoji>") if emoji_id else ("", "")
    elif et in ("blockquote", "expandable_blockquote"):
        expanded = " expandable" if et == "expandable_blockquote" or ent.get("collapsed") else ""
        return f"<blockquote{expanded}>", "</blockquote>"
    else:
        return "", ""
    return (f'<a href="{_attr(url)}">', "</a>") if _safe_href(url) else ("", "")


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _attr(s: Any) -> str:
    return _esc(str(s)).replace('"', "&quot;")


_HREF_CONTROL = _re.compile(r"[\x00-\x1f\x7f]")
_HREF_SCHEME = _re.compile(r"^([^/?#]*?):")
_HREF_ALLOWED = frozenset(("http", "https", "tg", "mailto", "tel"))


def _safe_href(url: object) -> bool:
    if not isinstance(url, str) or not url or url[0].isspace() or _HREF_CONTROL.search(url):
        return False
    scheme = _HREF_SCHEME.match(url)
    return scheme is None or scheme.group(1).lower() in _HREF_ALLOWED


def _link(label: str, url: object) -> str:
    return f'<a href="{_attr(url)}">{label}</a>' if _safe_href(url) else label


def json_dumps(obj: Any, indent: int | None = 2) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False, indent=indent)


def progress_bar(done: int, total: int, width: int = 10) -> str:
    width = max(0, width)
    if total <= 0:
        return "[" + " " * width + "]"
    done = max(0, min(done, total))
    filled = int((2 * width * done + total) // (2 * total))
    return "[" + "#" * filled + " " * (width - filled) + "]"


def code_block(s: Any, lang: str = "") -> str:
    return f"```{lang}\n{s}\n```"


def b64e(s: str | bytes) -> str:
    import base64
    if isinstance(s, str):
        s = s.encode()
    return base64.b64encode(s).decode()


def b64d(s: str) -> bytes:
    import base64
    data = b"".join(s.encode("ascii").split())
    if b"=" not in data:
        data += b"=" * (-len(data) % 4)
    return base64.b64decode(data, validate=True)


def rand_id() -> int:
    import secrets
    return secrets.randbits(63)


def len_s(s: Any) -> int:
    return len(str(s)) if s is not None else 0


def extract_sent_message(result: Any) -> dict[str, Any] | None:
    if result is None:
        return None
    if not isinstance(result, dict):
        obj_id = getattr(result, "message_id", None) or getattr(result, "id", None)
        if obj_id is not None:
            return {"id": obj_id, "message_id": obj_id}
        return None
    result = cast(dict[str, Any], result)
    inner = result.get("result") if isinstance(result.get("result"), dict) else result
    if not isinstance(inner, dict):
        return None
    inner = cast(dict[str, Any], inner)
    updates: list[object] = inner.get("updates") or []
    for upd in updates:
        msg = cast(dict[str, object], upd).get("message") if isinstance(upd, dict) else None
        if isinstance(msg, dict):
            msg = cast(dict[str, Any], msg)
            if msg.get("id") is not None:
                return msg
    if inner.get("_") == "updateShortSentMessage":
        return dict(inner)
    if inner.get("id") is not None or inner.get("message_id") is not None:
        return inner
    if result.get("id") is not None:
        return result
    return None


_TAG_RE = _re.compile(r"""</?([A-Za-z][\w-]*)(?=[\s/>])((?:[^<>"']++|"[^"]*"|'[^']*')*+)>""")
_ATTR_RE = _re.compile(r"""([^\s=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|(\S+)))?""")
_VOID = frozenset(("br", "input", "img"))
_NON_BMP = _re.compile("[\U00010000-\U0010FFFF]")


def _u16n(s: str) -> int:
    return len(s) if s.isascii() else len(s.encode("utf-16-le", "surrogatepass")) // 2


def _utf16_fix(plain: str, ents: list[dict[str, Any]]) -> None:
    if not ents or plain.isascii():
        return
    if len(ents) <= 2:
        for entity in ents:
            start = entity["offset"]
            end = start + entity["length"]
            entity["offset"] = _u16n(plain[:start]) if start else 0
            entity["length"] = _u16n(plain[start:end])
        return
    n = len(plain)
    extra = _u16n(plain) - n
    if not extra:
        return
    if extra * 16 < n:
        astral = [match.start() for match in _NON_BMP.finditer(plain)]
        for entity in ents:
            start = entity["offset"]
            end = start + entity["length"]
            before = _bisect_left(astral, start)
            entity["offset"] += before
            entity["length"] += _bisect_left(astral, end, before) - before
        return
    try:
        from goygram.ext import utf16_fix_entities
        utf16_fix_entities(plain, ents)
        return
    except (ImportError, UnicodeEncodeError):
        pass
    m = [0] * (n + 1)
    u = 0
    i = 0
    while i < n:
        m[i] = u
        u += 1 + (ord(plain[i]) > 0xFFFF)
        i += 1
    m[n] = u
    for e in ents:
        o = e["offset"]
        ln = e["length"]
        e["offset"] = m[o]
        e["length"] = m[o + ln] - m[o]


def split_html_text(text: str, limit: int = 4096) -> list[str]:
    if limit < 256:
        raise ValueError("limit must be at least 256")
    parts: list[str] = []
    stack: list[tuple[str, str]] = []
    current: list[str] = []
    size = 0

    def flush() -> None:
        nonlocal current, size
        trailing = 0
        while trailing < min(len(stack), len(current)) and current[-trailing - 1] == stack[-trailing - 1][1]:
            trailing += 1
        active = stack[:-trailing] if trailing else stack
        content = current[:-trailing] if trailing else current
        parts.append("".join(content) + "".join(f"</{name}>" for name, _ in reversed(active)))
        current = [tag for _, tag in stack]
        size = 0

    def append_text(chunk: str) -> None:
        nonlocal size
        chunk = _unescape(chunk)
        if not chunk:
            return
        width = _u16n(chunk)
        if size + width <= limit:
            current.append(_esc(chunk))
            size += width
            return
        if width == len(chunk):
            start = 0
            while start < len(chunk):
                if size == limit:
                    flush()
                end = min(len(chunk), start + limit - size)
                current.append(_esc(chunk[start:end]))
                size += end - start
                start = end
            return
        start = 0
        for end, char in enumerate(chunk):
            width = 1 + (ord(char) > 0xFFFF)
            if size + width > limit:
                if start < end:
                    current.append(_esc(chunk[start:end]))
                flush()
                start = end
            size += width
        current.append(_esc(chunk[start:]))

    last = 0
    for match in _TAG_RE.finditer(text):
        append_text(text[last:match.start()])
        token = match.group()
        name = match.group(1).lower()
        last = match.end()
        if name == "br" and not token.startswith("</"):
            if size == limit:
                flush()
            size += 1
        elif token.startswith("</"):
            for i in range(len(stack) - 1, -1, -1):
                if stack[i][0] == name:
                    current.extend(f"</{nested}>" for nested, _ in reversed(stack[i + 1:]))
                    del stack[i:]
                    current.append(token)
                    break
            continue
        elif name not in _VOID and not token.endswith("/>"):
            stack.append((name, token))
        current.append(token)
    append_text(text[last:])
    if current:
        parts.append("".join(current) + "".join(f"</{name}>" for name, _ in reversed(stack)))
    return parts or [""]


_ENT_MAP = {
    "b": "messageEntityBold",
    "strong": "messageEntityBold",
    "i": "messageEntityItalic",
    "em": "messageEntityItalic",
    "u": "messageEntityUnderline",
    "ins": "messageEntityUnderline",
    "s": "messageEntityStrike",
    "del": "messageEntityStrike",
    "strike": "messageEntityStrike",
    "code": "messageEntityCode",
    "pre": "messageEntityPre",
    "spoiler": "messageEntitySpoiler",
    "tg-spoiler": "messageEntitySpoiler",
    "blockquote": "messageEntityBlockquote",
    "quote": "messageEntityBlockquote",
}


def media_duration(path: str) -> int | None:
    from pathlib import Path

    try:
        local = Path(path).resolve(strict=True)
        if not local.is_file():
            return None
    except (OSError, ValueError, RuntimeError):
        return None
    path = str(local)
    ext = local.suffix.lower()
    if ext == ".wav":
        try:
            import wave
            with wave.open(path, "rb") as wf:
                rate = wf.getframerate() or 0
                if rate:
                    secs = int(round(wf.getnframes() / float(rate)))
                    if secs > 0:
                        return secs
        except Exception:
            pass
    try:
        mutagen = importlib.import_module("mutagen")
        audio = mutagen.File(path)
        secs = int(round(float(getattr(getattr(audio, "info", None), "length", 0) or 0)))
        if secs > 0:
            return secs
    except Exception:
        pass
    try:
        import shutil
        import subprocess
        ffprobe = shutil.which("ffprobe")
        if ffprobe:
            result = subprocess.run(
                [ffprobe, "-v", "error", "-protocol_whitelist", "file", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", "-i", path],
                capture_output=True, text=True, timeout=5,
            )
            if result.returncode == 0:
                secs = int(round(float(result.stdout.strip() or 0)))
                if secs > 0:
                    return secs
    except Exception:
        pass
    return None


_MD2 = {
    "__": "messageEntityUnderline",
    "||": "messageEntitySpoiler",
    "~~": "messageEntityStrike",
}
_MD1 = {
    "*": "messageEntityBold",
    "_": "messageEntityItalic",
}
_MD_ESC_RE = _re.compile(r"([_*\[\]()~`>#\+\-=|{}.!\\])")
_MD_SCAN = _re.compile(r"[\\`*_\[|~]")
_MD_SIMPLE_LINK = _re.compile(r"\[([^\[\]\\]*)\]\(([^()\[\]\\]*)\)")
_MD_LINK_SCAN = _re.compile(r"\\[\s\S]|[\]()]")
_MD_UNESCAPE = _re.compile(r"\\([\s\S])")
_MD_DEST_UNESCAPE = _re.compile(r"\\([()\\])")
_MD_INLINE_CLOSE = _re.compile(r"\\[\s\S]|`")
_MD_FENCE_CLOSE = _re.compile(r"\\[\s\S]|```")


def _md_link_ends(src: str) -> tuple[list[int], dict[int, int]]:
    right_brackets: list[int] = []
    parens: list[int] = []
    destinations: dict[int, int] = {}
    for match in _MD_LINK_SCAN.finditer(src):
        token = match.group()
        if token == "]":
            right_brackets.append(match.start())
        elif token == "(":
            parens.append(match.start())
        elif token == ")" and parens:
            destinations[parens.pop()] = match.start()
    return right_brackets, destinations


def md_to_entities(src: str) -> tuple[str, list[dict[str, Any]]]:
    hit = _MD_SCAN.search(src)
    if hit is None:
        return src, []
    out: list[str] = []
    ents: list[dict[str, Any]] = []
    pending: dict[str, tuple[int, int]] = {}
    removed: list[tuple[int, int]] = []
    brackets: list[int] | None = None
    destinations: dict[int, int] = {}
    links = "[" in src and "](" in src
    i = pos = 0
    n = len(src)

    while hit is not None:
        begin = hit.start()
        if begin > i:
            out.append(src[i:begin])
            pos += begin - i
            i = begin
        c = src[i]
        if c == "\\" and i + 1 < n:
            out.append(src[i + 1])
            pos += 1
            i += 2
        elif c == "`":
            fence = src.startswith("```", i)
            token = "```" if fence else "`"
            opening_end = i + len(token)
            closer = _MD_FENCE_CLOSE if fence else _MD_INLINE_CLOSE
            close = next((m for m in closer.finditer(src, opening_end) if m.group() == token), None)
            if close is None:
                out.append(token)
                pos += len(token)
                i = opening_end
            else:
                body = src[opening_end:close.start()]
                if fence:
                    lang, _, body = body.partition("\n") if "\n" in body else ("", "", body)
                    ents.append({"_": "messageEntityPre", "language": lang, "offset": pos, "length": len(body)})
                else:
                    body = body.replace("\\`", "`").replace("\\\\", "\\")
                    ents.append({"_": "messageEntityCode", "offset": pos, "length": len(body)})
                out.append(body)
                pos += len(body)
                i = close.end()
        else:
            two = src[i:i + 2]
            mark = two if two in _MD2 else c
            kind = _MD2.get(mark) or _MD1.get(mark)
            if kind is not None:
                previous = pending.pop(mark, None)
                if previous is None:
                    pending[mark] = (len(out), pos)
                    out.append(mark)
                    pos += len(mark)
                else:
                    out_index, opening = previous
                    out[out_index] = ""
                    removed.append((opening, len(mark)))
                    start = opening + len(mark)
                    ents.append({"_": kind, "offset": start, "length": pos - start})
                i += len(mark)
            elif c == "[" and links:
                simple = _MD_SIMPLE_LINK.match(src, i)
                if simple is not None:
                    label, url = simple.groups()
                    end = simple.end() - 1
                else:
                    if brackets is None:
                        brackets, destinations = _md_link_ends(src)
                    bracket_index = _bisect_right(brackets, i)
                    bracket = brackets[bracket_index] if bracket_index < len(brackets) else -1
                    end = destinations.get(bracket + 1) if bracket != -1 else None
                    label = _MD_UNESCAPE.sub(r"\1", src[i + 1:bracket]) if end is not None else ""
                    url = _MD_DEST_UNESCAPE.sub(r"\1", src[bracket + 2:end]) if end is not None else ""
                if end is not None:
                    out.append(label)
                    if url.startswith("tg://user?id="):
                        user_id = _markup_id(url.removeprefix("tg://user?id="), positive=True)
                        if user_id is not None and label:
                            ents.append({"_": "inputMessageEntityMentionName", "user_id": user_id, "offset": pos, "length": len(label)})
                    elif label and _safe_href(url):
                        ents.append({"_": "messageEntityTextUrl", "url": url, "offset": pos, "length": len(label)})
                    pos += len(label)
                    i = end + 1
                else:
                    out.append(c)
                    pos += 1
                    i += 1
            else:
                out.append(c)
                pos += 1
                i += 1
        hit = _MD_SCAN.search(src, i)
    out.append(src[i:])
    plain = "".join(out)
    if removed:
        removed.sort()
        starts: list[int] = []
        widths = [0]
        for start, width in removed:
            starts.append(start)
            widths.append(widths[-1] + width)
        for entity in ents:
            start = entity["offset"]
            end = start + entity["length"]
            left = start - widths[_bisect_left(starts, start)]
            right = end - widths[_bisect_left(starts, end)]
            entity["offset"] = left
            entity["length"] = right - left
    return plain, _finish_entities(plain, ents)


def md_escape(text: str) -> str:
    return _MD_ESC_RE.sub(r"\\\1", text)


_ATTR_ENTITY = _re.compile(r"&(?:#[xX][0-9a-fA-F]+|#[0-9]+|[A-Za-z][A-Za-z0-9]+);")


def _unescape_attr_match(match: _re.Match[str]) -> str:
    reference = match.group()
    value = _HTML5_ENTITIES.get(reference[1:])
    return value if value is not None else _unescape(reference)


def _named_attr(raw: str, name: str, default: str = "") -> str:
    if not raw:
        return default
    value = default
    for match in _ATTR_RE.finditer(raw):
        if match.group(1).lower() == name:
            value = match.group(2) or match.group(3) or match.group(4) or ""
    return _ATTR_ENTITY.sub(_unescape_attr_match, value) if "&" in value else value


def _markup_id(raw: str, *, positive: bool = False) -> int | None:
    try:
        value = int(raw)
    except ValueError:
        return None
    if value and -(1 << 63) <= value < 1 << 63 and (not positive or value > 0):
        return value
    return None


def _finish_entities(plain: str, entities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for entity in entities:
        start = entity["offset"]
        end = start + entity["length"]
        while end > start and plain[end - 1].isspace():
            end -= 1
        if end > start:
            entity["length"] = end - start
            kept.append(entity)
    _utf16_fix(plain, kept)
    return kept


_HtmlToken = tuple[str, str, str, bool, bool]
_HtmlLexer = Callable[[str], tuple[list[_HtmlToken], str] | None]


@cache
def _native_html_lexer() -> _HtmlLexer | None:
    try:
        from goygram.ext import html_lex
    except ImportError:
        return None
    return html_lex


def _python_html_tokens(text: str) -> Iterable[_HtmlToken]:
    last = 0
    for match in _TAG_RE.finditer(text):
        start, end = match.span()
        yield (text[last:start], match.group(1).lower(), match.group(2),
               text[start + 1] == "/", text[end - 2] == "/")
        last = end
    yield text[last:], "", "", False, False


def _html_tokens(text: str) -> Iterable[_HtmlToken]:
    lexer = _native_html_lexer() if len(text) <= 65_536 else None
    if lexer is not None:
        try:
            result = lexer(text)
        except UnicodeEncodeError:
            result = None
        if result is not None:
            tokens, tail = result
            return chain(tokens, ((tail, "", "", False, False),))
    return _python_html_tokens(text)


@cache
def _native_html_parser() -> Callable[[str, dict[str, str]], tuple[str, list[dict[str, Any]]] | None] | None:
    try:
        from goygram.ext import html_parse_entities
    except ImportError:
        return None
    return html_parse_entities


def html_to_entities(html_src: str) -> tuple[str, list[dict[str, Any]]]:
    if "<" not in html_src:
        return _unescape(html_src), []
    if len(html_src) <= 65_536:
        parser = _native_html_parser()
        if parser is not None:
            try:
                parsed = parser(html_src, _HTML5_ENTITIES)
            except UnicodeEncodeError:
                parsed = None
            if parsed is not None:
                if "<a" in html_src or "<A" in html_src:
                    plain, entities = parsed
                    return plain, [ent for ent in entities if ent.get("_") != "messageEntityTextUrl" or _safe_href(ent.get("url"))]
                return parsed
    return _python_html_to_entities(html_src)


def _python_html_to_entities(html_src: str) -> tuple[str, list[dict[str, Any]]]:
    out: list[str] = []
    ents: list[dict[str, Any]] = []
    stack: list[tuple[str, int, dict[str, Any]]] = []
    pos = 0
    content_end = 0
    pre: dict[str, Any] | None = None

    def close_last() -> None:
        nonlocal pre
        _, off, ent = stack.pop()
        if ent is pre:
            pre = None
        if ent and content_end > off:
            ent["offset"] = off
            ent["length"] = content_end - off
            ents.append(ent)

    for raw_text, tag, raw_attrs, closing, self_closing in _html_tokens(html_src):
        chunk = _unescape(raw_text)
        if chunk:
            out.append(chunk)
            visible = len(chunk.rstrip())
            if visible:
                content_end = pos + visible
            pos += len(chunk)
        if not tag:
            break
        if closing:
            if stack and stack[-1][0] == tag:
                close_last()
                continue
            for index in range(len(stack) - 2, -1, -1):
                if stack[index][0] == tag:
                    while len(stack) > index:
                        close_last()
                    break
            continue
        if tag == "br":
            out.append("\n")
            pos += 1
            continue
        if self_closing:
            continue
        if pre is not None:
            if tag == "code":
                language = _named_attr(raw_attrs, "class")
                if language.startswith("language-"):
                    pre["language"] = language[9:]
            continue
        ent: dict[str, Any] = {}
        if tag == "a":
            href = _named_attr(raw_attrs, "href")
            if href.startswith("tg://user?id="):
                value = _markup_id(href.removeprefix("tg://user?id="), positive=True)
                if value is not None:
                    ent = {"_": "inputMessageEntityMentionName", "user_id": value}
            elif href.startswith("tg://emoji?id="):
                value = _markup_id(href.removeprefix("tg://emoji?id="))
                if value is not None:
                    ent = {"_": "messageEntityCustomEmoji", "document_id": value}
            elif _safe_href(href):
                ent = {"_": "messageEntityTextUrl", "url": href}
        elif tag == "tg-emoji":
            value = _markup_id(_named_attr(raw_attrs, "emoji-id"))
            if value is not None:
                ent = {"_": "messageEntityCustomEmoji", "document_id": value}
        elif tag == "span" and "tg-spoiler" in _named_attr(raw_attrs, "class").split():
            ent = {"_": "messageEntitySpoiler"}
        elif tag in _ENT_MAP:
            ent = {"_": _ENT_MAP[tag]}
            if tag == "pre":
                language = _named_attr(raw_attrs, "class")
                ent["language"] = language[9:] if language.startswith("language-") else ""
                pre = ent
            elif tag == "blockquote" and _named_attr(raw_attrs, "expandable", "false").lower() != "false":
                ent["collapsed"] = True
        else:
            continue
        stack.append((tag, pos, ent))
    while stack:
        close_last()
    plain = "".join(out)
    _utf16_fix(plain, ents)
    return plain, ents


__all__ = [
    "Html", "html", "human_size", "human_duration", "chunk_text",
    "parse_entities_html", "json_dumps", "progress_bar", "code_block",
    "b64e", "b64d", "rand_id", "len_s", "md5", "now_ts", "plural_ru",
    "html_to_entities", "extract_sent_message", "split_html_text",
    "md_to_entities", "md_escape",
]
