# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import asyncio
import inspect
import time as _time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Protocol

from goygram.core._hooks import HookList as HookList
from goygram.logging import get_logger

from goygram.errors import StopPropagation
from goygram.types.obj import Obj

if TYPE_CHECKING:
    from contextlib import AbstractContextManager
    from types import CoroutineType

Fn = Callable[["Obj"], Awaitable[Any]]
CbFn = Fn
PollFn = Fn
MemFn = Fn
InlineFn = Fn
Next = Callable[[], Awaitable[None]]
Middleware = Callable[[Obj, Next], Awaitable[None]]

class _Dispatch(Protocol):
    def __call__(self, pkt: dict[str, Any]) -> CoroutineType[Any, Any, None]: ...


class _ScopedFSM(Protocol):
    def event_scope(self, raw: dict[str, Any]) -> AbstractContextManager[None]: ...


_EVENT_HOOKS: dict[object, str] = {
    "edit": "edit_hook",
    "poll": "poll_hook",
    "cb": "cb_hook",
    "inline": "inline_hook",
    "member": "member_hook",
}


class _PoolRun:
    def __init__(self) -> None:
        self.tasks: set[asyncio.Task[Any]] = set()
        self.closing: set[asyncio.Task[Any]] = set()
        self.done = asyncio.Event()


class Disp:
    _pool: _PoolRun | None = None
    _async_fsm: _ScopedFSM | None = None
    _middlewares: tuple[Middleware, ...] = ()

    def __init__(self, app: Any, bus: Any, *, workers: int = 1, max_pending: int = 0) -> None:
        if type(workers) is not int or workers < 1:
            raise ValueError("dispatch workers must be a positive integer")
        if type(max_pending) is not int or (max_pending and max_pending < workers):
            raise ValueError("dispatch max_pending must be zero or at least the worker count")
        self.app = app
        self.bus = bus
        self.stop_ev = asyncio.Event()
        self.log = get_logger("goygram.disp")
        self._seen: dict[tuple[object, ...], float] = {}
        self._seen_sweep = 0.0
        if workers > 1:
            self._workers = workers
            self._max_pending = max_pending or max(16, 4 * workers)
            self.consume = self._consume_parallel
        fsm = getattr(app, "fsm", None)
        if fsm is not None and fsm.is_async:
            self._async_fsm = fsm
            self.one = self._state_scope(self.one, fsm)

    @staticmethod
    def _state_scope(dispatch: _Dispatch, fsm: _ScopedFSM) -> _Dispatch:
        async def scoped(pkt: dict[str, Any]) -> None:
            data: dict[str, Any] | None = pkt.get("data")
            if not isinstance(data, dict):
                await dispatch(pkt)
                return
            with fsm.event_scope(data):
                await dispatch(pkt)
        return scoped

    def middleware[M: Middleware](self, fn: M, /) -> M:
        if not self._middlewares:
            self._enable_middleware()
        self._middlewares = (*self._middlewares, fn)
        return fn

    def _dedup_key(self, data: dict[str, Any]) -> tuple[object, ...] | None:
        kind = data.get("kind")
        if kind not in {"msg", "edit", "cb", "inline"}:
            return None
        if kind in {"cb", "inline"}:
            qid = data.get("query_id") or data.get("upd_id")
            if qid is None:
                return None
            return (kind, "q", str(qid))
        chat = data.get("chat_id")
        mid = data.get("msg_id")
        if chat is None or mid is None:
            return None
        if kind == "edit":
            raw: dict[str, Any] = data.get("raw_update") or data.get("raw") or {}
            message: dict[str, Any] = raw.get("message") or raw.get("edited_message") or raw.get("edited_channel_post") or {}
            revision = data.get("edit_date", message.get("edit_date"))
            return (kind, int(chat), int(mid), str(data.get("text", "")), revision)
        return (kind, int(chat), int(mid))

    def _is_duplicate(self, data: dict[str, Any]) -> bool:
        key = self._dedup_key(data)
        if key is None:
            return False
        now = _time.monotonic()
        if now - self._seen_sweep > 300.0:
            for k in [k for k, ts in self._seen.items() if now - ts > 300.0]:
                del self._seen[k]
            self._seen_sweep = now
        if key in self._seen:
            return True
        self._seen[key] = now
        return False

    async def close(self) -> None:
        pool = self._pool
        if pool is not None and (current := asyncio.current_task()) is not None and current in pool.tasks:
            pool.closing.add(current)
        self.stop_ev.set()
        if pool is not None and not pool.closing:
            await pool.done.wait()

    async def _report_error(self, e: Exception, data: Obj | dict[str, Any] | None) -> None:
        self.log.error("Handler failure: %r", e)
        try:
            self.bus.q.put_nowait({"src": "sys", "data": {"kind": "err", "src": "disp", "text": repr(e)}})
        except asyncio.QueueFull:
            pass
        handlers = getattr(self.app, "_error_handlers", None) or ()
        if handlers:
            try:
                evt = data if isinstance(data, Obj) else Obj("sys", data if isinstance(data, dict) else {"kind": "unknown"}, self.app)
            except Exception:
                evt = None
            for fn in handlers:
                try:
                    out = fn(evt, e)
                    if asyncio.iscoroutine(out) or inspect.iscoroutinefunction(fn):
                        await out
                except Exception as nested:
                    self.log.error("Error handler failure: %r", nested)

    def _enable_middleware(self) -> None:
        from contextvars import ContextVar

        admitted = ContextVar[dict[str, Any] | None]("goygram_dispatch_admitted", default=None)
        process = self.one
        duplicate = self._is_duplicate

        def skip_admitted(data: dict[str, Any]) -> bool:
            if admitted.get() is data:
                admitted.set(None)
                return False
            return duplicate(data)

        async def layered(pkt: dict[str, Any]) -> None:
            data: dict[str, Any] | None = pkt.get("data")
            if not isinstance(data, dict) or data.get("kind") == "err":
                await process(pkt)
                return
            if duplicate(data):
                self.log.debug("Duplicate update dropped (kind=%s chat=%s msg=%s)", data.get("kind"), data.get("chat_id"), data.get("msg_id"))
                return

            async def finish() -> None:
                token = admitted.set(data)
                try:
                    await process(pkt)
                finally:
                    admitted.reset(token)

            await self._through_middleware(Obj(pkt.get("src", "sys"), data, self.app), finish)

        self._is_duplicate = skip_admitted
        fsm = self._async_fsm
        self.one = self._state_scope(layered, fsm) if fsm is not None else layered

    async def _through_middleware(self, evt: Obj, finish: Next) -> None:
        layers = self._middlewares

        async def run(index: int) -> None:
            if index == len(layers):
                await finish()
                return
            available = True

            async def call_next() -> None:
                nonlocal available
                if not available:
                    raise RuntimeError("Middleware continuation is only usable once, inside the middleware call")
                available = False
                await run(index + 1)

            try:
                await layers[index](evt, call_next)
            finally:
                available = False

        try:
            await run(0)
        except StopPropagation:
            return
        except Exception as e:
            await self._report_error(e, evt)

    async def one(self, pkt: dict[str, Any]) -> None:
        data: dict[str, Any] | None = pkt.get("data")
        if not isinstance(data, dict):
            return
        kind = data.get("kind")
        if kind == "err":
            self.log.warning("Disp error event: %s", data.get("text", ""))
            return
        if self._is_duplicate(data):
            self.log.debug("Duplicate update dropped (kind=%s chat=%s msg=%s)", data.get("kind"), data.get("chat_id"), data.get("msg_id"))
            return
        update_hooks: list[Fn] = self.app.update_hook
        if update_hooks:
            update_snapshot = update_hooks.snapshot if isinstance(update_hooks, HookList) else tuple(update_hooks)
            update = Obj(pkt.get("src", "sys"), data, self.app)
            for fn in update_snapshot:
                try:
                    await fn(update)
                except StopPropagation:
                    return
                except Exception as e:
                    await self._report_error(e, update)
        if kind == "update":
            return
        if kind == "msg":
            evt = Obj(pkt.get("src", "sys"), data, self.app)
            await self.app._conv_dispatch(evt)
            handlers: list[Fn] = self.app.hook
            snapshot = handlers.snapshot if isinstance(handlers, HookList) else tuple(handlers)
        else:
            hook_name = _EVENT_HOOKS.get(kind)
            if hook_name is None:
                return
            handlers = getattr(self.app, hook_name)
            if not handlers:
                return
            snapshot = handlers.snapshot if isinstance(handlers, HookList) else tuple(handlers)
            evt = Obj(pkt.get("src", "sys"), data, self.app)
        for fn in snapshot:
            try:
                await fn(evt)
            except StopPropagation:
                return
            except Exception as e:
                await self._report_error(e, evt)

    async def consume(self) -> None:
        while not self.stop_ev.is_set():
            try:
                pkt = await self.bus.fetch()
                await self.one(pkt)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                await self._report_error(e, None)


    async def _consume_parallel(self) -> None:
        pending = asyncio.BoundedSemaphore(self._max_pending)
        ready: asyncio.Queue[int | str | None] = asyncio.Queue()
        lanes: dict[int | str | None, deque[dict[str, Any]]] = {}

        async def submit() -> None:
            while not self.stop_ev.is_set():
                await pending.acquire()
                try:
                    pkt = await self.bus.fetch()
                    chat = _chat_key(pkt)
                except asyncio.CancelledError:
                    pending.release()
                    raise
                except Exception as e:
                    pending.release()
                    await self._report_error(e, None)
                    continue
                lane = lanes.get(chat)
                if lane is None:
                    lanes[chat] = deque((pkt,))
                    ready.put_nowait(chat)
                else:
                    lane.append(pkt)

        async def worker() -> None:
            while not self.stop_ev.is_set():
                chat = await ready.get()
                lane = lanes[chat]
                pkt = lane.popleft()
                try:
                    await self.one(pkt)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    await self._report_error(e, None)
                finally:
                    pending.release()
                    if lane:
                        ready.put_nowait(chat)
                    else:
                        del lanes[chat]

        if self._pool is not None:
            raise RuntimeError("the dispatcher is already consuming")
        pool = self._pool = _PoolRun()
        try:
            async with asyncio.TaskGroup() as group:
                for i in range(self._workers):
                    pool.tasks.add(group.create_task(worker(), name=f"goygram-dispatch-{i}"))
                pool.tasks.add(group.create_task(submit(), name="goygram-dispatch-reader"))
                pool.tasks.add(group.create_task(self.stop_ev.wait(), name="goygram-dispatch-stop"))
                try:
                    await asyncio.wait(pool.tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in pool.tasks - pool.closing:
                        task.cancel()
        finally:
            self._pool = None
            pool.done.set()


def _chat_key(pkt: dict[str, Any]) -> int | str | None:
    data: dict[str, Any] | None = pkt.get("data")
    if not isinstance(data, dict):
        return None
    chat = data.get("chat_id")
    if isinstance(chat, int):
        return chat
    if isinstance(chat, str):
        try:
            return int(chat)
        except ValueError:
            return chat
    return None
