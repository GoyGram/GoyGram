from __future__ import annotations

from collections.abc import Callable
from typing import Any

type Entities = dict[tuple[str, int], dict[str, Any]]


def keep_entity_fields(entity: dict[str, Any]) -> dict[str, Any]:
    return {k: entity[k] for k in ("_", "id", "access_hash", "username") if k in entity}


def ingest_entities(result: dict[str, Any], entities: Entities, usernames: dict[str, dict[str, Any]]) -> bool:
    changed = False
    for key, kind in (("users", "user"), ("chats", "chat")):
        values: list[dict[str, Any] | None] | None = result.get(key)
        if not isinstance(values, list):
            continue
        for entity in values:
            if not isinstance(entity, dict) or not isinstance(entity.get("id"), int):
                continue
            item = dict(entity)
            slot = (kind, int(item["id"]))
            previous = entities.get(slot)
            if previous is not None:
                old_hash = previous.get("access_hash")
                if old_hash and not item.get("access_hash"):
                    item["access_hash"] = old_hash
                old_username = previous.get("username")
                if old_username and not item.get("username"):
                    item["username"] = old_username
            entities[slot] = item
            changed = True
            username = item.get("username")
            if isinstance(username, str) and username:
                usernames[username.casefold()] = item
    return changed


def snapshot_entity_cache(
    entities: Entities,
    keep_fields: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    users: list[dict[str, Any]] = []
    chats: list[dict[str, Any]] = []
    for (kind, _), entity in entities.items():
        item = keep_fields(entity)
        if kind == "user":
            users.append(item)
        else:
            chats.append(item)
    return {"users": users, "chats": chats}


def merge_entity_cache(old: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(old, dict):
        old = {}
    merged: dict[str, Any] = {"users": [], "chats": []}
    for key in ("users", "chats"):
        by_id: dict[int, dict[str, Any]] = {}
        old_entities: list[dict[str, Any] | None] = old.get(key) or []
        for entity in old_entities:
            if isinstance(entity, dict) and isinstance(entity.get("id"), int):
                by_id[int(entity["id"])] = entity
        new_entities: list[dict[str, Any] | None] = new.get(key) or []
        for entity in new_entities:
            if not isinstance(entity, dict) or not isinstance(entity.get("id"), int):
                continue
            entity_id = int(entity["id"])
            previous = by_id.get(entity_id)
            if previous is not None and previous.get("access_hash") and not entity.get("access_hash"):
                entity = {**entity, "access_hash": previous["access_hash"]}
            if previous is not None and previous.get("username") and not entity.get("username"):
                entity = {**entity, "username": previous["username"]}
            by_id[entity_id] = entity
        merged[key] = list(by_id.values())
    return merged
