# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import importlib as importlib
from html import unescape as _unescape
from html.entities import html5 as _HTML5_ENTITIES
from typing import Any

from goygram import ext

from ._sugar_formatting import (
    b64d as b64d,
    b64e as b64e,
    chunk_text as chunk_text,
    extract_sent_message as extract_sent_message,
    len_s as len_s,
    md5 as md5,
    now_ts as now_ts,
    rand_id as rand_id,
)
from ._sugar_html import (
    Html as Html,
    html as html,
    parse_entities_html as parse_entities_html,
    split_html_text as split_html_text,
)
from ._sugar_markdown import md_escape as md_escape, md_to_entities as md_to_entities
from ._sugar_media_probe import media_duration as media_duration


def html_to_entities(html_src: str) -> tuple[str, list[dict[str, Any]]]:
    if "<" not in html_src:
        return _unescape(html_src), []
    return ext.html_parse_entities(html_src, _HTML5_ENTITIES)


__all__ = [
    "Html",
    "html",
    "chunk_text",
    "parse_entities_html",
    "b64e",
    "b64d",
    "rand_id",
    "len_s",
    "md5",
    "now_ts",
    "html_to_entities",
    "extract_sent_message",
    "split_html_text",
    "md_to_entities",
    "md_escape",
]
