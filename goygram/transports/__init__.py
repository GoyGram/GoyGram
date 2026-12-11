# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .botapi import BotNet as BotNet
    from .mtproto import MTNet as MTNet

__all__ = ["BotNet", "MTNet"]


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})


def __getattr__(name: str) -> type[BotNet] | type[MTNet]:
    if name == "BotNet":
        from .botapi import BotNet as bot

        globals()[name] = bot
        return bot
    if name == "MTNet":
        from .mtproto import MTNet as mt

        globals()[name] = mt
        return mt
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
