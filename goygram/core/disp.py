# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import asyncio
import inspect
import time as _time
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Protocol, cast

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
    def __call__(self, pkt: dict[str, Any], *, _admitted_evt: Obj | None = None) -> CoroutineType[Any, Any, None]: ...


class _ScopedFSM(Protocol):
    def event_scope(self, raw: dict[str, Any]) -> AbstractContextManager[None]: ...


_SEEN_TTL = 300.0
_SEEN_MAX_ENTRIES = 32768
_SEEN_PRUNE_LIMIT = 32
_SEEN_SWEEP_INTERVAL = 15.0
type _LaneKey = int | str | tuple[str, int | str] | None


_EVENT_HOOKS: dict[object, str] = {
    "edit": "edit_hook",
    "poll": "poll_hook",
    "cb": "cb_hook",
    "inline": "inline_hook",
    "member": "member_hook",
    "secret_request": "secret_request_hook",
    "secret_msg": "secret_msg_hook",
    "secret_read": "secret_read_hook",
    "secret_screenshot": "secret_screenshot_hook",
    "secret_update": "secret_update_hook",
    "call_request": "call_request_hook",
    "call_update": "call_update_hook",
    "group_call_update": "group_call_update_hook",
    "group_call_participant": "group_call_participant_hook",
}


def _normalized_id(value: object) -> int | str | None:
    if type(value) is int:
        return value
    if not isinstance(value, str) or not value:
        return None
    digits = value[1:] if value[0] in "+-" else value
    if digits.isascii() and digits.isdecimal():
        try:
            return int(value)
        except ValueError:
            pass
    return value


def _markup_json_value(value: object) -> dict[str, str]:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"\x00bytes": value.hex()}
    raise TypeError("unsupported edit markup value")


def _edit_fingerprint(data: dict[str, Any]) -> tuple[object, ...] | None:
    raw = data.get("raw_update") or data.get("raw")
    message: dict[str, Any] = {}
    if isinstance(raw, dict):
        message = cast(dict[str, Any], raw)
        for key in ("edited_message", "edited_channel_post", "message"):
            if isinstance(nested := message.get(key), dict):
                message = cast(dict[str, Any], nested)
                break
    revision = _normalized_id(data.get("edit_date", message.get("edit_date")))
    text = str(data.get("text", message.get("text", message.get("message", ""))) or "")
    caption = str(data.get("caption", message.get("caption")) or "")
    markup = data.get("reply_markup", message.get("reply_markup"))
    if markup is None:
        return revision, text, caption
    from hashlib import blake2b
    from json import dumps

    try:
        encoded = dumps(markup, sort_keys=True, separators=(",", ":"), default=_markup_json_value).encode("ascii")
    except (TypeError, ValueError, RecursionError):
        return None
    return revision, text, caption, blake2b(encoded, digest_size=16).digest()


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
        self._seen: OrderedDict[tuple[object, ...], float] = OrderedDict()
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
        async def scoped(pkt: dict[str, Any], *, _admitted_evt: Obj | None = None) -> None:
            data: dict[str, Any] | None = pkt.get("data")
            if not isinstance(data, dict):
                await dispatch(pkt, _admitted_evt=_admitted_evt)
                return
            with fsm.event_scope(data):
                await dispatch(pkt, _admitted_evt=_admitted_evt)

        return scoped

    def middleware[M: Middleware](self, fn: M, /) -> M:
        if not self._middlewares:
            self._enable_middleware()
        self._middlewares = (*self._middlewares, fn)
        return fn

    def _dedup_key(self, data: dict[str, Any]) -> tuple[object, ...] | None:
        kind = data.get("kind")
        if kind != "msg":
            if kind == "cb" or kind == "inline":
                qid = _normalized_id(data.get("query_id"))
                if qid is None:
                    qid = _normalized_id(data.get("upd_id"))
                return None if qid is None else (kind, "q", qid)
            if kind != "edit":
                return None
        chat, mid = data.get("chat_id"), data.get("msg_id")
        if type(chat) is not int:
            chat = _normalized_id(chat)
        if type(mid) is not int:
            mid = _normalized_id(mid)
        if chat is None or mid is None:
            return None
        if kind == "edit":
            fingerprint = _edit_fingerprint(data)
            return None if fingerprint is None else (kind, chat, mid, *fingerprint)
        return kind, chat, mid

    def _is_duplicate(self, data: dict[str, Any]) -> bool:
        key = self._dedup_key(data)
        if key is None:
            return False
        now = _time.monotonic()
        seen = self._seen
        if now >= self._seen_sweep:
            for _ in range(_SEEN_PRUNE_LIMIT):
                if not seen or seen[next(iter(seen))] >= now:
                    self._seen_sweep = now + _SEEN_SWEEP_INTERVAL
                    break
                seen.popitem(last=False)
        expires = seen.get(key)
        if expires is not None:
            if expires >= now:
                return True
            del seen[key]
        seen[key] = now + _SEEN_TTL
        if len(seen) > _SEEN_MAX_ENTRIES:
            seen.popitem(last=False)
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
                evt = (
                    data
                    if isinstance(data, Obj)
                    else Obj("sys", data if isinstance(data, dict) else {"kind": "unknown"}, self.app)
                )
            except Exception:
                evt = None
            for fn in handlers:
                try:
                    out = fn(evt, e)
                    if inspect.isawaitable(out):
                        await out
                except Exception as nested:
                    self.log.error("Error handler failure: %r", nested)

    def _enable_middleware(self) -> None:
        process = self.one
        duplicate = self._is_duplicate

        async def layered(pkt: dict[str, Any], *, _admitted_evt: Obj | None = None) -> None:
            if _admitted_evt is not None:
                await Disp.one(self, pkt, _admitted_evt=_admitted_evt)
                return
            data: dict[str, Any] | None = pkt.get("data")
            if not isinstance(data, dict) or data.get("kind") == "err":
                await process(pkt)
                return
            if duplicate(data):
                self.log.debug(
                    "Duplicate update dropped (kind=%s chat=%s msg=%s)",
                    data.get("kind"),
                    data.get("chat_id"),
                    data.get("msg_id"),
                )
                return

            evt = Obj(pkt.get("src", "sys"), data, self.app)

            async def finish() -> None:
                await Disp.one(self, pkt, _admitted_evt=evt)

            await self._through_middleware(evt, finish)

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

    async def one(self, pkt: dict[str, Any], *, _admitted_evt: Obj | None = None) -> None:
        data: dict[str, Any] | None = pkt.get("data")
        if not isinstance(data, dict):
            return
        kind = data.get("kind")
        if kind == "err":
            self.log.warning("Disp error event: %s", data.get("text", ""))
            return
        if _admitted_evt is None and self._is_duplicate(data):
            self.log.debug(
                "Duplicate update dropped (kind=%s chat=%s msg=%s)",
                data.get("kind"),
                data.get("chat_id"),
                data.get("msg_id"),
            )
            return
        evt = _admitted_evt
        update_hooks: list[Fn] = self.app.update_hook
        if update_hooks:
            update_snapshot = update_hooks.snapshot if isinstance(update_hooks, HookList) else tuple(update_hooks)
            src = pkt.get("src", "sys")
            if evt is None:
                evt = Obj(src, data, self.app)
            match = evt.match
            for fn in update_snapshot:
                try:
                    await fn(evt)
                except StopPropagation:
                    return
                except Exception as e:
                    await self._report_error(e, evt)
            if kind != "update":
                evt.match = match
                new_src = pkt.get("src", "sys")
                if new_src != src:
                    evt.src = new_src
        if kind == "update":
            return
        if kind == "msg":
            if evt is None:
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
            if evt is None:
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
        ready: asyncio.Queue[_LaneKey] = asyncio.Queue()
        lanes: dict[_LaneKey, deque[dict[str, Any]]] = {}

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


def _chat_key(pkt: dict[str, Any]) -> _LaneKey:
    data: dict[str, Any] | None = pkt.get("data")
    if not isinstance(data, dict):
        return None
    chat = data.get("chat_id")
    if isinstance(chat, int):
        return chat
    if isinstance(chat, str) and chat:
        try:
            return int(chat)
        except ValueError:
            return chat
    kind = data.get("kind")
    update_type = data.get("update_type")
    if kind == "inline" or update_type in ("chosen_inline_result", "updateBotInlineSend"):
        actor = data.get("from_id")
        try:
            if isinstance(actor, (int, str)):
                return ("inline", int(actor))
        except ValueError:
            pass
    if kind == "poll" or update_type in ("poll_answer", "updateMessagePoll", "updateMessagePollVote"):
        poll = data.get("poll_id")
        if poll is None:
            raw = data.get("raw_update") or data.get("raw")
            if isinstance(raw, dict):
                raw = cast(dict[str, Any], raw)
                if update_type == "poll_answer":
                    answer = raw.get("poll_answer")
                    raw = cast(dict[str, Any], answer) if isinstance(answer, dict) else {}
                poll = raw.get("poll_id")
        if isinstance(poll, (str, int)) and poll != "":
            return ("poll", str(poll))
    if kind == "cb":
        message = data.get("inline_message_id")
        if message is None and update_type == "updateInlineBotCallbackQuery":
            message = data.get("msg_id")
        inline_id = _inline_message_key(message)
        if inline_id:
            return ("inline-callback", inline_id)
    return None


def _inline_message_key(value: object) -> str | None:
    if isinstance(value, str):
        return value.rstrip("=")
    if not isinstance(value, dict):
        return None
    fields = cast(dict[str, object], value)
    constructor = fields.get("_")
    if constructor == "inputBotInlineMessageID":
        fmt = "<iqq"
        names = ("dc_id", "id", "access_hash")
    elif constructor == "inputBotInlineMessageID64":
        fmt = "<iqiq"
        names = ("dc_id", "owner_id", "id", "access_hash")
    else:
        return None
    from base64 import urlsafe_b64encode
    from struct import error, pack

    parts = tuple(fields.get(name) for name in names)
    if not all(type(part) is int for part in parts):
        return None
    try:
        return urlsafe_b64encode(pack(fmt, *parts)).decode("ascii").rstrip("=")
    except error:
        return None
