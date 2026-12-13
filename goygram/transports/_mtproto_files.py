from __future__ import annotations

import asyncio
import hashlib
import inspect
import io
import os
import secrets
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any, Protocol, cast

from goygram.errors import ConnectionClosedError, FileReferenceExpiredError
from goygram.transports._async_files import atomic_output, disk_call, open_input_path


class _Call(Protocol):
    def __call__(self, act: str, /, **kw: Any) -> Awaitable[dict[str, Any]]: ...


async def file_call(call: _Call, method: str, **fields: Any) -> dict[str, Any]:
    for delay in (0.1, 0.3, 0.9):
        try:
            return await call(method, **fields)
        except (ConnectionClosedError, ConnectionError, TimeoutError):
            await asyncio.sleep(delay)
    return await call(method, **fields)


async def upload_file(
    call: _Call,
    read_upload_part: Callable[[Any, int], bytes],
    validate_upload_part_size: Callable[[int], None],
    source: Any,
    *,
    file_name: str | None = None,
    part_size: int = 524288,
    progress: Any = None,
    concurrency: int = 4,
) -> dict[str, Any]:
    validate_upload_part_size(part_size)
    if not 1 <= concurrency <= 16:
        raise ValueError("concurrency must be between 1 and 16")
    if isinstance(source, (str, os.PathLike)):
        path = Path(os.fsdecode(cast("str | os.PathLike[str] | os.PathLike[bytes]", source)))
        async with open_input_path(path) as handle:
            return await _upload_from_handle(
                call, read_upload_part, handle, file_name or path.name, part_size, progress, concurrency
            )
    if isinstance(source, (bytes, bytearray, memoryview)):
        with io.BytesIO(bytes(cast(Sequence[int], source))) as handle:
            return await _upload_from_handle(
                call, read_upload_part, handle, file_name or "file", part_size, progress, concurrency
            )
    return await _upload_from_handle(
        call, read_upload_part, source, file_name or "file", part_size, progress, concurrency
    )


def remaining_size(handle: Any) -> int | None:
    if not getattr(handle, "seekable", lambda: False)():
        return None
    current = handle.tell()
    try:
        return int(handle.seek(0, os.SEEK_END) - current)
    finally:
        handle.seek(current)


async def _upload_from_handle(
    call: _Call,
    read_upload_part: Callable[[Any, int], bytes],
    handle: Any,
    file_name: str,
    part_size: int,
    progress: Any,
    concurrency: int,
) -> dict[str, Any]:
    in_memory = type(handle) is io.BytesIO
    file_id = secrets.randbits(63)
    parts = 0
    sent = 0
    total_read = 0
    total_size: int | None = None
    md5 = hashlib.new("md5")
    pending: set[asyncio.Task[int]] = set()
    completed: asyncio.Queue[asyncio.Task[int]] = asyncio.Queue()
    big = False

    async def upload_part(index: int, chunk: bytes, count: int | None) -> int:
        if big:
            result = await file_call(
                call, "upload.saveBigFilePart", file_id=file_id, file_part=index, file_total_parts=count, bytes=chunk
            )
        else:
            result = await file_call(call, "upload.saveFilePart", file_id=file_id, file_part=index, bytes=chunk)
        if result.get("ok") is False or result.get("result") is False or result.get("result") == {"_": "boolFalse"}:
            method = "upload.saveBigFilePart" if big else "upload.saveFilePart"
            raise RuntimeError(f"{method} failed")
        return len(chunk)

    async def report_progress(size: int) -> None:
        nonlocal sent
        sent += size
        if progress is not None and size:
            result = progress(sent, total_size or sent)
            if inspect.isawaitable(result):
                await result

    async def collect_ready() -> None:
        task = await completed.get()
        while True:
            pending.remove(task)
            await report_progress(task.result())
            if completed.empty():
                return
            task = completed.get_nowait()

    try:
        total_size = remaining_size(handle) if in_memory else await disk_call(remaining_size, handle)
        if total_size is not None and total_size <= 0:
            raise ValueError("cannot upload an empty file")
        big = total_size is None or total_size > 10 * 1024 * 1024
        known_parts = (total_size + part_size - 1) // part_size if total_size is not None else None
        while True:
            if len(pending) >= concurrency:
                await collect_ready()
            chunk = (
                read_upload_part(handle, part_size)
                if in_memory
                else await disk_call(read_upload_part, handle, part_size)
            )
            if not chunk and not parts:
                raise ValueError("cannot upload an empty file")
            total_read += len(chunk)
            if not big:
                md5.update(chunk)
            if total_size is None and len(chunk) < part_size:
                while pending:
                    await collect_ready()
                count = parts + bool(chunk)
                total_size = total_read
                await report_progress(await upload_part(parts, chunk, count))
                parts = count
                break
            if total_size is not None:
                if total_read > total_size or (len(chunk) < part_size and total_read != total_size):
                    raise ValueError("upload source size changed while reading")
                if not chunk:
                    break
            count = known_parts if known_parts is not None else -1
            if concurrency == 1:
                await report_progress(await upload_part(parts, chunk, count))
            else:
                task = asyncio.create_task(upload_part(parts, chunk, count))
                pending.add(task)
                task.add_done_callback(completed.put_nowait)
            parts += 1
        while pending:
            await collect_ready()
    finally:
        if pending:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
    return {"id": file_id, "parts": parts, "name": file_name, "md5": md5.hexdigest() if not big else "", "big": big}


async def refresh_file_reference(
    call: _Call,
    resolve_peer: Callable[[Any], Awaitable[bytes]],
    ingest_entities: Callable[[dict[str, Any]], None],
    decoder: Callable[[bytes], dict[str, Any] | list[object]],
    source: Any,
    location: dict[str, Any],
) -> dict[str, Any]:
    document: dict[str, Any] | None = None
    if isinstance(source, dict):
        source = cast(dict[str, Any], source)
        document = source.get("document") if isinstance(source.get("document"), dict) else source
        if document is not None and document.get("_") != "document":
            media: dict[str, Any] | None = source.get("media")
            document = media.get("document") if isinstance(media, dict) else None
    if not isinstance(document, dict) or not isinstance(document.get("id"), int):
        raise FileReferenceExpiredError(400, "file reference expired and source is unknown")
    src_value: dict[str, Any] = cast(dict[str, Any], source) if isinstance(source, dict) else {}
    origin_value = src_value.get("message")
    origin: dict[str, Any] | None = cast(dict[str, Any], origin_value) if isinstance(origin_value, dict) else None
    if origin is None or origin.get("msg_id") is None:
        raise FileReferenceExpiredError(400, "file reference refresh requires the message origin")
    peer = await resolve_peer(origin.get("peer"))
    decoded = decoder(peer)
    ids: list[dict[str, Any]] = [{"_": "inputMessageID", "id": int(origin["msg_id"])}]
    if isinstance(decoded, dict) and decoded.get("_") == "inputPeerChannel":
        result = await call("channels.getMessages", channel={**decoded, "_": "inputChannel"}, id=ids)
    else:
        result = await call("messages.getMessages", id=ids)
    body: dict[str, Any] = (
        cast(dict[str, Any], result.get("result")) if isinstance(result.get("result"), dict) else result
    )
    messages: list[dict[str, Any] | None] | None = body.get("messages")
    fresh: dict[str, Any] | None = messages[0] if isinstance(messages, list) and messages else None
    fresh_media_value = fresh.get("media") if isinstance(fresh, dict) else None
    fresh_media: dict[str, Any] | None = (
        cast(dict[str, Any], fresh_media_value) if isinstance(fresh_media_value, dict) else None
    )
    fresh_doc_value = fresh_media.get("document") if isinstance(fresh_media, dict) else None
    doc: dict[str, Any] | None = cast(dict[str, Any], fresh_doc_value) if isinstance(fresh_doc_value, dict) else None
    if (
        doc is not None
        and doc.get("id") == document.get("id")
        and isinstance(doc.get("file_reference"), (bytes, bytearray))
    ):
        ingest_entities(body)
        updated = dict(location)
        updated["file_reference"] = bytes(doc["file_reference"])
        return updated
    raise FileReferenceExpiredError(400, "file reference refresh returned no document")


_DOWNLOAD_BOUNDARY = 1024 * 1024


def validate_download_limit(limit: int, name: str = "limit") -> None:
    if type(limit) is not int or not 1024 <= limit <= _DOWNLOAD_BOUNDARY or limit % 1024:
        raise ValueError(f"{name} must be a multiple of 1024 between 1024 and 1048576")


def download_range(offset: int, limit: int) -> tuple[int, bool]:
    if type(offset) is not int or offset < 0 or offset % 1024:
        raise ValueError("file offset must be a nonnegative multiple of 1024")
    amount = min(limit, _DOWNLOAD_BOUNDARY - offset % _DOWNLOAD_BOUNDARY)
    precise = bool(offset % 4096 or amount % 4096 or _DOWNLOAD_BOUNDARY % amount)
    return amount, precise


def download_bytes(response: dict[str, Any], disk: bool = False) -> bytes:
    body: dict[str, Any] = (
        cast(dict[str, Any], response.get("result")) if isinstance(response.get("result"), dict) else response
    )
    if body.get("_") == "upload.fileCdnRedirect":
        raise RuntimeError("upload.getFile returned an unexpected CDN redirect; CDN was not advertised")
    payload = body.get("bytes")
    if disk and type(payload).__module__ == "goygram.ext" and type(payload).__name__ == "_FileBlock":
        return cast(bytes, payload)
    if isinstance(payload, str):
        try:
            payload = bytes.fromhex(payload)
        except ValueError:
            payload = None
    if not isinstance(payload, (bytes, bytearray)):
        raise RuntimeError("upload.getFile returned no bytes")
    return bytes(payload)


async def download_file(
    call: _Call,
    refresh: Callable[[Any, dict[str, Any]], Awaitable[dict[str, Any]]],
    location: Any,
    destination: Any,
    *,
    offset: int = 0,
    limit: int = 524288,
    progress: Any = None,
    media_source: Any = None,
    native: Any = None,
) -> int:
    validate_download_limit(limit)
    download_range(offset, limit)
    total = 0
    reference_refresh_attempted = False
    async with atomic_output(destination, native) as output:
        while True:
            start = offset + total
            request_limit, precise = download_range(start, limit)
            params = {"precise": True} if precise else {}
            if output.native:
                params["_disk_block"] = True
            try:
                response = await file_call(
                    call, "upload.getFile", location=location, offset=start, limit=request_limit, **params
                )
            except FileReferenceExpiredError:
                if reference_refresh_attempted or media_source is None:
                    raise
                reference_refresh_attempted = True
                location = await refresh(media_source, location)
                continue
            chunk = download_bytes(response, output.native)
            if not chunk:
                break
            if len(chunk) > request_limit:
                raise RuntimeError("upload.getFile returned more bytes than requested")
            await output.write(chunk)
            total += len(chunk)
            if progress is not None:
                result = progress(total, 0)
                if inspect.isawaitable(result):
                    await result
            if len(chunk) < request_limit:
                break
    return total
