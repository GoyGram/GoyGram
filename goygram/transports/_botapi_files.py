from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, BinaryIO

if TYPE_CHECKING:
    from aiohttp.abc import AbstractStreamWriter
    from aiohttp.payload import Payload


@dataclass(frozen=True, slots=True)
class PathUpload:
    path: Path
    filename: str
    content_type: str = "application/octet-stream"

    def payload(self) -> Payload:
        from aiohttp.payload import Payload

        upload = self

        class FilePayload(Payload):
            def decode(self, encoding: str = "utf-8", errors: str = "strict") -> str:
                raise TypeError("a streamed Bot API upload cannot be decoded as text")

            async def as_bytes(self, encoding: str = "utf-8", errors: str = "strict") -> bytes:
                raise TypeError("a streamed Bot API upload cannot be buffered")

            async def write(self, writer: AbstractStreamWriter) -> None:
                await self.write_with_length(writer, None)

            async def write_with_length(self, writer: AbstractStreamWriter, content_length: int | None) -> None:
                reader = _Reader(upload.path)
                remaining = content_length
                try:
                    while remaining is None or remaining > 0:
                        read_size = 65536 if remaining is None else min(65536, remaining)
                        chunk = await asyncio.to_thread(reader.read, read_size)
                        if not chunk:
                            break
                        await writer.write(chunk)
                        if remaining is not None:
                            remaining -= len(chunk)
                finally:
                    await asyncio.shield(asyncio.to_thread(reader.close))

        return FilePayload(upload.path, filename=upload.filename, content_type=upload.content_type)


class _Reader:
    __slots__ = ("_path", "_lock", "_handle", "_closed")

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = Lock()
        self._handle: BinaryIO | None = None
        self._closed = False

    def read(self, size: int) -> bytes:
        with self._lock:
            if self._closed:
                return b""
            if self._handle is None:
                self._handle = self._path.open("rb")
            return self._handle.read(size)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._handle is not None:
                self._handle.close()
                self._handle = None
