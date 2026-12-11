# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from collections.abc import Callable, Mapping
from typing import Protocol

log = logging.getLogger("goygram.schema_manager")

SCHEMA_URL = (
    "https://raw.githubusercontent.com/telegramdesktop/tdesktop/dev/"
    "Telegram/SourceFiles/mtproto/scheme/api.tl"
)
MTPROTO_SCHEMA_URL = (
    "https://raw.githubusercontent.com/telegramdesktop/tdesktop/dev/"
    "Telegram/SourceFiles/mtproto/scheme/mtproto.tl"
)
CURRENT_LAYER_FLOOR = 229
REFRESH_INTERVAL = 6 * 3600

CACHE_DIR = Path.home() / ".goygram" / "cache"
CACHE_SCHEMA_PATH = CACHE_DIR / "api.tl"
CACHE_ETAG_PATH = CACHE_DIR / "api.tl.etag"
CACHE_MTPROTO_PATH = CACHE_DIR / "mtproto.tl"
CACHE_MTPROTO_ETAG_PATH = CACHE_DIR / "mtproto.tl.etag"
CACHE_LAYER_PATH = CACHE_DIR / "schema.layer"
CACHE_LAYER_ETAG_PATH = CACHE_DIR / "schema.layer.etag"

_fetch_lock = threading.Lock()


class SchemaExtension(Protocol):
    def load_schema(self, schema_json: str) -> Mapping[str, int]: ...
    def schema_info(self) -> Mapping[str, int]: ...


def _http_get(url: str, etag: str | None = None) -> tuple[str | None, str | None]:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(url)
    if etag:
        req.add_header("If-None-Match", etag)
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            return response.read().decode("utf-8"), response.headers.get("ETag")
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return None, etag
        log.warning("HTTP %s fetching %s", exc.code, url)
        return None, None
    except Exception as exc:
        log.warning("Error fetching %s: %s", url, exc)
        return None, None


def _latest_layer() -> int:
    body, _ = _http_get(SCHEMA_URL)
    layer = _schema_layer(body) if body is not None else None
    if layer is None:
        return cached_schema_layer() or CURRENT_LAYER_FLOOR
    return max(layer, CURRENT_LAYER_FLOOR)


def _schema_layer(text: str) -> int | None:
    match = re.search(r"(?m)^//\s*LAYER\s+(\d+)\s*$", text)
    return int(match.group(1)) if match else None


def cached_schema_layer() -> int | None:
    try:
        layer = int(CACHE_LAYER_PATH.read_text().strip())
        return layer if layer > 0 and _schema_layer(CACHE_SCHEMA_PATH.read_text()) == layer else None
    except (OSError, ValueError):
        return None


def _atomic_write(path: Path, text: str) -> None:
    from tempfile import NamedTemporaryFile

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=CACHE_DIR, delete=False) as handle:
        handle.write(text)
        temp_path = Path(handle.name)
    os.replace(temp_path, path)


def _fetch_and_cache_schema(layer: int) -> tuple[str | None, str | None]:
    with _fetch_lock:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        api_etag = CACHE_ETAG_PATH.read_text().strip() if CACHE_ETAG_PATH.exists() else None
        mtp_etag = CACHE_MTPROTO_ETAG_PATH.read_text().strip() if CACHE_MTPROTO_ETAG_PATH.exists() else None
        api_text, api_new_etag = _http_get(SCHEMA_URL, api_etag)
        mtp_text, mtp_new_etag = _http_get(MTPROTO_SCHEMA_URL, mtp_etag)
        if (api_text is None and not api_new_etag) or (mtp_text is None and not mtp_new_etag):
            return None, None
        if api_text is None and CACHE_SCHEMA_PATH.exists():
            api_text = CACHE_SCHEMA_PATH.read_text()
        if mtp_text is None and CACHE_MTPROTO_PATH.exists():
            mtp_text = CACHE_MTPROTO_PATH.read_text()
        if api_text is None or mtp_text is None:
            return None, None
        if _schema_layer(api_text) != layer:
            log.warning("Official schema does not match requested layer %s; keeping cache", layer)
            return None, None
        _atomic_write(CACHE_SCHEMA_PATH, api_text)
        _atomic_write(CACHE_MTPROTO_PATH, mtp_text)
        _atomic_write(CACHE_ETAG_PATH, api_new_etag or "")
        _atomic_write(CACHE_MTPROTO_ETAG_PATH, mtp_new_etag or "")
        _atomic_write(CACHE_LAYER_PATH, str(layer))
        return api_text, mtp_text


def _load_schema(ext_module: SchemaExtension, api_text: str, mtproto_text: str | None, layer: int) -> None:
    native = getattr(ext_module, "load_schema_tl", None)
    if callable(native):
        try:
            info = native(api_text, layer, mtproto_text)
        except (ValueError, NotImplementedError, OverflowError) as e:
            log.debug("Native TL parser fallback: %s", e)
        else:
            log.info("Loaded official Telegram schema: %s", info)
            return

    from goygram.protocol.tl_schema import parse_api_tl_text

    merged = mtproto_text + "\n---types---\n" + api_text if mtproto_text else api_text
    schema = parse_api_tl_text(merged)
    schema["layer"] = layer
    info = ext_module.load_schema(json.dumps(schema, separators=(",", ":"), ensure_ascii=False))
    log.info("Loaded official Telegram schema: %s", info)


def _startup_cache() -> tuple[str, str, int, float] | None:
    try:
        layer = int(CACHE_LAYER_PATH.read_text().strip())
        if layer < CURRENT_LAYER_FLOOR:
            return None
        api = CACHE_SCHEMA_PATH.read_text()
        if _schema_layer(api) != layer:
            return None
        mtproto = CACHE_MTPROTO_PATH.read_text()
        if not mtproto.strip():
            return None
        age = max(0.0, time.time() - CACHE_LAYER_PATH.stat().st_mtime)
        return api, mtproto, layer, max(0.0, REFRESH_INTERVAL - age)
    except (OSError, ValueError):
        return None


def init_schema(
    ext_module: SchemaExtension,
    bundled_api_tl_path: str | None = None,
    on_layer: Callable[[int], None] | None = None,
    can_reload: Callable[[], bool] | None = None,
) -> int:
    try:
        info = ext_module.schema_info()
        log.info("Bootstrap schema active: %s methods, %s ctors", info.get("methods", 0), info.get("constructors", 0))
    except Exception:
        log.warning("No bootstrap schema available, schema_manager may fail")

    cached = _startup_cache()
    if cached is None:
        layer = _latest_layer()
        api_text, mtproto_text = _fetch_and_cache_schema(layer)
        if api_text is None or mtproto_text is None:
            raise RuntimeError("Unable to load official Telegram schema from the network or cache")
        refresh_delay: float = REFRESH_INTERVAL
    else:
        api_text, mtproto_text, layer, refresh_delay = cached
    _load_schema(ext_module, api_text, mtproto_text, layer)
    threading.Thread(
        target=_background_update, args=(ext_module, on_layer, can_reload, refresh_delay), daemon=True
    ).start()
    return layer


def _background_update(
    ext_module: SchemaExtension,
    on_layer: Callable[[int], None] | None = None,
    can_reload: Callable[[], bool] | None = None,
    delay: float = REFRESH_INTERVAL,
) -> None:
    pending: tuple[str, str | None, int] | None = None
    while True:
        time.sleep(delay)
        delay = REFRESH_INTERVAL
        try:
            if pending is None:
                layer = _latest_layer()
                api_text, mtproto_text = _fetch_and_cache_schema(layer)
                if api_text is None:
                    log.debug("No schema update available")
                    continue
            else:
                api_text, mtproto_text, layer = pending
                pending = None
            try:
                current = ext_module.schema_info()
            except Exception:
                current: Mapping[str, int] = {}
            if int(current.get("layer", 0) or 0) >= layer:
                log.debug("Official schema layer %s is already active", layer)
                continue
            if callable(can_reload) and not can_reload():
                pending = api_text, mtproto_text, layer
                delay = 5
                continue
            try:
                _load_schema(ext_module, api_text, mtproto_text, layer)
                _atomic_write(CACHE_LAYER_PATH, str(layer))
                if callable(on_layer):
                    on_layer(layer)
                log.info("Schema hot-reloaded layer=%s", layer)
            except Exception as exc:
                log.warning("Schema hot-reload failed: %s", exc)
        except Exception as exc:
            log.warning("Background schema update error: %s", exc)
