from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from html.parser import HTMLParser
from itertools import zip_longest
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import cast
from urllib.error import HTTPError
from urllib.request import Request, urlopen

_ORIGIN = "https://core.telegram.org"
_INDEX_URL = "https://raw.githubusercontent.com/fedorabakumets/mtproto-swagger/main/official-method-docs.json"
_INDEX_LIMIT = 4 << 20
_PAGE_LIMIT = 1 << 20
_CACHE_LIMIT = 8 << 20
_CACHE_NAME = "mtproto-method-docs-v1.json"
_CACHE_TTL = 7 * 24 * 3600
_MAX_PAGES = 24
_FETCH_BUDGET = 12.0
_REQUEST_TIMEOUT = 3.0
_METHOD = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)?")
_FIELD = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_MARKDOWN_LINK = re.compile(r"\[([^\]\n]+)\]\([^\n)]*\)")


@dataclass(frozen=True, slots=True)
class MethodDocs:
    summary: str
    fields: dict[str, str]


def _plain(value: object) -> str:
    if not isinstance(value, str):
        return ""
    value = _MARKDOWN_LINK.sub(r"\1", value)
    return " ".join("".join(char for char in value if char.isprintable() or char.isspace()).split())[:600]


class _DocumentationHTML(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.fields: dict[str, str] = {}
        self.summary = ""
        self.heading = ""
        self._in_title = False
        self._awaiting_table = False
        self._in_parameters = False
        self._done_parameters = False
        self._cells: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if attrs:
            attributes = dict(attrs)
            if tag == "meta" and attributes.get("property") == "description":
                self.summary = _plain(attributes.get("content"))
            if tag == "h1" and attributes.get("id") == "dev_page_title":
                self._in_title = True
            if attributes.get("id") == "parameters" and not self._done_parameters:
                self._awaiting_table = True
        if tag == "table" and self._awaiting_table:
            self._awaiting_table = False
            self._in_parameters = True
        if not self._in_parameters:
            return
        if tag == "tr":
            self._cells = []
        elif self._cells is not None and tag == "td":
            self._cell = []
        elif self._cell is not None and tag in {"p", "br", "li"}:
            self._cell.append(" ")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.heading += data
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "h1":
            self._in_title = False
        elif tag == "table" and self._in_parameters:
            self._in_parameters = False
            self._done_parameters = True
        elif tag == "td" and self._cells is not None and self._cell is not None:
            self._cells.append(_plain("".join(self._cell)))
            self._cell = None
        elif tag == "tr" and self._cells is not None:
            cells, self._cells = self._cells, None
            self._cell = None
            if self._in_parameters and len(cells) >= 3 and _FIELD.fullmatch(cells[0]) and cells[2]:
                self.fields[cells[0]] = cells[2]


def _parse_page(method: str, html: str) -> MethodDocs | None:
    parser = _DocumentationHTML()
    parser.feed(html)
    parser.close()
    if parser.heading.strip() != method:
        return None
    if not parser.summary and not parser.fields:
        return None
    return MethodDocs(parser.summary, parser.fields)


def _download(url: str, limit: int, deadline: float) -> str | None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    request = Request(url, headers={"User-Agent": "GoyGram stubgen", "Accept": "application/json, text/html"})
    with urlopen(request, timeout=min(_REQUEST_TIMEOUT, remaining)) as response:
        if response.geturl() != url:
            return None
        data = response.read(limit + 1)
    return None if len(data) > limit else data.decode("utf-8")


def _cache_path(directory: Path | None) -> Path:
    return (directory if directory is not None else Path.home() / ".goygram" / "cache") / _CACHE_NAME


def _mapping(value: object) -> dict[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def _read_cache(path: Path) -> dict[str, object]:
    try:
        with path.open("rb") as handle:
            body = handle.read(_CACHE_LIMIT + 1)
        return _mapping(json.loads(body)) if len(body) <= _CACHE_LIMIT else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _write_cache(path: Path, cache: dict[str, object]) -> None:
    temporary: Path | None = None
    try:
        body = json.dumps(cache, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(body) > _CACHE_LIMIT:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(body)
        os.replace(temporary, path)
    except (OSError, ValueError, RecursionError):
        return
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _is_fresh(timestamp: object, now: float) -> bool:
    return isinstance(timestamp, (int, float)) and 0 <= now - timestamp < _CACHE_TTL


def _fields(value: object) -> dict[str, str]:
    return {
        field: description
        for field, entry in _mapping(value).items()
        if _FIELD.fullmatch(field) and (description := _plain(entry))
    }


def _parse_index(body: str) -> dict[str, object]:
    index: dict[str, object] = {}
    for name, raw in _mapping(json.loads(body)).items():
        if not _METHOD.fullmatch(name):
            continue
        entry = _mapping(raw)
        summary = _plain(entry.get("description")) or _plain(entry.get("summary"))
        fields = _fields(entry.get("parameters"))
        if summary or fields:
            index[name] = {"summary": summary, "fields": fields}
    return index


def _compiled(bulk: object, page: object) -> MethodDocs | None:
    indexed = _mapping(bulk)
    official = _mapping(page)
    summary = _plain(official.get("summary")) or _plain(indexed.get("summary"))
    fields = _fields(indexed.get("fields"))
    fields.update(_fields(official.get("fields")))
    return MethodDocs(summary, fields) if summary or fields else None


def _refresh(
    methods: list[str],
    constructors: list[str],
    cached: dict[str, object],
    index: dict[str, object],
    pages: dict[str, object],
    constructor_pages: dict[str, object],
    *,
    fetch_pages: bool,
    expected_fields: Mapping[str, Collection[str]],
) -> bool:
    deadline = time.monotonic() + _FETCH_BUDGET
    now = time.time()
    changed = False
    if methods and not _is_fresh(cached.get("index_fetched"), now):
        try:
            body = _download(_INDEX_URL, _INDEX_LIMIT, deadline)
            snapshot = _parse_index(body) if body else {}
        except (OSError, ValueError, RecursionError):
            snapshot = {}
        if snapshot:
            index.update(snapshot)
            cached["index_fetched"] = now
            changed = True
    if not fetch_pages:
        return changed
    attempted = 0
    for pair in zip_longest(methods, constructors):
        for kind, name, cache in zip(("method", "constructor"), pair, (pages, constructor_pages), strict=True):
            if name is None:
                continue
            entry = _mapping(cache.get(name))
            if _is_fresh(entry.get("fetched"), now):
                continue
            if kind == "method":
                bulk = _mapping(index.get(name))
                if bulk.get("summary") and all(
                    field in _mapping(bulk.get("fields")) for field in expected_fields.get(name, ())
                ):
                    continue
            if attempted == _MAX_PAGES or time.monotonic() >= deadline:
                return changed
            attempted += 1
            try:
                html = _download(f"{_ORIGIN}/{kind}/{name}", _PAGE_LIMIT, deadline)
                result = _parse_page(name, html) if html else None
            except HTTPError as error:
                if error.code == 429:
                    return changed
                if error.code == 404 and not entry:
                    cache[name] = {"fetched": now}
                    changed = True
                continue
            except (OSError, ValueError, RecursionError):
                continue
            if result is not None:
                cache[name] = {"fetched": now, "summary": result.summary, "fields": result.fields}
                changed = True
    return changed


def load_tl_docs(
    methods: Collection[str],
    constructors: Collection[str],
    *,
    fetch_index: bool = False,
    fetch: bool = False,
    cache_dir: Path | None = None,
    expected_fields: Mapping[str, Collection[str]] | None = None,
) -> tuple[dict[str, MethodDocs], dict[str, MethodDocs]]:
    """Load exact TL documentation without networking unless requested.

    Online bulk mode is one request; page mode additionally attempts up to 24
    sequential official pages over a 12-second request-start budget. Cached
    results are reused, so later runs can pick up remaining pages.
    """
    method_names = [name for name in dict.fromkeys(methods) if _METHOD.fullmatch(name)]
    constructor_names = [name for name in dict.fromkeys(constructors) if _METHOD.fullmatch(name)]
    if not method_names and not constructor_names:
        return {}, {}
    try:
        path = _cache_path(cache_dir)
    except (OSError, RuntimeError):
        return {}, {}
    cached = _read_cache(path)
    index = _mapping(cached.get("index"))
    pages = _mapping(cached.get("pages"))
    constructor_pages = _mapping(cached.get("constructors"))
    if (fetch_index or fetch) and _refresh(
        method_names,
        constructor_names,
        cached,
        index,
        pages,
        constructor_pages,
        fetch_pages=fetch,
        expected_fields=expected_fields or {},
    ):
        cached.update(index=index, pages=pages, constructors=constructor_pages)
        _write_cache(path, cached)
    return (
        {name: docs for name in method_names if (docs := _compiled(index.get(name), pages.get(name))) is not None},
        {
            name: docs
            for name in constructor_names
            if (docs := _compiled(None, constructor_pages.get(name))) is not None
        },
    )


def load_mtproto_docs(
    methods: Collection[str],
    *,
    fetch_index: bool = False,
    fetch: bool = False,
    cache_dir: Path | None = None,
    expected_fields: Mapping[str, Collection[str]] | None = None,
) -> dict[str, MethodDocs]:
    """Load descriptions for exact TL methods; network access is opt-in."""
    return load_tl_docs(
        methods,
        (),
        fetch_index=fetch_index,
        fetch=fetch,
        cache_dir=cache_dir,
        expected_fields=expected_fields,
    )[0]
