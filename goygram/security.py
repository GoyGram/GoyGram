from __future__ import annotations

import asyncio
from pathlib import Path
from collections.abc import Mapping
from typing import Any, cast

from goygram.dc_fetcher import get_dynamic_dc_config, pick_dc_endpoint, pick_reachable_dc_async
from goygram.logging import get_logger
from goygram._security.vault import (
    vault_master as vault_master,
    encrypt_vault_data as _encrypt_vault_data,
    decrypt_vault_data as _decrypt_vault_data,
    write_vault as _write_vault,
    wipe_migrated_session as _wipe_migrated_session,
    read_legacy_session_db as _read_legacy_session_db,
    read_vault as _read_vault,
    extract_auth_blob as _extract_auth_blob,
    VAULT_MAGIC_V3 as VAULT_MAGIC_V3,
    UnsupportedVaultFormat,
    check_existing_vault,
)
from goygram._security.login_rpc import (
    session_auth_error as _session_auth_error,
    current_dc_id as _current_dc_id,
    extract_error as _extract_error,
    extract_user as _extract_user,
    mt_req_with_migrate as _mt_req_with_migrate,
)
from goygram._security.login_mt import mt_auth_flow as _mt_auth_flow, mt_bot_auth_flow as _mt_bot_auth_flow

log = get_logger("goygram.security")

__all__ = [
    "vault_master",
    "bootstrap_session",
    "_decrypt_vault_data",
    "_encrypt_vault_data",
    "_extract_auth_blob",
    "_read_vault",
    "_write_vault",
]


async def _restore_mt_state(app: Any, data: dict[str, Any]) -> None:
    auth_key = _extract_auth_blob(data)
    if auth_key:
        app.mt.auth_key = auth_key
    server_salt = data.get("server_salt")
    if server_salt:
        app.mt.server_salt = _extract_auth_blob({"auth_key": server_salt}) or app.mt.server_salt
    dc = data.get("dc")
    if dc is not None:
        if isinstance(dc, str) and "." in str(dc):
            app.mt.host = str(dc)
        else:
            dc_map = get_dynamic_dc_config()
            preferred = int(dc)
            try:
                endpoint = await pick_reachable_dc_async(dc_map, preferred_dc=preferred)
            except Exception:
                endpoint = pick_dc_endpoint(dc_map, preferred_dc=preferred)
            if app.mt.auth_key is not None and endpoint.dc_id != preferred and data.get("auth_key"):
                app.mt.auth_key = None
            app.mt._preferred_dc = endpoint.dc_id
            app.mt.host = endpoint.host
            app.mt.port = endpoint.port
            if endpoint.dc_id != preferred:
                log.info(
                    "DC %s unreachable, re-homing session to reachable dc%s %s:%s",
                    preferred,
                    endpoint.dc_id,
                    endpoint.host,
                    endpoint.port,
                )
    await app.mt.ensure_auth_key()
    user_data: dict[str, int] | None = data.get("user")
    uid = user_data.get("id", 0) if isinstance(user_data, dict) else 0
    if uid and uid != 0:
        app.self_id = uid
        app.mt.self_id = uid
        log.info("Self ID resolved: %s", uid)
    app.mt.restore_entity_cache(data.get("entities") or {})
    dc_keys: dict[str, dict[str, str] | None] | None = data.get("dc_auth_keys")
    if isinstance(dc_keys, dict):
        for dc_id, entry in dc_keys.items():
            try:
                key = bytes.fromhex(entry["key"]) if isinstance(entry, dict) else None
                salt = bytes.fromhex(entry.get("salt", "")) if isinstance(entry, dict) and entry.get("salt") else None
                if key:
                    app.mt.dc_auth_keys[int(dc_id)] = {"key": key, "salt": salt or b"\x00" * 8}
            except Exception:
                continue


async def _restore_bot_authorization(
    app: Any,
    session: Any,
    vault: Path | None,
    name: str,
    data: dict[str, Any],
    api_id: int | str | None,
    api_hash: str | None,
    bot_token: str,
) -> dict[str, str] | None:
    bot_api_id = api_id if api_id is not None else data.get("api_id")
    bot_api_hash = api_hash if api_hash is not None else data.get("api_hash")
    if bot_api_id is None or not bot_api_hash:
        raise RuntimeError("bot_token over MTProto requires api_id and api_hash")
    reauthorize = False
    try:
        current = await _mt_req_with_migrate(app, "users.getUsers", id=[{"_": "inputUserSelf"}])
    except Exception as exc:
        if not _session_auth_error(exc):
            raise
        reauthorize = True
        user = None
    else:
        user = _extract_user(current)
        token_id = str(bot_token).split(":", 1)[0]
        expected_id = int(token_id) if token_id.isdigit() else 0
        current_id = int(user.get("id", 0)) if user is not None else 0
        probe_error = _extract_error(current) or ""
        if probe_error and not _session_auth_error(Exception(probe_error)):
            log.warning("Bot session probe answered %s; keeping the stored session", probe_error)
            reauthorize = False
        else:
            reauthorize = not current_id or bool(expected_id and current_id != expected_id)
        if reauthorize:
            app.mt.auth_key = None
            await app.mt.ensure_auth_key()
    if reauthorize:
        result = await _mt_bot_auth_flow(
            app,
            vault,
            session_name=name,
            api_id=int(str(bot_api_id).strip()),
            api_hash=str(bot_api_hash).strip(),
            bot_token=str(bot_token).strip(),
        )
        if not result:
            raise RuntimeError("bot authorization did not complete")
        if vault is not None:
            fresh = await asyncio.to_thread(_read_vault, vault, Path(name).name, warn_machine=False)
            if isinstance(fresh, dict):
                session.data = fresh
        elif app.session is not session:
            session.data = app.session.data
        return result
    if user is not None:
        data["user"] = user
        data["self_id"] = user.get("id", 0)
    auth_key = app.mt.auth_key
    if auth_key is None:
        raise RuntimeError("bot authorization has no auth key")
    data.update(
        {
            "auth_key": auth_key.hex(),
            "server_salt": app.mt.server_salt.hex(),
            "dc": _current_dc_id(app),
            "api_id": int(str(bot_api_id).strip()),
            "api_hash": str(bot_api_hash).strip(),
            "bot_token": str(bot_token).strip(),
            "is_bot": True,
        }
    )
    return None


async def bootstrap_session(
    app: Any | None = None,
    api_id: int | str | None = None,
    api_hash: str | None = None,
    session_name: str = "default",
    bot_token: str | None = None,
    session: Any | None = None,
) -> dict[str, str] | None:
    """Restore a Vault, import a third-party session, or authorize Telegram."""
    if session is None:
        from goygram.session import Session

        session = Session(name=session_name)
    name = session.name
    vault = session.path if getattr(session, "persist", True) else None
    cached = vault is not None and vault.exists() and vault.stat().st_size > 0
    raw_supplied: object = session.data
    supplied = cast(dict[str, Any], raw_supplied) if isinstance(raw_supplied, dict) else None
    if supplied is not None and _extract_auth_blob(supplied) is None:
        supplied = None
    if cached or supplied is not None:
        source = "vault" if cached else "session"
        if app is None or getattr(app, "mt", None) is None:
            if cached and vault is not None:
                await asyncio.to_thread(check_existing_vault, vault)
            return {"source": source}
        try:
            data = (
                await asyncio.to_thread(_read_vault, vault, Path(name).name)
                if cached and vault is not None
                else supplied
            )
            if not isinstance(data, dict):
                raise ValueError("session payload is not a dict")
            await _restore_mt_state(app, data)
            if bot_token is not None:
                restored = await _restore_bot_authorization(
                    app, session, vault, name, data, api_id, api_hash, bot_token
                )
                if restored is not None:
                    return restored
            if vault is not None and (not cached or bot_token is not None):
                await asyncio.to_thread(_write_vault, vault, data, name)
            session.data = data
            if getattr(app, "mt", None) is not None:
                app.mt.session = session
                if not getattr(app.mt, "api_id", None) and data.get("api_id"):
                    app.mt.api_id = int(data["api_id"])
                if not getattr(app.mt, "api_hash", None) and data.get("api_hash"):
                    app.mt.api_hash = str(data["api_hash"])
                if not getattr(app.mt, "bot_token", None) and data.get("bot_token"):
                    app.mt.bot_token = str(data["bot_token"])
            log.info("Session restored into MT runtime from %s.", source)
            return {"source": source}
        except UnsupportedVaultFormat:
            raise
        except Exception as e:
            if app is not None and getattr(app, "mt", None) is not None:
                app.mt.auth_key = None
            if not cached or vault is None:
                raise
            log.warning("Vault %s restore failed (%r), fallback to interactive auth.", vault.name, e)
    sess = Path(f"{name}.session")
    if vault is not None and sess.exists():
        log.info("Third-party session detected: %s", sess.name)
        try:
            payload = await asyncio.to_thread(_read_legacy_session_db, sess)
            if payload is None:
                raise ValueError("no usable auth_key in the sessions table")

            await asyncio.to_thread(_write_vault, vault, payload, name)
            session.data = payload
            try:
                await asyncio.to_thread(_wipe_migrated_session, sess)
            except OSError as exc:
                log.warning(
                    "Vault %s was written, but legacy cleanup was incomplete (%s).", vault.name, type(exc).__name__
                )
            else:
                log.info("Session migrated into %s; legacy files overwritten and removed.", vault.name)
            return {"source": "session_migrated"}
        except Exception as e:
            log.warning("Session migration failed for %s (%r).", sess.name, e)
    if app is None:
        raise RuntimeError("MT app context is required for interactive authorization")
    if bot_token is not None:
        if api_id is None or api_hash is None:
            raise RuntimeError("bot_token over MTProto requires api_id and api_hash")
        result = await _mt_bot_auth_flow(
            app,
            vault,
            session_name=name,
            api_id=int(str(api_id).strip()),
            api_hash=str(api_hash).strip(),
            bot_token=str(bot_token).strip(),
        )
    else:
        result = await _mt_auth_flow(app, vault, session_name=name, api_id=api_id, api_hash=api_hash)
    if vault is not None and vault.exists() and vault.stat().st_size > 0:
        try:
            session.data = (
                await asyncio.to_thread(_read_vault, vault, Path(name).name, warn_machine=False) or session.data
            )
        except Exception:
            pass
    if getattr(app, "mt", None) is not None:
        app.mt.session = session
        raw_data: object = session.data
        stored_data: Mapping[str, object] = cast(Mapping[str, object], raw_data) if isinstance(raw_data, dict) else {}
        if api_id is not None:
            app.mt.api_id = int(str(api_id).strip())
        elif stored_data.get("api_id"):
            app.mt.api_id = int(str(stored_data["api_id"]).strip())
        if api_hash is not None:
            app.mt.api_hash = str(api_hash).strip()
        elif stored_data.get("api_hash"):
            app.mt.api_hash = str(stored_data["api_hash"]).strip()
        if bot_token is not None:
            app.mt.bot_token = str(bot_token).strip()
        elif stored_data.get("bot_token"):
            app.mt.bot_token = str(stored_data["bot_token"]).strip()
    return result
