# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

from collections.abc import Sequence
from typing import Any, TYPE_CHECKING, cast

if TYPE_CHECKING:
    from goygram.client import AppCore

__all__ = ["_DialogIter", "_HistoryIter", "_SearchIter"]


class _HistoryIter:
    __slots__ = ("app", "chat_id", "limit", "batch", "via", "_offset_id", "_left", "_buf", "_started")

    def __init__(self, app: "AppCore", chat_id: int | str, limit: int, batch: int, via: str | None) -> None:
        self.app = app
        self.chat_id = chat_id
        self.limit = int(limit) if limit and int(limit) > 0 else 0
        self.batch = max(1, min(int(batch), 100))
        self.via = via
        self._offset_id = 0
        self._left = self.limit
        self._buf: list[dict[str, Any] | None] = []
        self._started = False

    def __aiter__(self) -> "_HistoryIter":
        return self

    async def _fetch(self) -> list[dict[str, Any] | None]:
        app = self.app
        tr = app.via(self.chat_id, self.via)
        if tr != "mt":
            raise RuntimeError("iter_history requires the mtproto transport")
        mt = app.mt
        if mt is None:
            raise RuntimeError("iter_history requires the mtproto transport")
        peer = await mt.resolve_peer(app.raw_chat(self.chat_id))
        raw = await app.mt_req(
            "messages.getHistory",
            peer=peer,
            offset_id=self._offset_id,
            offset_date=0,
            add_offset=0,
            limit=min(self.batch, self._left) if self._left else self.batch,
            max_id=0,
            min_id=0,
            hash=0,
        )
        res: dict[str, Any] | None = raw.get("result", raw)
        msgs: list[dict[str, Any] | None] | None = res.get("messages") if isinstance(res, dict) else None
        return list(msgs) if isinstance(msgs, list) else []

    async def __anext__(self) -> Any:
        if self._buf:
            item = self._buf.pop(0)
            if self._left:
                self._left -= 1
            return item
        if self._left == 0 and self.limit:
            raise StopAsyncIteration
        msgs = await self._fetch()
        if not msgs:
            raise StopAsyncIteration
        self._started = True
        for m in msgs:
            mid = m.get("id") if isinstance(m, dict) else None
            if mid is not None:
                self._offset_id = int(mid)
        self._buf = list(msgs)
        item = self._buf.pop(0)
        if self._left:
            self._left -= 1
        return item


class _SearchIter:
    __slots__ = ("app", "chat_id", "query", "limit", "batch", "from_user", "_offset_id", "_left", "_buf")

    def __init__(self, app: "AppCore", chat_id: int | str, query: str, limit: int, batch: int, from_user: int | None) -> None:
        self.app = app
        self.chat_id = chat_id
        self.query = query
        self.limit = int(limit) if limit and int(limit) > 0 else 0
        self.batch = max(1, min(int(batch), 100))
        self.from_user = from_user
        self._offset_id = 0
        self._left = self.limit
        self._buf: list[dict[str, Any] | None] = []

    def __aiter__(self) -> "_SearchIter":
        return self

    async def _fetch(self) -> list[dict[str, Any] | None]:
        app = self.app
        mt = app.mt
        if mt is None:
            raise RuntimeError("iter_search requires the mtproto transport")
        peer = await mt.resolve_peer(app.raw_chat(self.chat_id))
        data: dict[str, Any] = {"q": self.query}
        if self.from_user is not None:
            data["from_id"] = await mt.resolve_peer(app.raw_chat(self.from_user))
        raw = await app.mt_req(
            "messages.search",
            peer=peer,
            filter={"_": "inputMessagesFilterEmpty"},
            min_date=0,
            max_date=0,
            offset_id=self._offset_id,
            add_offset=0,
            limit=min(self.batch, self._left) if self._left else self.batch,
            max_id=0,
            min_id=0,
            hash=0,
            **data,
        )
        res: dict[str, Any] | None = raw.get("result", raw)
        msgs: list[dict[str, Any] | None] | None = res.get("messages") if isinstance(res, dict) else None
        return list(msgs) if isinstance(msgs, list) else []

    async def __anext__(self) -> Any:
        if self._buf:
            item = self._buf.pop(0)
            if self._left:
                self._left -= 1
            return item
        if self._left == 0 and self.limit:
            raise StopAsyncIteration
        msgs = await self._fetch()
        if not msgs:
            raise StopAsyncIteration
        for m in msgs:
            mid = m.get("id") if isinstance(m, dict) else None
            if mid is not None:
                self._offset_id = int(mid)
        self._buf = list(msgs)
        item = self._buf.pop(0)
        if self._left:
            self._left -= 1
        return item


class _DialogIter:
    __slots__ = ("app", "limit", "batch", "folder", "_offset_date", "_offset_id", "_offset_peer", "_left", "_buf", "_started")

    def __init__(self, app: "AppCore", limit: int, batch: int, folder: int) -> None:
        self.app = app
        self.limit = int(limit) if limit and int(limit) > 0 else 0
        self.batch = max(1, min(int(batch), 100))
        self.folder = folder
        self._offset_date = 0
        self._offset_id = 0
        self._offset_peer: Any = {"_": "inputPeerEmpty"}
        self._left = self.limit
        self._buf: list[dict[str, Any] | None] = []
        self._started = False

    def __aiter__(self) -> "_DialogIter":
        return self

    async def _fetch(self) -> list[dict[str, Any] | None]:
        app = self.app
        if app.mt is None:
            raise RuntimeError("iter_dialogs requires the mtproto transport")
        raw = await app.mt_req(
            "messages.getDialogs",
            offset_date=self._offset_date,
            offset_id=self._offset_id,
            offset_peer=self._offset_peer,
            folder_id=self.folder,
            exclude_pinned=bool(self._offset_id),
            limit=min(self.batch, self._left) if self._left else self.batch,
            hash=0,
        )
        res: dict[str, Any] | None = raw.get("result", raw)
        dialogs: list[dict[str, Any] | None] | None = res.get("dialogs") if isinstance(res, dict) else None
        if dialogs and isinstance(res, dict):
            last = dialogs[-1]
            if isinstance(last, dict):
                peer: dict[str, Any] = last.get("peer") or {}
                target = peer.get("user_id")
                if "channel_id" in peer:
                    target = -1000000000000 - int(peer["channel_id"])
                elif "chat_id" in peer:
                    target = -int(peer["chat_id"])
                if target is not None:
                    self._offset_peer = await app.mt.resolve_peer(target)
                self._offset_id = int(last.get("top_message") or 0)
                for message in cast(Sequence[dict[str, Any]], res.get("messages") or []):
                    if message.get("id") == self._offset_id and message.get("peer_id") == peer:
                        self._offset_date = int(message.get("date") or 0)
                        break
        return list(dialogs) if isinstance(dialogs, list) else []

    async def __anext__(self) -> Any:
        if self._buf:
            item = self._buf.pop(0)
            if self._left:
                self._left -= 1
            return item
        if self._left == 0 and self.limit:
            raise StopAsyncIteration
        dialogs = await self._fetch()
        if not dialogs:
            raise StopAsyncIteration
        self._started = True
        for d in dialogs:
            if isinstance(d, dict):
                top = d.get("top_message")
                if top is not None:
                    self._offset_id = int(top)
        self._buf = list(dialogs)
        item = self._buf.pop(0)
        if self._left:
            self._left -= 1
        return item
