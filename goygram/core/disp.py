# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import asyncio
import inspect
import time as _time
from collections.abc import Awaitable, Callable
from typing import Any

from goygram.logging import get_logger

from goygram.errors import StopPropagation
from goygram.types.obj import Obj

Fn = Callable[["Obj"], Awaitable[Any]]
CbFn = Fn
PollFn = Fn
MemFn = Fn
InlineFn = Fn
Next = Callable[[], Awaitable[None]]
Middleware = Callable[[Obj, Next], Awaitable[None]]

_EVENT_HOOKS: dict[object, str] = {
    "edit": "edit_hook",
    "poll": "poll_hook",
    "cb": "cb_hook",
    "inline": "inline_hook",
    "member": "member_hook",
}


class Disp:
    _middlewares: tuple[Middleware, ...] = ()

    def __init__(self, app: Any, bus: Any) -> None:
        self.app = app
        self.bus = bus
        self.stop_ev = asyncio.Event()
        self.log = get_logger("goygram.disp")
        self._seen: dict[tuple[object, ...], float] = {}
        self._seen_sweep = 0.0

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
        self.stop_ev.set()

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
        self.one = layered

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
        update_hooks = tuple(self.app.update_hook)
        if update_hooks:
            update = Obj(pkt.get("src", "sys"), data, self.app)
            for fn in update_hooks:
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
            handlers = tuple(self.app.hook)
        else:
            hook_name = _EVENT_HOOKS.get(kind)
            if hook_name is None:
                return
            handlers = tuple(getattr(self.app, hook_name))
            if not handlers:
                return
            evt = Obj(pkt.get("src", "sys"), data, self.app)
        for fn in handlers:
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
