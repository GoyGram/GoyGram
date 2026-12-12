# CopyLeft 2026 github.com/sepiol026-wq | telegram:@samsepi026-wq. Licensed under AGPLv3.
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Protocol, cast
from weakref import WeakKeyDictionary, WeakValueDictionary

if TYPE_CHECKING:
    from goygram.types.obj import Obj


class StateItem:
    __slots__ = ('state', 'data', 'expiry')

    def __init__(self, state: str, data: dict[str, Any] | None = None, expiry: float = 0.0) -> None:
        self.state = state
        self.data = data if data is not None else {}
        self.expiry = expiry


StateKey = tuple[int, int]


class AsyncStorage(Protocol):
    async def get(self, key: StateKey) -> StateItem | None: ...

    async def set(self, key: StateKey, item: StateItem) -> None: ...

    async def update_data(self, key: StateKey, data: dict[str, Any]) -> dict[str, Any] | None: ...

    async def clear(self, key: StateKey) -> None: ...


class _StateEpoch:
    __slots__ = ("revision", "__weakref__")

    def __init__(self) -> None:
        self.revision = 0


class _StateRead:
    __slots__ = ("key", "epoch", "lock", "revision", "value", "expiry")

    def __init__(self, key: StateKey, epoch: _StateEpoch) -> None:
        self.key = key
        self.epoch = epoch
        self.lock = asyncio.Lock()
        self.revision = -1
        self.value: str | None = None
        self.expiry = 0.0

    def current(self) -> str | None:
        return self.value if self.value is not None and self.expiry > time.time() else None


class _StateScope:
    __slots__ = ("raw", "reads")

    def __init__(self, raw: dict[str, Any]) -> None:
        self.raw: dict[str, Any] | None = raw
        self.reads: dict[StateKey, _StateRead] = {}


class FSMEngine:
    def __init__(
        self,
        ttl: float = 3600.0,
        *,
        backend: Any | None = None,
        storage: AsyncStorage | None = None,
        on_change: Callable[[list[dict[str, Any]]], Any] | None = None,
    ) -> None:
        if storage is not None and (backend is not None or on_change is not None):
            raise ValueError("AsyncStorage cannot be combined with snapshot persistence")
        self._states: dict[StateKey, StateItem] = {}
        self._storage = storage
        merge = getattr(storage, "merge_state", None)
        cas = getattr(storage, "compare_and_swap", None)
        self._merge_state = cast(
            Callable[[StateKey, str, dict[str, Any], float], Awaitable[None]], merge
        ) if callable(merge) else None
        self._cas_state = cast(
            Callable[[StateKey, StateItem | None, StateItem | None], Awaitable[bool]], cas
        ) if callable(cas) else None
        self._event_epochs: WeakValueDictionary[StateKey, _StateEpoch] | None = (
            WeakValueDictionary() if storage is not None else None
        )
        self._event_reads: WeakKeyDictionary[Obj, _StateRead] | None = (
            WeakKeyDictionary() if storage is not None else None
        )
        self._event_context: ContextVar[_StateScope | None] | None = (
            ContextVar("goygram_fsm_event", default=None) if storage is not None else None
        )
        self._ttl = ttl
        self._backend = backend
        self._on_change = on_change
        self._task: asyncio.Task[None] | None = None
        self._stop_ev = asyncio.Event()
        self.restore(self._backend.load() if self._backend is not None else [])

    def snapshot(self) -> list[dict[str, Any]]:
        now = time.time()
        return [
            {
                "chat_id": chat_id,
                "user_id": user_id,
                "state": item.state,
                "data": item.data.copy(),
                "expiry": item.expiry,
            }
            for (chat_id, user_id), item in self._states.items()
            if item.expiry > now
        ]

    def restore(self, snapshot: Any) -> None:
        self._states.clear()
        if type(snapshot) is not list:
            return
        now = time.time()
        for item in cast(list[object], snapshot):
            if type(item) is not dict:
                continue
            item = cast(dict[str, Any], item)
            try:
                chat_id = int(item["chat_id"])
                user_id = int(item["user_id"])
                state = str(item["state"])
                expiry = float(item["expiry"])
            except (KeyError, TypeError, ValueError):
                continue
            data = item.get("data", {})
            if expiry > now and type(data) is dict:
                self._states[(chat_id, user_id)] = StateItem(state, cast(dict[str, Any], data).copy(), expiry)

    @property
    def is_async(self) -> bool:
        return self._storage is not None

    def _require_memory(self) -> None:
        if self._storage is not None:
            raise RuntimeError("use the asynchronous FSM methods with AsyncStorage")

    def _changed(self) -> None:
        if self._backend is None and self._on_change is None:
            return
        snap = self.snapshot()
        if self._backend is not None:
            self._backend.save(snap)
        if self._on_change is not None:
            self._on_change(snap)

    def set(self, chat_id: int | str, user_id: int | str, state: str, data: dict[str, Any] | None = None, ttl: float | None = None) -> None:
        self._require_memory()
        key = (int(chat_id), int(user_id))
        existing = self._states.get(key)
        now = time.time()
        exp = now + (ttl if ttl is not None else self._ttl)
        if existing is not None and existing.expiry > now:
            if data is not None:
                existing.data.update(data)
            existing.state = str(state)
            existing.expiry = exp
        else:
            self._states[key] = StateItem(str(state), dict(data) if data is not None else {}, exp)
        self._changed()

    def get(self, chat_id: int | str, user_id: int | str) -> str | None:
        self._require_memory()
        key = (int(chat_id), int(user_id))
        item = self._states.get(key)
        if item is None:
            return None
        if time.time() > item.expiry:
            del self._states[key]
            self._changed()
            return None
        return item.state

    def get_data(self, chat_id: int | str, user_id: int | str) -> dict[str, Any] | None:
        self._require_memory()
        key = (int(chat_id), int(user_id))
        item = self._states.get(key)
        if item is None:
            return None
        if time.time() > item.expiry:
            del self._states[key]
            self._changed()
            return None
        return item.data.copy()

    def clear(self, chat_id: int | str, user_id: int | str) -> None:
        self._require_memory()
        if self._states.pop((int(chat_id), int(user_id)), None) is not None:
            self._changed()

    async def _load_item(self, key: StateKey) -> StateItem | None:
        storage = self._storage
        if storage is None:
            return self._states.get(key)
        item = await storage.get(key)
        return item if item is not None and item.expiry > time.time() else None

    @contextmanager
    def event_scope(self, raw: dict[str, Any]) -> Generator[None]:
        context = self._event_context
        if context is None:
            yield
            return
        outer = context.get()
        if outer is not None and outer.raw is raw:
            yield
            return
        scope = _StateScope(raw)
        token = context.set(scope)
        try:
            yield
        finally:
            scope.raw = None
            scope.reads.clear()
            context.reset(token)

    def _event_read(self, event: Obj, key: StateKey) -> _StateRead:
        epochs = self._event_epochs
        context = self._event_context
        events = self._event_reads
        if epochs is None or context is None or events is None:
            raise RuntimeError("async FSM event cache is not configured")
        scope = context.get()
        reads = scope.reads if scope is not None and scope.raw is event.raw else None
        read = reads.get(key) if reads is not None else events.get(event)
        if read is not None and read.key == key:
            return read
        epoch = epochs.get(key)
        if epoch is None:
            epoch = epochs[key] = _StateEpoch()
        read = _StateRead(key, epoch)
        if reads is not None:
            reads[key] = read
        else:
            events[event] = read
        return read

    def _invalidate_event_state(self, key: StateKey) -> None:
        epochs = self._event_epochs
        if epochs is not None and (epoch := epochs.get(key)) is not None:
            epoch.revision += 1

    async def aget_event_state(self, event: Obj, key: StateKey) -> str | None:
        if self._storage is None:
            return self.get(*key)
        read = self._event_read(event, key)
        if read.revision == read.epoch.revision:
            return read.current()
        async with read.lock:
            while read.revision != (revision := read.epoch.revision):
                item = await self._load_item(key)
                if revision == read.epoch.revision:
                    read.value = item.state if item is not None else None
                    read.expiry = item.expiry if item is not None else 0.0
                    read.revision = revision
            return read.current()

    async def aset(
        self, chat_id: int | str, user_id: int | str, state: str,
        data: dict[str, Any] | None = None, ttl: float | None = None,
    ) -> None:
        storage = self._storage
        if storage is None:
            self.set(chat_id, user_id, state, data, ttl)
            return
        key = (int(chat_id), int(user_id))
        duration = ttl if ttl is not None else self._ttl
        new_state = str(state)
        patch = dict(data) if data is not None else {}
        if self._merge_state is not None:
            await self._merge_state(key, new_state, patch, duration)
        else:
            cas = self._cas_state
            while True:
                item = await self._load_item(key)
                merged = {**(item.data if item is not None else {}), **patch}
                replacement = StateItem(new_state, merged, time.time() + duration)
                if cas is None:
                    await storage.set(key, replacement)
                    break
                if await cas(key, item, replacement):
                    break
                await asyncio.sleep(0)
        self._invalidate_event_state(key)

    async def aget(self, chat_id: int | str, user_id: int | str) -> str | None:
        if self._storage is None:
            return self.get(chat_id, user_id)
        item = await self._load_item((int(chat_id), int(user_id)))
        return item.state if item is not None else None

    async def aget_data(self, chat_id: int | str, user_id: int | str) -> dict[str, Any] | None:
        if self._storage is None:
            return self.get_data(chat_id, user_id)
        item = await self._load_item((int(chat_id), int(user_id)))
        return item.data.copy() if item is not None else None

    async def aupdate_data(
        self, chat_id: int | str, user_id: int | str, data: dict[str, Any]
    ) -> dict[str, Any] | None:
        storage = self._storage
        key = (int(chat_id), int(user_id))
        if storage is not None:
            updated = await storage.update_data(key, data)
            return updated.copy() if updated is not None else None
        if self.get(*key) is None:
            return None
        item = self._states[key]
        item.data.update(data)
        self._changed()
        return item.data.copy()

    async def aclear(self, chat_id: int | str, user_id: int | str) -> None:
        storage = self._storage
        if storage is None:
            self.clear(chat_id, user_id)
            return
        key = (int(chat_id), int(user_id))
        await storage.clear(key)
        self._invalidate_event_state(key)

    async def start(self) -> None:
        if self._storage is not None:
            return
        self._stop_ev.clear()
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._cleanup_loop())

    async def stop(self) -> None:
        self._stop_ev.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self._states.clear()

    async def _cleanup_loop(self) -> None:
        batch = 1000
        while not self._stop_ev.is_set():
            await asyncio.sleep(600)
            if self._stop_ev.is_set():
                break
            stale: list[tuple[int, int]] = []
            now = time.time()
            for key, item in self._states.items():
                if now > item.expiry:
                    stale.append(key)
                    if len(stale) >= batch:
                        break
            for key in stale:
                self._states.pop(key, None)
            if stale:
                self._changed()
            if len(stale) >= batch:
                await asyncio.sleep(0)

    def __len__(self) -> int:
        return len(self._states)
