# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import re as _re
import importlib
from bisect import bisect_left as _bisect_left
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
    except (TypeError, ValueError):
        return "?"
    if s < 60:
        return f"{s}s"
    m, sec = divmod(s, 60)
    if m < 60:
        return f"{m}m {sec}s"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h}h {m}m"
    d, h = divmod(h, 24)
    return f"{d}d {h}h"


def chunk_text(text: str, size: int = 4096, tail: str = "\n\n") -> list[str]:
    if size <= 0:
        raise ValueError("size must be positive")
    if len(text) <= size:
        return [text] if text else []
    out: list[str] = []
    cur = text
    while cur:
        if len(cur) <= size:
            out.append(cur)
            break
        cut = cur.rfind("\n", 0, size)
        if cut < size // 2:
            cut = cur.rfind(" ", 0, size)
        if cut < size // 2:
            cut = size
        out.append(cur[:cut].rstrip())
        cur = cur[cut:].lstrip()
    return [c for c in out if c]


class Html:
    __slots__ = ()

    def b(self, s: Any) -> str:
        return f"<b>{s}</b>"

    bold = b

    def i(self, s: Any) -> str:
        return f"<i>{s}</i>"

    italic = i

    def u(self, s: Any) -> str:
        return f"<u>{s}</u>"

    underline = u

    def s(self, s: Any) -> str:
        return f"<s>{s}</s>"

    strike = s
    strikethrough = s

    def code(self, s: Any) -> str:
        return f"<code>{s}</code>"

    def pre(self, s: Any, lang: str | None = None) -> str:
        if lang:
            return f'<pre><code class="language-{lang}">{s}</code></pre>'
        return f"<pre>{s}</pre>"

    def link(self, s: Any, url: str) -> str:
        return f'<a href="{url}">{s}</a>'

    def mention(self, uid: Any, name: str) -> str:
        return f'<a href="tg://user?id={uid}">{name}</a>'

    def spoiler(self, s: Any) -> str:
        return f"<tg-spoiler>{s}</tg-spoiler>"

    def quote(self, s: Any, expandable: bool = False) -> str:
        return f'<blockquote expandable="{str(expandable).lower()}">{s}</blockquote>'

    def emoji(self, eid: Any) -> str:
        return f'<tg-emoji emoji-id="{eid}">❤</tg-emoji>'

    def join(self, *parts: Any, sep: str = " ") -> str:
        return sep.join(str(p) for p in parts if p not in (None, ""))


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
        return _esc(text)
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
    index = 0

    def render(start: int, end: int) -> str:
        nonlocal index
        out: list[str] = []
        pos = start
        while index < len(marks):
            left, right, et, ent = marks[index]
            if left >= end:
                break
            index += 1
            if left < pos or right > end or right <= left:
                continue
            out.append(_esc(text[pos:left] if encoded is None else encoded[pos * 2:left * 2].decode("utf-16-le", "surrogatepass")))
            out.append(_apply_ent(render(left, right), et, ent))
            pos = right
        out.append(_esc(text[pos:end] if encoded is None else encoded[pos * 2:end * 2].decode("utf-16-le", "surrogatepass")))
        return "".join(out)

    return render(0, limit)


def _apply_ent(frag: str, et: str, ent: dict[str, Any]) -> str:
    if et in ("bold",):
        return f"<b>{frag}</b>"
    if et in ("italic",):
        return f"<i>{frag}</i>"
    if et in ("underline",):
        return f"<u>{frag}</u>"
    if et in ("strikethrough",):
        return f"<s>{frag}</s>"
    if et in ("code",):
        return f"<code>{frag}</code>"
    if et == "pre":
        language = ent.get("language")
        if language:
            return f'<pre><code class="language-{_attr(language)}">{frag}</code></pre>'
        return f"<pre>{frag}</pre>"
    if et == "text_link":
        return f'<a href="{_attr(ent.get("url", ""))}">{frag}</a>'
    if et == "url":
        return f'<a href="{_attr(_unescape(frag))}">{frag}</a>'
    if et == "email":
        return f'<a href="mailto:{_attr(_unescape(frag))}">{frag}</a>'
    if et in ("phone", "phone_number"):
        return f'<a href="tel:{_attr(_unescape(frag))}">{frag}</a>'
    if et == "text_mention":
        user = ent.get("user") or ent.get("user_id")
        user_id = cast(dict[str, Any], user).get("id") if isinstance(user, dict) else user
        if isinstance(user_id, dict):
            user_id = cast(dict[str, Any], user_id).get("user_id")
        return f'<a href="tg://user?id={_attr(user_id)}">{frag}</a>' if user_id else frag
    if et == "custom_emoji":
        emoji_id = ent.get("custom_emoji_id") or ent.get("document_id")
        return f'<tg-emoji emoji-id="{_attr(emoji_id)}">{frag}</tg-emoji>' if emoji_id else frag
    if et == "spoiler":
        return f"<tg-spoiler>{frag}</tg-spoiler>"
    if et in ("blockquote", "expandable_blockquote"):
        expanded = " expandable" if et == "expandable_blockquote" or ent.get("collapsed") else ""
        return f"<blockquote{expanded}>{frag}</blockquote>"
    return frag


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _attr(s: Any) -> str:
    return _esc(str(s)).replace('"', "&quot;")


def json_dumps(obj: Any, indent: int | None = 2) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False, indent=indent)


def progress_bar(done: int, total: int, width: int = 10) -> str:
    if total <= 0:
        return "[" + " " * width + "]"
    filled = int(width * done / total + 0.5)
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
    return base64.b64decode(s)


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
                    del stack[i:]
                    break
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
    ext = str(path).rsplit(".", 1)[-1].lower()
    if ext == "wav":
        try:
            import wave
            with wave.open(str(path), "rb") as wf:
                rate = wf.getframerate() or 0
                if rate:
                    secs = int(round(wf.getnframes() / float(rate)))
                    if secs > 0:
                        return secs
        except Exception:
            pass
    try:
        mutagen = importlib.import_module("mutagen")
        audio = mutagen.File(str(path))
        secs = int(round(float(getattr(getattr(audio, "info", None), "length", 0) or 0)))
        if secs > 0:
            return secs
    except Exception:
        pass
    try:
        import shutil
        import subprocess
        if shutil.which("ffprobe"):
            p = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
                capture_output=True, text=True, timeout=5,
            )
            secs = int(round(float(p.stdout.strip() or 0)))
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
    "`": "messageEntityCode",
}
_MD_LINK_RE = _re.compile(r"\[([^\]]*)\]\(([^)]*)\)")
_MD_ESC_RE = _re.compile(r"([_*\[\]()~`>#\+\-=|{}.!\\])")


def md_to_entities(src: str) -> tuple[str, list[dict[str, Any]]]:
    out: list[str] = []
    ents: list[dict[str, Any]] = []
    stack: list[tuple[str, int]] = []
    i = 0
    n = len(src)
    pos = 0

    def close(mark: str) -> bool:
        k = len(stack) - 1
        while k >= 0:
            if stack[k][0] == mark:
                _, off = stack.pop(k)
                ents.append({"_": _MD2.get(mark) or _MD1[mark], "offset": off, "length": pos - off})
                return True
            k -= 1
        return False

    while i < n:
        c = src[i]
        if c == "\\" and i + 1 < n:
            out.append(src[i + 1])
            pos += 1
            i += 2
            continue
        if src.startswith("```", i):
            j = src.find("```", i + 3)
            if j == -1:
                out.append("```")
                pos += 3
                i += 3
                continue
            head = src[i + 3:j]
            if "\n" in head:
                lang, _, body = head.partition("\n")
            else:
                lang, body = "", head
            ents.append({"_": "messageEntityPre", "language": lang, "offset": pos, "length": len(body)})
            out.append(body)
            pos += len(body)
            i = j + 3
            continue
        if c == "`":
            j = i + 1
            while j < n:
                if src[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if src[j] == "`":
                    break
                j += 1
            if j < n:
                body = src[i + 1:j].replace("\\`", "`").replace("\\\\", "\\")
                ents.append({"_": "messageEntityCode", "offset": pos, "length": len(body)})
                out.append(body)
                pos += len(body)
                i = j + 1
                continue
        two = src[i:i + 2]
        if two in _MD2:
            if not close(two):
                if src.find(two, i + 2) != -1:
                    stack.append((two, pos))
                else:
                    out.append(two)
                    pos += 2
            i += 2
            continue
        if c in _MD1:
            if not close(c):
                if src.find(c, i + 1) != -1:
                    stack.append((c, pos))
                else:
                    out.append(c)
                    pos += 1
            i += 1
            continue
        if c == "[":
            m = _MD_LINK_RE.match(src, i)
            if m:
                start = pos
                g1 = m.group(1)
                out.append(g1)
                pos += len(g1)
                url = m.group(2)
                if url.startswith("tg://user?id="):
                    user_id = _markup_id(url.removeprefix("tg://user?id="), positive=True)
                    if user_id is not None and g1:
                        ents.append({"_": "inputMessageEntityMentionName", "user_id": user_id, "offset": start, "length": len(g1)})
                else:
                    ents.append({"_": "messageEntityTextUrl", "url": url, "offset": start, "length": len(g1)})
                i = m.end()
                continue
        out.append(c)
        pos += 1
        i += 1
    plain = "".join(out)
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
            elif href:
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
