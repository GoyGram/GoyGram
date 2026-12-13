# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import logging
import os
import re
import threading
import time
from pathlib import Path
from collections.abc import Callable, Mapping
from typing import NamedTuple, Protocol

log = logging.getLogger("goygram.schema_manager")

SCHEMA_URL = "https://raw.githubusercontent.com/telegramdesktop/tdesktop/dev/Telegram/SourceFiles/mtproto/scheme/api.tl"
MTPROTO_SCHEMA_URL = (
    "https://raw.githubusercontent.com/telegramdesktop/tdesktop/dev/Telegram/SourceFiles/mtproto/scheme/mtproto.tl"
)
SECRET_SCHEMA_URL = "https://raw.githubusercontent.com/tdlib/td/master/td/generate/scheme/secret_api.tl"
CURRENT_LAYER_FLOOR = 229
REFRESH_INTERVAL = 6 * 3600

CACHE_DIR = Path.home() / ".goygram" / "cache"
CACHE_SCHEMA_PATH = CACHE_DIR / "api.tl"
CACHE_ETAG_PATH = CACHE_DIR / "api.tl.etag"
CACHE_MTPROTO_PATH = CACHE_DIR / "mtproto.tl"
CACHE_MTPROTO_ETAG_PATH = CACHE_DIR / "mtproto.tl.etag"
CACHE_SECRET_PATH = CACHE_DIR / "secret.tl"
CACHE_SECRET_ETAG_PATH = CACHE_DIR / "secret.tl.etag"
CACHE_LAYER_PATH = CACHE_DIR / "schema.layer"

_fetch_lock = threading.Lock()
_managed_extension: SchemaExtension | None = None
_secret_schema_loaded = False


_API_CONTRACT = {
    ("functions", "invokeWithLayer"): ("X", "layer:int query:!X", True),
    ("functions", "initConnection"): (
        "X",
        "api_id:int device_model:string system_version:string app_version:string system_lang_code:string lang_pack:string lang_code:string query:!X",
        True,
    ),
    ("functions", "help.getConfig"): ("Config", "", True),
    ("functions", "auth.importBotAuthorization"): (
        "auth.Authorization",
        "flags:int api_id:int api_hash:string bot_auth_token:string",
        True,
    ),
    ("functions", "users.getUsers"): ("Vector<User>", "id:Vector<InputUser>", True),
    ("functions", "contacts.resolveUsername"): ("contacts.ResolvedPeer", "username:string", True),
    ("functions", "updates.getState"): ("updates.State", "", True),
    ("functions", "updates.getDifference"): ("updates.Difference", "pts:int date:int qts:int", True),
    ("functions", "messages.sendMessage"): (
        "Updates",
        "peer:InputPeer message:string random_id:long reply_to:?InputReplyTo entities:?Vector<MessageEntity> schedule_date:?int",
        True,
    ),
    ("functions", "messages.sendMedia"): (
        "Updates",
        "peer:InputPeer media:InputMedia message:string random_id:long reply_to:?InputReplyTo entities:?Vector<MessageEntity> schedule_date:?int",
        True,
    ),
    ("functions", "messages.sendMultiMedia"): ("Updates", "peer:InputPeer multi_media:Vector<InputSingleMedia>", True),
    ("functions", "messages.editMessage"): (
        "Updates",
        "peer:InputPeer id:int message:?string media:?InputMedia entities:?Vector<MessageEntity>",
        True,
    ),
    ("functions", "messages.deleteMessages"): ("messages.AffectedMessages", "id:Vector<int>", True),
    ("functions", "messages.getHistory"): (
        "messages.Messages",
        "peer:InputPeer offset_id:int offset_date:int add_offset:int limit:int max_id:int min_id:int hash:long",
        True,
    ),
    ("functions", "upload.saveFilePart"): ("Bool", "file_id:long file_part:int bytes:bytes", True),
    ("functions", "upload.saveBigFilePart"): (
        "Bool",
        "file_id:long file_part:int file_total_parts:int bytes:bytes",
        True,
    ),
    ("functions", "upload.getFile"): ("upload.File", "location:InputFileLocation offset:long limit:int", True),
    ("types", "inputPeerSelf"): ("InputPeer", "", True),
    ("types", "inputPeerChat"): ("InputPeer", "chat_id:long", True),
    ("types", "inputPeerUser"): ("InputPeer", "user_id:long access_hash:long", True),
    ("types", "inputPeerChannel"): ("InputPeer", "channel_id:long access_hash:long", True),
    ("types", "inputFile"): ("InputFile", "id:long parts:int name:string md5_checksum:string", True),
    ("types", "inputFileBig"): ("InputFile", "id:long parts:int name:string", True),
    ("types", "inputMediaUploadedPhoto"): ("InputMedia", "file:InputFile", True),
    ("types", "inputMediaUploadedDocument"): (
        "InputMedia",
        "file:InputFile mime_type:string attributes:Vector<DocumentAttribute>",
        True,
    ),
    ("types", "documentAttributeFilename"): ("DocumentAttribute", "file_name:string", True),
    ("types", "inputSingleMedia"): ("InputSingleMedia", "media:InputMedia random_id:long message:string", True),
    ("types", "inputReplyToMessage"): ("InputReplyTo", "reply_to_msg_id:int", True),
    ("types", "user"): ("User", "id:long access_hash:?long username:?string", False),
    ("types", "message"): ("Message", "id:int peer_id:Peer date:int message:string", False),
    ("types", "updates"): (
        "Updates",
        "updates:Vector<Update> users:Vector<User> chats:Vector<Chat> date:int seq:int",
        False,
    ),
    ("types", "updatesCombined"): (
        "Updates",
        "updates:Vector<Update> users:Vector<User> chats:Vector<Chat> date:int seq_start:int seq:int",
        False,
    ),
    ("types", "updates.state"): ("updates.State", "pts:int qts:int date:int seq:int", False),
    ("types", "config"): ("Config", "this_dc:int dc_options:Vector<DcOption>", False),
}

_MTPROTO_CONTRACT = {
    ("functions", "req_pq_multi"): ("ResPQ", "nonce:int128", True),
    ("functions", "req_DH_params"): (
        "Server_DH_Params",
        "nonce:int128 server_nonce:int128 p:string q:string public_key_fingerprint:long encrypted_data:string",
        True,
    ),
    ("functions", "set_client_DH_params"): (
        "Set_client_DH_params_answer",
        "nonce:int128 server_nonce:int128 encrypted_data:string",
        True,
    ),
    ("functions", "ping"): ("Pong", "ping_id:long", True),
    ("types", "resPQ"): (
        "ResPQ",
        "nonce:int128 server_nonce:int128 pq:string server_public_key_fingerprints:Vector<long>",
        False,
    ),
    ("types", "server_DH_params_ok"): (
        "Server_DH_Params",
        "nonce:int128 server_nonce:int128 encrypted_answer:string",
        False,
    ),
    ("types", "server_DH_inner_data"): (
        "Server_DH_inner_data",
        "nonce:int128 server_nonce:int128 g:int dh_prime:string g_a:string server_time:int",
        False,
    ),
    ("types", "client_DH_inner_data"): (
        "Client_DH_Inner_Data",
        "nonce:int128 server_nonce:int128 retry_id:long g_b:string",
        True,
    ),
    ("types", "dh_gen_ok"): (
        "Set_client_DH_params_answer",
        "nonce:int128 server_nonce:int128 new_nonce_hash1:int128",
        False,
    ),
    ("types", "msgs_ack"): ("MsgsAck", "msg_ids:Vector<long>", True),
    ("types", "rpc_error"): ("RpcError", "error_code:int error_message:string", False),
    ("types", "pong"): ("Pong", "msg_id:long ping_id:long", False),
}

_TL_DECLARATION = re.compile(r"([A-Za-z0-9_.]+)#([0-9a-fA-F]{1,8})\s*(.*?)\s*=\s*(\S+)\s*;")
_TL_FLAGS = re.compile(r"(flags[0-9]*)\.([0-9]{1,2})\?(.+)")


class _SchemaCandidate(NamedTuple):
    api: str
    mtproto: str
    layer: int
    api_etag: str | None
    mtproto_etag: str | None


class SchemaExtension(Protocol):
    def load_schema_tl(self, api_text: str, layer: int, mtproto_text: str | None = None) -> Mapping[str, int]: ...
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


def _schema_layer(text: str) -> int | None:
    match = re.search(r"(?m)^//\s*LAYER\s+(\d+)\s*$", text)
    return int(match.group(1)) if match else None


def cached_schema_layer() -> int | None:
    try:
        layer = int(CACHE_LAYER_PATH.read_text().strip())
        return layer if layer > 0 and _schema_layer(CACHE_SCHEMA_PATH.read_text(encoding="utf-8")) == layer else None
    except (OSError, ValueError):
        return None


def _atomic_write(path: Path, text: str) -> None:
    from tempfile import NamedTemporaryFile

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=CACHE_DIR, delete=False) as handle:
        handle.write(text)
        temp_path = Path(handle.name)
    os.replace(temp_path, path)


def _contract_issue(api: str, mtproto: str) -> str | None:
    for source, contract in ((api, _API_CONTRACT), (mtproto, _MTPROTO_CONTRACT)):
        section = "types"
        remaining = contract.copy()
        for line in source.splitlines():
            line = line.partition("//")[0].strip()
            if line in {"---types---", "---functions---"}:
                section = line[3:-3]
                continue
            name, marker, _ = line.partition("#")
            key = (section, name)
            if not marker or key not in contract:
                continue
            if key not in remaining:
                return f"duplicate declaration: {name}"
            match = _TL_DECLARATION.fullmatch(line)
            if match is None:
                return f"malformed declaration: {name}"
            result, expected_fields, is_input = remaining.pop(key)
            if match[4] != result:
                return f"changed result for {name}: expected {result}, got {match[4]}"
            fields: dict[str, str] = {}
            flags: set[str] = set()
            for token in match[3].split():
                if token.startswith("{") and token.endswith("}"):
                    continue
                field, sep, kind = token.partition(":")
                if not sep or not field or not kind or field in fields:
                    return f"malformed field in {name}: {token}"
                if kind == "#":
                    flags.add(field)
                elif flagged := _TL_FLAGS.fullmatch(kind):
                    if flagged[1] not in flags or int(flagged[2]) > 31:
                        return f"invalid flag for {name}.{field}"
                    kind = "?" + flagged[3]
                elif "?" in kind:
                    return f"invalid flag for {name}.{field}"
                fields[field] = kind
            for token in expected_fields.split():
                field, kind = token.split(":", 1)
                if fields.get(field) != kind:
                    return f"changed field {name}.{field}: expected {kind}"
                del fields[field]
            if is_input:
                for field, kind in fields.items():
                    if kind != "#" and not kind.startswith("?"):
                        return f"new required field: {name}.{field}"
        if remaining:
            return f"missing declaration: {next(iter(remaining))[1]}"
    return None


def _fetch_part(url: str, body_path: Path, etag_path: Path) -> tuple[str | None, str | None]:
    try:
        etag = (etag_path.read_text().strip() or None) if body_path.is_file() else None
    except OSError:
        etag = None
    body, new_etag = _http_get(url, etag)
    if body is None and new_etag:
        try:
            return body_path.read_text(encoding="utf-8"), new_etag
        except OSError:
            return _http_get(url)
    return body, new_etag


def _fetch_schema(minimum_layer: int) -> _SchemaCandidate | None:
    api, api_etag = _fetch_part(SCHEMA_URL, CACHE_SCHEMA_PATH, CACHE_ETAG_PATH)
    if api is None:
        return None
    layer = _schema_layer(api)
    if layer is None or not minimum_layer <= layer <= 0xFFFFFFFF:
        log.warning(
            "Rejected official Telegram schema layer %s (minimum %s); keeping previous schema", layer, minimum_layer
        )
        return None
    mtproto, mtproto_etag = _fetch_part(MTPROTO_SCHEMA_URL, CACHE_MTPROTO_PATH, CACHE_MTPROTO_ETAG_PATH)
    if mtproto is None:
        return None
    if issue := _contract_issue(api, mtproto):
        log.warning("Rejected official Telegram schema layer %s: %s; keeping previous schema", layer, issue)
        return None
    return _SchemaCandidate(api, mtproto, layer, api_etag, mtproto_etag)


def _cache_schema(candidate: _SchemaCandidate) -> None:
    try:
        _atomic_write(CACHE_SCHEMA_PATH, candidate.api)
        _atomic_write(CACHE_MTPROTO_PATH, candidate.mtproto)
        _atomic_write(CACHE_ETAG_PATH, candidate.api_etag or "")
        _atomic_write(CACHE_MTPROTO_ETAG_PATH, candidate.mtproto_etag or "")
        _atomic_write(CACHE_LAYER_PATH, str(candidate.layer))
    except OSError as exc:
        log.warning("Unable to persist Telegram schema layer %s: %s", candidate.layer, exc)


def _load_schema(ext_module: SchemaExtension, api_text: str, mtproto_text: str | None, layer: int) -> None:
    info = ext_module.load_schema_tl(api_text, layer, mtproto_text)
    log.info("Loaded official Telegram schema: %s", info)


def _activate_schema(ext_module: SchemaExtension, api: str, mtproto: str, layer: int) -> None:
    global _managed_extension
    _load_schema(ext_module, api, mtproto, layer)
    _managed_extension = ext_module


def _startup_cache() -> tuple[str, str, int, float] | None:
    try:
        layer = int(CACHE_LAYER_PATH.read_text().strip())
        if layer < CURRENT_LAYER_FLOOR:
            return None
        api = CACHE_SCHEMA_PATH.read_text(encoding="utf-8")
        if _schema_layer(api) != layer:
            return None
        mtproto = CACHE_MTPROTO_PATH.read_text(encoding="utf-8")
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
    *,
    offline_schema: bool = False,
) -> int:
    with _fetch_lock:
        cached = _startup_cache()
        managed_layer = _active_layer(ext_module) if _managed_extension is ext_module else 0
        if offline_schema:
            if cached is None:
                if managed_layer >= CURRENT_LAYER_FLOOR:
                    return managed_layer
                raise RuntimeError(
                    "offline_schema=True requires a local Telegram schema cache; initialize once online or provision the cache files"
                )
            api_text, mtproto_text, layer, _ = cached
            active = managed_layer or _active_layer(ext_module)
            if active >= layer:
                return active
            _activate_schema(ext_module, api_text, mtproto_text, layer)
            return layer
        if cached is None:
            refresh_delay: float = REFRESH_INTERVAL
            if managed_layer >= CURRENT_LAYER_FLOOR:
                layer = managed_layer
            else:
                candidate = _fetch_schema(CURRENT_LAYER_FLOOR)
                if candidate is None:
                    raise RuntimeError("Unable to load official Telegram schema from the network or cache")
                layer = candidate.layer
                _activate_schema(ext_module, candidate.api, candidate.mtproto, layer)
                _cache_schema(candidate)
        else:
            api_text, mtproto_text, layer, refresh_delay = cached
            if managed_layer < layer:
                _activate_schema(ext_module, api_text, mtproto_text, layer)
            else:
                layer = managed_layer
    threading.Thread(
        target=_background_update, args=(ext_module, on_layer, can_reload, refresh_delay), daemon=True
    ).start()
    return layer


def _active_layer(ext_module: SchemaExtension) -> int:
    try:
        return int(ext_module.schema_info().get("layer", 0) or 0)
    except (AttributeError, TypeError, ValueError, RuntimeError):
        return 0


class SecretSchemaExtension(Protocol):
    def load_secret_schema_tl(self, tl_text: str) -> Mapping[str, int]: ...
    def secret_schema_info(self) -> Mapping[str, int]: ...


def ensure_secret_schema(ext_module: SecretSchemaExtension) -> int:
    global _secret_schema_loaded
    if not _secret_schema_loaded:
        with _fetch_lock:
            if not _secret_schema_loaded:
                if CACHE_SECRET_PATH.exists():
                    try:
                        cached = CACHE_SECRET_PATH.read_text(encoding="utf-8")
                        if cached.strip():
                            ext_module.load_secret_schema_tl(cached)
                    except Exception as exc:
                        log.debug("Cached secret schema skipped: %s", exc)
                _secret_schema_loaded = True
    return int(ext_module.secret_schema_info().get("layer", 144) or 144)


def _refresh_secret_schema() -> None:
    if not _secret_schema_loaded:
        return
    try:
        from goygram import ext

        etag = CACHE_SECRET_ETAG_PATH.read_text().strip() if CACHE_SECRET_ETAG_PATH.exists() else None
        text, new_etag = _http_get(SECRET_SCHEMA_URL, etag)
        if not text or not text.strip():
            return
        info = ext.load_secret_schema_tl(text)
        _atomic_write(CACHE_SECRET_PATH, text)
        if new_etag:
            _atomic_write(CACHE_SECRET_ETAG_PATH, new_etag)
        log.info("Secret schema hot-reloaded layer=%s", info.get("layer"))
    except Exception as exc:
        log.debug("Background secret schema update skipped: %s", exc)


def _background_update(
    ext_module: SchemaExtension,
    on_layer: Callable[[int], None] | None = None,
    can_reload: Callable[[], bool] | None = None,
    delay: float = REFRESH_INTERVAL,
) -> None:
    pending: _SchemaCandidate | None = None
    while True:
        time.sleep(delay)
        delay = REFRESH_INTERVAL
        try:
            _refresh_secret_schema()
            candidate = pending or _fetch_schema(max(_active_layer(ext_module), CURRENT_LAYER_FLOOR))
            pending = None
            if candidate is None:
                log.debug("No schema update available")
                continue
            layer = candidate.layer
            with _fetch_lock:
                if _active_layer(ext_module) >= layer:
                    log.debug("Official schema layer %s is already active", layer)
                    continue
                if callable(can_reload) and not can_reload():
                    pending = candidate
                    delay = 5
                    continue
                _activate_schema(ext_module, candidate.api, candidate.mtproto, layer)
                _cache_schema(candidate)
                if callable(on_layer):
                    on_layer(layer)
            log.info("Schema hot-reloaded layer=%s", layer)
        except Exception as exc:
            log.warning("Background schema update error: %s", exc)
