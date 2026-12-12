from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from goygram._client_parts.common import is_filter

if TYPE_CHECKING:
    from contextvars import ContextVar, Token

    from goygram._client_core import AppCore
    from goygram.types.obj import Obj

Fn = Callable[["Obj"], Awaitable[Any]]


class UsingContext:
    __slots__ = ("app", "which", "prev", "token", "route", "resolve")

    def __init__(
        self,
        app: "AppCore",
        which: str,
        route: ContextVar[str | None] | None,
        resolve: Callable[[str], str],
    ) -> None:
        self.app = app
        self.which = which
        self.prev = app.default_transport
        self.token: Token[str | None] | None = None
        self.route = route
        self.resolve = resolve

    async def __aenter__(self) -> "AppCore":
        route = self.route
        if route is None:
            self.prev = self.app.default_transport
            self.app.use(self.which)
        else:
            self.token = route.set(self.resolve(self.which))
        return self.app

    async def __aexit__(self, *exc: Any) -> None:
        route = self.route
        if route is None:
            self.app.default_transport = self.prev
        elif self.token is not None:
            route.reset(self.token)
            self.token = None


class HandlerGroup:
    __slots__ = ("app", "name", "_members")

    def __init__(self, app: "AppCore", name: str) -> None:
        self.app = app
        self.name = name
        self._members: dict[str, list[Fn]] = {
            "hook": [],
            "edit_hook": [],
            "cb_hook": [],
            "inline_hook": [],
            "poll_hook": [],
            "member_hook": [],
            "update_hook": [],
        }

    _names = {
        "on_msg": "hook",
        "on_edit": "edit_hook",
        "on_cb": "cb_hook",
        "on_inline": "inline_hook",
        "on_poll": "poll_hook",
        "on_member": "member_hook",
        "on_update": "update_hook",
    }

    def __getattr__(self, item: str) -> Any:
        if item.startswith("_"):
            raise AttributeError(item)
        key = self._names.get(item)
        if key is None:
            raise AttributeError(item)
        target = self._members[key]

        def _wrap(fn: Fn) -> Fn:
            if is_filter(fn):
                raise TypeError("pass filters via filt= keyword")
            target.append(fn)
            host = getattr(self.app, key)
            host.append(fn)
            return fn

        return _wrap

    def disable(self) -> None:
        for hooks in self._members.values():
            for fn in hooks:
                for host in self._hosts():
                    try:
                        host.remove(fn)
                    except ValueError:
                        pass

    def enable(self) -> None:
        for key, hooks in self._members.items():
            host = getattr(self.app, key)
            for fn in hooks:
                if fn not in host:
                    host.append(fn)

    def clear(self) -> None:
        self.disable()
        for hooks in self._members.values():
            hooks.clear()

    def _hosts(self) -> list[list[Fn]]:
        return [getattr(self.app, key) for key in self._members]
