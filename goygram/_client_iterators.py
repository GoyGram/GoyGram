# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from typing import Any, TYPE_CHECKING, cast

if TYPE_CHECKING:
    from goygram._client_core import AppCore

__all__ = ["_DialogIter", "_HistoryIter", "_SearchIter"]


def _rows(res: Any, key: str) -> list[dict[str, Any] | None]:
    data = cast(dict[str, Any], res).get(key) if isinstance(res, dict) else None
    return cast(list[dict[str, Any] | None], data) if isinstance(data, list) else []


class _MessageIter(ABC):
    __slots__ = ("app", "chat_id", "limit", "batch", "_offset_id", "_left", "_buf", "_done")

    def __init__(self, app: AppCore, chat_id: int | str, limit: int, batch: int) -> None:
        self.app = app
        self.chat_id = chat_id
        self.limit = int(limit) if limit and int(limit) > 0 else 0
        self.batch = max(1, min(int(batch), 100))
        self._offset_id = 0
        self._left = self.limit
        self._buf: deque[dict[str, Any] | None] = deque()
        self._done = False

    def __aiter__(self) -> _MessageIter:
        return self

    @abstractmethod
    async def _fetch(self) -> Any: ...

    async def __anext__(self) -> Any:
        if self.limit and not self._left:
            raise StopAsyncIteration
        if not self._buf:
            if self._done:
                raise StopAsyncIteration
            res = await self._fetch()
            msgs = _rows(res, "messages")
            if not msgs:
                self._done = True
                raise StopAsyncIteration
            cursor = next((int(m["id"]) for m in reversed(msgs) if isinstance(m, dict) and m.get("id") is not None), 0)
            if self._offset_id and (cursor <= 0 or cursor >= self._offset_id):
                self._done = True
                raise StopAsyncIteration
            self._offset_id = cursor
            self._done = cursor <= 0 or res.get("_") == "messages.messages"
            self._buf.extend(msgs)
        if self.limit:
            self._left -= 1
        return self._buf.popleft()


class _HistoryIter(_MessageIter):
    __slots__ = ("via",)

    def __init__(self, app: AppCore, chat_id: int | str, limit: int, batch: int, via: str | None) -> None:
        super().__init__(app, chat_id, limit, batch)
        self.via = via

    async def _fetch(self) -> Any:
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
        return raw.get("result", raw)


class _SearchIter(_MessageIter):
    __slots__ = ("query", "from_user")

    def __init__(
        self, app: AppCore, chat_id: int | str, query: str, limit: int, batch: int, from_user: int | None
    ) -> None:
        super().__init__(app, chat_id, limit, batch)
        self.query = query
        self.from_user = from_user

    async def _fetch(self) -> Any:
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
        return raw.get("result", raw)


class _DialogIter:
    __slots__ = (
        "app",
        "limit",
        "batch",
        "folder",
        "_offset_date",
        "_offset_id",
        "_offset_peer",
        "_left",
        "_buf",
        "_done",
        "_seen",
    )

    def __init__(self, app: "AppCore", limit: int, batch: int, folder: int) -> None:
        self.app = app
        self.limit = int(limit) if limit and int(limit) > 0 else 0
        self.batch = max(1, min(int(batch), 100))
        self.folder = folder
        self._offset_date = 0
        self._offset_id = 0
        self._offset_peer: Any = {"_": "inputPeerEmpty"}
        self._left = self.limit
        self._buf: deque[dict[str, Any] | None] = deque()
        self._done = False
        self._seen: set[tuple[int, int, int]] = set()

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
        res = raw.get("result", raw)
        dialogs = _rows(res, "dialogs")
        if not dialogs:
            self._done = True
            return []
        self._done = res.get("_") == "messages.dialogs"
        for last in reversed(dialogs):
            if not isinstance(last, dict) or not last.get("top_message"):
                continue
            raw_peer: object = last.get("peer")
            if not isinstance(raw_peer, dict):
                continue
            peer = cast(dict[str, Any], raw_peer)
            target = peer.get("user_id")
            if "channel_id" in peer:
                target = -1000000000000 - int(peer["channel_id"])
            elif "chat_id" in peer:
                target = -int(peer["chat_id"])
            if target is None:
                continue
            offset_id = int(last["top_message"])
            offset_date = self._offset_date
            for message in _rows(res, "messages"):
                if isinstance(message, dict) and message.get("id") == offset_id and message.get("peer_id") == peer:
                    offset_date = int(message.get("date") or 0)
                    break
            cursor = (offset_date, offset_id, int(target))
            if cursor in self._seen:
                self._done = True
                return []
            if not self._done:
                self._seen.add(cursor)
                self._offset_peer = await app.mt.resolve_peer(target)
                self._offset_date = offset_date
                self._offset_id = offset_id
            return dialogs
        self._done = True
        return dialogs

    async def __anext__(self) -> Any:
        if self.limit and not self._left:
            raise StopAsyncIteration
        if not self._buf:
            if self._done:
                raise StopAsyncIteration
            dialogs = await self._fetch()
            if not dialogs:
                raise StopAsyncIteration
            self._buf.extend(dialogs)
        if self.limit:
            self._left -= 1
        return self._buf.popleft()
