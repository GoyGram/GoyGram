from __future__ import annotations

import re as _re
from collections.abc import Callable, Sequence
from typing import Any, Protocol, cast


_INPUT_PEER_CHANNEL = 0x27BCBBFC


def inline_dc(obj: Any) -> int | None:
    if isinstance(obj, dict):
        obj = cast(dict[str, Any], obj)
        if isinstance(obj.get("dc_id"), int) and "InlineMessageID" in str(obj.get("_") or ""):
            return int(obj["dc_id"])
        for value in obj.values():
            if not isinstance(value, (dict, list, tuple)):
                continue
            found = inline_dc(value)
            if found is not None:
                return found
    elif isinstance(obj, (list, tuple)):
        for value in cast(Sequence[object], obj):
            if not isinstance(value, (dict, list, tuple)):
                continue
            found = inline_dc(value)
            if found is not None:
                return found
    return None


def peer_channel_id(peer: Any) -> int | None:
    if isinstance(peer, int) and peer < -1000000000000:
        return peer
    if isinstance(peer, (bytes, bytearray, memoryview)):
        raw = bytes(cast(Sequence[int], peer))
        if len(raw) >= 12 and int.from_bytes(raw[:4], "little") == _INPUT_PEER_CHANNEL:
            return -1000000000000 - int.from_bytes(raw[4:12], "little", signed=True)
    return None


def parse_migrate(exc: BaseException) -> tuple[str, int] | None:
    text = str(exc).upper()
    match = _re.search(r"(USER|PHONE|NETWORK)_MIGRATE_(\d+)", text)
    if match:
        return ("home", int(match.group(2)))
    match = _re.search(r"(FILE|STATS)_MIGRATE_(\d+)", text)
    if match:
        return ("export", int(match.group(2)))
    return None


class _PeerCodec(Protocol):
    def serialize_constructor(self, name: str, args: dict[str, Any]) -> bytes: ...


def resolve_cached_peer(
    obj: dict[str, Any],
    entities: dict[tuple[str, int], dict[str, Any]],
    usernames: dict[str, dict[str, Any]],
    self_id: int | None,
    touch: Callable[[tuple[str, int]], None],
    require_codec: Callable[[], _PeerCodec],
) -> bytes:
    chat_id = obj.get("chat_id") or obj.get("peer")
    access_hash = obj.get("access_hash", 0)
    if chat_id is None:
        return bytes(require_codec().serialize_constructor("inputPeerSelf", {}))
    if isinstance(chat_id, bytes):
        return chat_id
    if isinstance(chat_id, str):
        if chat_id in ("self", "me"):
            return bytes(require_codec().serialize_constructor("inputPeerSelf", {}))
        if chat_id.lstrip("-").isdigit():
            chat_id = int(chat_id)
        else:
            entity = usernames.get(chat_id.lstrip("@").casefold())
            if entity is None:
                raise ValueError("username peer requires explicit entity resolution")
            chat_id = int(entity["id"])
            access_hash = entity.get("access_hash", 0)
            if entity.get("_") in {"channel", "channelForbidden"}:
                chat_id = -1000000000000 - chat_id
    if isinstance(chat_id, int):
        if chat_id == 0:
            return bytes(require_codec().serialize_constructor("inputPeerSelf", {}))
        if chat_id > 0:
            if chat_id == self_id:
                return bytes(require_codec().serialize_constructor("inputPeerSelf", {}))
            entity = entities.get(("user", chat_id))
            if entity is not None:
                access_hash = access_hash or entity.get("access_hash", 0)
                touch(("user", chat_id))
            if not access_hash:
                raise ValueError("user peer requires a non-zero access_hash")
            return bytes(
                require_codec().serialize_constructor(
                    "inputPeerUser", {"user_id": chat_id, "access_hash": int(access_hash)}
                )
            )
        raw = -chat_id
        if raw > 1000000000000:
            channel_id = raw - 1000000000000
            entity = entities.get(("chat", channel_id))
            if entity is not None:
                access_hash = access_hash or entity.get("access_hash", 0)
                touch(("chat", channel_id))
            if not access_hash:
                raise ValueError("channel peer requires a non-zero access_hash")
            return bytes(
                require_codec().serialize_constructor(
                    "inputPeerChannel", {"channel_id": channel_id, "access_hash": int(access_hash)}
                )
            )
        return bytes(require_codec().serialize_constructor("inputPeerChat", {"chat_id": raw}))
    return bytes(require_codec().serialize_constructor("inputPeerSelf", {}))
