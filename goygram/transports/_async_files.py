from __future__ import annotations

import asyncio
import io
import os
import secrets
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, BinaryIO, cast


async def disk_call[R](fn: Callable[..., R], /, *args: Any, **kwargs: Any) -> R:
    pending = asyncio.create_task(asyncio.to_thread(fn, *args, **kwargs))
    try:
        return await asyncio.shield(pending)
    except asyncio.CancelledError:
        while not pending.done():
            try:
                await asyncio.shield(pending)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if pending.done() and not pending.cancelled():
            pending.exception()
        raise


@asynccontextmanager
async def open_input_path(path: Path) -> AsyncGenerator[BinaryIO]:
    handle: BinaryIO | None = None

    def open_file() -> BinaryIO:
        nonlocal handle
        handle = path.open("rb")
        return handle

    try:
        yield await disk_call(open_file)
    finally:
        if handle is not None:
            await disk_call(handle.close)


class _Writer:
    def __init__(self, handle: BinaryIO, native: bool = False) -> None:
        self.native = native
        self._handle = handle
        self._memory = type(handle) is io.BytesIO

    async def write(self, data: bytes) -> None:
        if self._memory:
            self._handle.write(data)
        else:
            await disk_call(self._handle.write, data)

    async def write_many(self, chunks: list[bytes]) -> None:
        def write_chunks() -> None:
            for data in chunks:
                self._handle.write(data)

        if self._memory:
            write_chunks()
        else:
            await disk_call(write_chunks)

    async def reset(self) -> None:
        if self.native:
            return

        def clear() -> None:
            self._handle.seek(0)
            self._handle.truncate()

        if self._memory:
            clear()
        else:
            await disk_call(clear)


@asynccontextmanager
async def atomic_output(destination: Any, native: Any = None) -> AsyncGenerator[_Writer]:
    if not isinstance(destination, (str, os.PathLike)):
        yield _Writer(cast(BinaryIO, destination))
        return
    target = Path(os.fsdecode(cast("str | os.PathLike[str] | os.PathLike[bytes]", destination)))
    temporary: Path | None = None
    output: BinaryIO | None = None

    def open_file() -> BinaryIO:
        nonlocal temporary, output
        target.parent.mkdir(parents=True, exist_ok=True)
        if native is not None:
            path = target.parent / (".goygram-" + secrets.token_hex(16))
            result: BinaryIO = native(path, True)
            temporary = path
            output = result
            return result
        handle = NamedTemporaryFile(dir=target.parent, delete=False)
        temporary = Path(handle.name)
        output = cast(BinaryIO, handle)
        return output

    def finish(*, commit: bool) -> None:
        if temporary is None:
            return
        try:
            if output is not None:
                output.close()
            if commit:
                os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)

    try:
        yield _Writer(await disk_call(open_file), native is not None)
    except BaseException:
        await disk_call(finish, commit=False)
        raise
    else:
        await disk_call(finish, commit=True)
