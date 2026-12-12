from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from goygram.dc_fetcher import get_dynamic_dc_config

if TYPE_CHECKING:
    from logging import Logger
    from goygram.session import Session
    from goygram.transports.mtproto import MTNet


def _persist_entity_snapshot(
    vault: Path,
    name: str,
    entities: dict[str, Any],
    keys: dict[str, dict[str, str]],
    merge: Callable[[dict[str, Any] | None, dict[str, Any]], dict[str, Any]],
) -> None:
    from goygram.security import _read_vault, _write_vault

    data = _read_vault(vault, name) or {}
    snapshot = merge(data.get("entities"), entities)
    if snapshot.get("users") or snapshot.get("chats") or keys:
        data["entities"] = snapshot
        data["dc_auth_keys"] = keys
        _write_vault(vault, data, name)


async def await_entity_io(operation: asyncio.Future[None]) -> bool:
    cancelled = False
    while not operation.done():
        try:
            await asyncio.shield(operation)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:
            break
    return cancelled


class EntityPersistence:
    """Restore the MT schema, account key material and cached entities."""

    mt: MTNet | None
    session: Session
    session_name: str
    api_id: int | str | None
    api_hash: str | None
    bot_token: str | None
    self_id: int | None
    log: Logger
    _entity_cache_timer: asyncio.TimerHandle | None
    _entity_cache_task: asyncio.Task[None] | None
    _entity_cache_lock: asyncio.Lock
    _entity_cache_closing: bool

    def _init_tl_schema(self, *, offline_schema: bool = False) -> None:
        from goygram.schema_manager import init_schema, CURRENT_LAYER_FLOOR
        from goygram import ext as _ext

        mt = self.mt
        if _ext is None or mt is None:
            return
        mt.layer = (
            init_schema(
                _ext,
                None,
                lambda layer: mt.update_layer(layer),
                self._can_reload_schema,
                offline_schema=offline_schema,
            )
            or CURRENT_LAYER_FLOOR
        )

    def _can_reload_schema(self) -> bool:
        return self.mt is not None and self.mt.auth_ready.is_set() and not self.mt.pending

    def _load_vault_from_disk(self, session_name: str, api_id: Any, api_hash: Any, session: Any | None = None) -> None:
        from pathlib import Path
        from goygram.security import _read_vault, _extract_auth_blob
        from goygram.dc_fetcher import pick_dc_endpoint, pick_reachable_dc

        session_path = getattr(session, "path", None)
        persistent = getattr(session, "persist", True)
        vault = (
            Path(session_path) if session_path is not None else Path(f"{session_name}.vault") if persistent else None
        )
        vault_key = Path(getattr(session, "name", session_name)).name
        try:
            raw_data: object = (
                _read_vault(vault, vault_key)
                if vault is not None and vault.exists() and vault.stat().st_size > 0
                else getattr(session, "data", None)
            )
            if not isinstance(raw_data, dict):
                return
            data = cast(dict[str, Any], raw_data)
            if session is not None:
                session.data = data
            auth_key = data.get("auth_key")
            if auth_key and self.mt is not None:
                self.mt.auth_key = _extract_auth_blob({"auth_key": auth_key})
            server_salt = data.get("server_salt")
            if server_salt and self.mt is not None:
                try:
                    self.mt.server_salt = _extract_auth_blob({"auth_key": server_salt}) or self.mt.server_salt
                except Exception:
                    pass
            dc = data.get("dc")
            if dc is not None and self.mt is not None:
                dc_map = get_dynamic_dc_config()
                preferred = int(dc)
                try:
                    endpoint = pick_reachable_dc(dc_map, preferred_dc=preferred)
                except Exception:
                    endpoint = pick_dc_endpoint(dc_map, preferred_dc=preferred)
                if self.mt.auth_key is not None and endpoint.dc_id != preferred and auth_key:
                    self.mt.auth_key = None
                setattr(self.mt, "_preferred_dc", endpoint.dc_id)
                self.mt.host = endpoint.host
                self.mt.port = endpoint.port
            user_data: dict[str, int] | None = data.get("user", {})
            uid = user_data.get("id", 0) if isinstance(user_data, dict) else 0
            if uid and uid != 0 and self.mt is not None:
                self.self_id = uid
                setattr(self.mt, "self_id", uid)
            if self.mt is not None:
                if getattr(self.mt, "api_id", None) is None and data.get("api_id"):
                    self.mt.api_id = int(data["api_id"])
                if getattr(self.mt, "api_hash", None) is None and data.get("api_hash"):
                    self.mt.api_hash = str(data["api_hash"])
                if getattr(self.mt, "bot_token", None) is None and data.get("bot_token"):
                    self.mt.bot_token = str(data["bot_token"])
                self.mt.restore_entity_cache(data.get("entities") or {})
                dc_keys: dict[str, dict[str, str] | None] | None = data.get("dc_auth_keys")
                if isinstance(dc_keys, dict):
                    for dc_id, entry in dc_keys.items():
                        try:
                            key = bytes.fromhex(entry["key"]) if isinstance(entry, dict) else None
                            salt = (
                                bytes.fromhex(entry.get("salt", ""))
                                if isinstance(entry, dict) and entry.get("salt")
                                else None
                            )
                            if key:
                                self.mt.dc_auth_keys[int(dc_id)] = {"key": key, "salt": salt or b"\x00" * 8}
                        except Exception:
                            continue
        except Exception:
            pass

    async def _entity_cache_flush(self, final: bool = False) -> None:
        mt = self.mt
        if mt is None or not self.session.persist:
            return
        async with self._entity_cache_lock:
            if not self.session.persist or (not final and not mt.entity_cache_dirty):
                return
            dirty = mt.entity_cache_dirty
            cancelled = False
            try:
                from copy import deepcopy

                vault = self.session.path or Path(f"{self.session_name}.vault")
                name = Path(self.session.name).name
                snapshot = deepcopy(mt.snapshot_entity_cache())
                keys = {
                    str(dc_id): {"key": entry["key"].hex(), "salt": (entry.get("salt") or b"").hex()}
                    for dc_id, entry in mt.dc_auth_keys.items()
                }
                mt.entity_cache_dirty = False
                operation = asyncio.get_running_loop().run_in_executor(
                    None,
                    _persist_entity_snapshot,
                    vault,
                    name,
                    snapshot,
                    keys,
                    mt.merge_entity_cache,
                )
                cancelled = await await_entity_io(operation)
                operation.result()
            except Exception as exc:
                mt.entity_cache_dirty = mt.entity_cache_dirty or dirty
                self.log.debug("Entity cache persistence failed: %s", type(exc).__name__)
            finally:
                if cancelled:
                    raise asyncio.CancelledError

    def _entity_cache_schedule(self) -> None:
        if (
            self._entity_cache_closing
            or not self.session.persist
            or self._entity_cache_timer is not None
            or self._entity_cache_task is not None
        ):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._entity_cache_timer = loop.call_later(30.0, self._entity_cache_flush_now)

    def _entity_cache_flush_now(self) -> None:
        if self._entity_cache_timer is not None:
            self._entity_cache_timer.cancel()
            self._entity_cache_timer = None
        if self._entity_cache_closing or self._entity_cache_task is not None:
            return
        self._entity_cache_task = asyncio.create_task(self._entity_cache_drain())

    async def _entity_cache_drain(self) -> None:
        try:
            await self._entity_cache_flush()
        finally:
            self._entity_cache_task = None
            if self.mt is not None and self.mt.entity_cache_dirty:
                self._entity_cache_schedule()
