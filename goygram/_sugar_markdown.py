from __future__ import annotations

from bisect import bisect_left as _bisect_left, bisect_right as _bisect_right
import re as _re
from typing import Any

from ._sugar_formatting import finish_entities
from ._sugar_html import is_safe_href


def _positive_user_id(raw: str) -> int | None:
    try:
        value = int(raw)
    except ValueError:
        return None
    if 0 < value < 1 << 63:
        return value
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
                body = src[opening_end : close.start()]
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
            two = src[i : i + 2]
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
                    label = _MD_UNESCAPE.sub(r"\1", src[i + 1 : bracket]) if end is not None else ""
                    url = _MD_DEST_UNESCAPE.sub(r"\1", src[bracket + 2 : end]) if end is not None else ""
                if end is not None:
                    out.append(label)
                    if url.startswith("tg://user?id="):
                        user_id = _positive_user_id(url.removeprefix("tg://user?id="))
                        if user_id is not None and label:
                            ents.append(
                                {
                                    "_": "inputMessageEntityMentionName",
                                    "user_id": user_id,
                                    "offset": pos,
                                    "length": len(label),
                                }
                            )
                    elif label and is_safe_href(url):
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
    return plain, finish_entities(plain, ents)


def md_escape(text: str) -> str:
    return _MD_ESC_RE.sub(r"\\\1", text)
