from __future__ import annotations

import asyncio
import re
from pathlib import Path
from collections.abc import Sequence
from typing import Any, cast
from goygram.dc_fetcher import get_dynamic_dc_config, pick_dc_endpoint, pick_reachable_dc_async
from goygram.errors import GoyGramError
from goygram._security.vault import write_vault
from goygram.logging import get_logger
from goygram._security.payload import field

log = get_logger("goygram.security")


def session_auth_error(exc: BaseException) -> bool:
    text = str(exc).upper()
    return any(
        value in text
        for value in (
            "AUTH_KEY_UNREGISTERED",
            "AUTH_KEY_INVALID",
            "AUTH_KEY_PERM_EMPTY",
            "AUTH_KEY_DUPLICATED",
            "SESSION_REVOKED",
            "SESSION_EXPIRED",
        )
    )


def current_dc_id(app: Any) -> int | None:
    mt = getattr(app, "mt", None)
    if mt is None:
        return None
    try:
        dc_map = get_dynamic_dc_config()
        for dc_id, endpoints in dc_map.items():
            if dc_id == 0:
                continue
            if any(endpoint.host == mt.host and endpoint.port == mt.port for endpoint in endpoints):
                return int(dc_id)
    except Exception:
        pass
    preferred = getattr(mt, "_preferred_dc", None)
    return int(preferred) if preferred in {1, 2, 3, 4, 5} else None


def extract_error(obj: dict[str, Any]) -> str | None:
    val = field(obj, "error", "error_message", "error_code", "status", "state", "kind")
    if val is None:
        return None
    text = str(val).upper()
    if any(x in text for x in ("INVALID", "ERROR", "NEEDED", "FAIL")):
        return text
    return None


def extract_phone_code_hash(obj: dict[str, Any]) -> str | None:
    return field(obj, "phone_code_hash", "code_hash")


def extract_user(obj: Any) -> dict[str, Any] | None:
    if isinstance(obj, (list, tuple)):
        for item in cast(Sequence[object], obj):
            user = extract_user(item)
            if user is not None:
                return user
        return None
    if not isinstance(obj, dict):
        return None
    obj = cast(dict[str, Any], obj)
    for key in ("result", "users"):
        nested = obj.get(key)
        if isinstance(nested, (dict, list, tuple)):
            user = extract_user(nested)
            if user is not None:
                return user
    user: dict[str, Any] | None = field(obj, "user", "me")
    if isinstance(user, dict):
        uid = user.get("id") or user.get("user_id", 0)
        if uid and uid != 0:
            return user
        if user.get("first_name") and user.get("first_name") not in ("Parse Error", "Unknown"):
            return user
    if str(field(obj, "kind", "type", "_", "constructor") or "").lower() == "user":
        return obj
    return None


def _extract_migrate_dc(err_text: str) -> int | None:
    m = re.search(r"(?:PHONE|NETWORK|USER)_MIGRATE_(\d+)", err_text.upper())
    if not m:
        return None
    return int(m.group(1))


async def mt_req_with_migrate(app: Any, act: str, **kw: Any) -> dict[str, Any]:
    while True:
        try:
            res: dict[str, Any] | list[Any] | None = await app.mt_req(act, **kw)
        except GoyGramError as exc:
            dc_id = _extract_migrate_dc(str(exc))
            if dc_id is None:
                raise
            log.info("MT request %s triggered migration to dc%s", act, dc_id)
        else:
            if isinstance(res, list):
                return {"result": res}
            if not isinstance(res, dict):
                return {"error": "UNEXPECTED_RESPONSE", "raw": res}
            err = extract_error(res) or ""
            dc_id = _extract_migrate_dc(err)
            if dc_id is None:
                return res
        dc_map = get_dynamic_dc_config()
        try:
            endpoint = await pick_reachable_dc_async(dc_map, preferred_dc=dc_id)
        except Exception:
            endpoint = pick_dc_endpoint(dc_map, preferred_dc=dc_id)
        await app.mt.close()
        app.mt.stop_ev.clear()
        app.mt.host = endpoint.host
        app.mt.port = endpoint.port
        app.mt._preferred_dc = dc_id
        app.mt.auth_key = None
        app.mt.seq = 0
        app.mt._init_done = False
        import secrets as _sec

        app.mt.session_id = _sec.token_bytes(8)
        await app.mt.boot()
        await app.mt.ensure_auth_key()
        ensure_reader = getattr(app.mt, "ensure_reader", None)
        if ensure_reader is not None:
            await ensure_reader()
        log.warning("Migrated MT auth request to dc%s %s:%s", dc_id, endpoint.host, endpoint.port)


async def store_session_payload(app: Any, vault: Path | None, payload: dict[str, Any], name: str) -> str:
    if vault is not None:
        await asyncio.to_thread(write_vault, vault, payload, name)
    session = getattr(app, "session", None)
    if session is not None:
        session.data = payload
    return f"saved to {vault.name}" if vault is not None else "kept in memory"
