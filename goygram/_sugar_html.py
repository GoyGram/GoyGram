from __future__ import annotations

from collections.abc import Callable, Iterable
from functools import cache
from html import unescape as _unescape
from html.entities import html5 as _HTML5_ENTITIES
from itertools import chain
import re as _re
from typing import Any, cast

from ._sugar_formatting import u16_length, fix_utf16_entities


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
            off > 0
            and 0xD8 <= encoded[off * 2 - 1] <= 0xDB
            and 0xDC <= encoded[off * 2 + 1] <= 0xDF
            or end < limit
            and 0xD8 <= encoded[end * 2 - 1] <= 0xDB
            and 0xDC <= encoded[end * 2 + 1] <= 0xDF
        ):
            continue
        marks.append((off, end, et, ent))
    marks.sort(key=lambda m: (m[0], -m[1]))

    def fragment(start: int, end: int) -> str:
        return text[start:end] if encoded is None else encoded[start * 2 : end * 2].decode("utf-16-le", "surrogatepass")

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
        point = min(spans[index][0] if index < len(spans) else limit, stack[-1][3] if stack else limit)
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
    "bold": "b",
    "italic": "i",
    "underline": "u",
    "strikethrough": "s",
    "code": "code",
    "spoiler": "tg-spoiler",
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
    return (f'<a href="{_attr(url)}">', "</a>") if is_safe_href(url) else ("", "")


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _attr(s: Any) -> str:
    return _esc(str(s)).replace('"', "&quot;")


_HREF_CONTROL = _re.compile(r"[\x00-\x1f\x7f]")


_HREF_SCHEME = _re.compile(r"^([^/?#]*?):")


_HREF_ALLOWED = frozenset(("http", "https", "tg", "mailto", "tel"))


def is_safe_href(url: object) -> bool:
    if not isinstance(url, str) or not url or url[0].isspace() or _HREF_CONTROL.search(url):
        return False
    scheme = _HREF_SCHEME.match(url)
    return scheme is None or scheme.group(1).lower() in _HREF_ALLOWED


def _link(label: str, url: object) -> str:
    return f'<a href="{_attr(url)}">{label}</a>' if is_safe_href(url) else label


_TAG_RE = _re.compile(r"""</?([A-Za-z][\w-]*)(?=[\s/>])((?:[^<>"']++|"[^"]*"|'[^']*')*+)>""")


_ATTR_RE = _re.compile(r"""([^\s=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|(\S+)))?""")


_VOID = frozenset(("br", "input", "img"))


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
        width = u16_length(chunk)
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
        append_text(text[last : match.start()])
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
                    current.extend(f"</{nested}>" for nested, _ in reversed(stack[i + 1 :]))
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


def markup_id(raw: str, *, positive: bool = False) -> int | None:
    try:
        value = int(raw)
    except ValueError:
        return None
    if value and -(1 << 63) <= value < 1 << 63 and (not positive or value > 0):
        return value
    return None


_HtmlToken = tuple[str, str, str, bool, bool]


_HtmlLexer = Callable[[str], tuple[list[_HtmlToken], str] | None]


@cache
def native_html_lexer() -> _HtmlLexer | None:
    try:
        from goygram.ext import html_lex
    except ImportError:
        return None
    return html_lex


def _python_html_tokens(text: str) -> Iterable[_HtmlToken]:
    last = 0
    for match in _TAG_RE.finditer(text):
        start, end = match.span()
        yield (text[last:start], match.group(1).lower(), match.group(2), text[start + 1] == "/", text[end - 2] == "/")
        last = end
    yield text[last:], "", "", False, False


def _html_tokens(text: str) -> Iterable[_HtmlToken]:
    lexer = native_html_lexer() if len(text) <= 65_536 else None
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
def native_html_parser() -> Callable[[str, dict[str, str]], tuple[str, list[dict[str, Any]]] | None] | None:
    try:
        from goygram.ext import html_parse_entities
    except ImportError:
        return None
    return html_parse_entities


def python_html_to_entities(html_src: str) -> tuple[str, list[dict[str, Any]]]:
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
                value = markup_id(href.removeprefix("tg://user?id="), positive=True)
                if value is not None:
                    ent = {"_": "inputMessageEntityMentionName", "user_id": value}
            elif href.startswith("tg://emoji?id="):
                value = markup_id(href.removeprefix("tg://emoji?id="))
                if value is not None:
                    ent = {"_": "messageEntityCustomEmoji", "document_id": value}
            elif is_safe_href(href):
                ent = {"_": "messageEntityTextUrl", "url": href}
        elif tag == "tg-emoji":
            value = markup_id(_named_attr(raw_attrs, "emoji-id"))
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
    fix_utf16_entities(plain, ents)
    return plain, ents
