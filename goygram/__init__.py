# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

from typing import TYPE_CHECKING

from .errors import StopPropagation as StopPropagation

if TYPE_CHECKING:
    from .client import GoyGram as GoyGram
    from .session import Session as Session

__all__ = ["GoyGram", "Session", "StopPropagation"]


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})


def __getattr__(name: str) -> str | type[GoyGram] | type[Session]:
    if name == "GoyGram":
        from .client import GoyGram as app

        globals()[name] = app
        return app
    if name == "Session":
        from .session import Session as session

        globals()[name] = session
        return session
    if name != "__version__":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib.metadata import PackageNotFoundError, version

    try:
        value = version("goygram")
    except PackageNotFoundError:
        value = "0.0.0"
    globals()[name] = value
    return value
