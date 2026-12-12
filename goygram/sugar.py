# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import importlib as importlib
from html import unescape as _unescape
from html.entities import html5 as _HTML5_ENTITIES
from typing import Any

from ._sugar_formatting import (
    b64d as b64d,
    b64e as b64e,
    chunk_text as chunk_text,
    extract_sent_message as extract_sent_message,
    human_duration as human_duration,
    human_size as human_size,
    json_dumps as json_dumps,
    len_s as len_s,
    md5 as md5,
    now_ts as now_ts,
    plural_ru as plural_ru,
    progress_bar as progress_bar,
    rand_id as rand_id,
)
from ._sugar_html import (
    Html as Html,
    native_html_parser as _native_html_parser,
    python_html_to_entities as _python_html_to_entities,
    is_safe_href as _safe_href,
    html as html,
    parse_entities_html as parse_entities_html,
    split_html_text as split_html_text,
)
from ._sugar_markdown import code_block as code_block, md_escape as md_escape, md_to_entities as md_to_entities
from ._sugar_media_probe import media_duration as media_duration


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
                    return plain, [
                        ent for ent in entities if ent.get("_") != "messageEntityTextUrl" or _safe_href(ent.get("url"))
                    ]
                return parsed
    return _python_html_to_entities(html_src)


__all__ = [
    "Html",
    "html",
    "human_size",
    "human_duration",
    "chunk_text",
    "parse_entities_html",
    "json_dumps",
    "progress_bar",
    "code_block",
    "b64e",
    "b64d",
    "rand_id",
    "len_s",
    "md5",
    "now_ts",
    "plural_ru",
    "html_to_entities",
    "extract_sent_message",
    "split_html_text",
    "md_to_entities",
    "md_escape",
]
