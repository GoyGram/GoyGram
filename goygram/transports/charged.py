# parallel transfer technique adapted from mautrix-telegram's parallel_file_transfer.py (AGPL-3.0, Tulir Asokan)
from __future__ import annotations
import asyncio
import hashlib
import inspect
from contextlib import asynccontextmanager
import io
import math
import os
import re as _re
import secrets
from collections.abc import AsyncGenerator, Sequence
from pathlib import Path
from typing import Any, cast

from goygram.errors import FileReferenceExpiredError, GoyGramError
from goygram.transports._async_files import atomic_output, disk_call, open_input_path
from goygram.transports._mtproto_files import (
    download_bytes,
    download_range,
    file_call,
    remaining_size,
    validate_download_limit,
)
from goygram.transports.mtproto import MTNet
from goygram.transports.upload import read_upload_part, validate_upload_part_size

max_connections = 20
full_size = 100 * 1024 * 1024
big_size = 10 * 1024 * 1024


def _disk_factory(sender: object) -> Any:
    return sender.native_disk_factory() if isinstance(sender, MTNet) else None


def connection_count(file_size: int) -> int:
    if file_size >= full_size:
        return max_connections
    return max(1, math.ceil((file_size / full_size) * max_connections))


class ChargedSender(MTNet):
    def __init__(
        self,
        host: str,
        port: int,
        auth_key: bytes | None,
        server_salt: bytes | None,
        *,
        proxy: str | None = None,
        app_name: str | None = None,
        app_version: str | None = None,
        device_model: str | None = None,
        system_version: str | None = None,
        system_lang_code: str = "en",
        lang_pack: str = "",
        lang_code: str = "en",
    ) -> None:
        super().__init__(
            host,
            port,
            None,
            None,
            proxy=proxy,
            app_name=app_name,
            app_version=app_version,
            device_model=device_model,
            system_version=system_version,
            system_lang_code=system_lang_code,
            lang_pack=lang_pack,
            lang_code=lang_code,
        )
        if auth_key is not None:
            self.auth_key = auth_key
        if server_salt:
            self.server_salt = server_salt

    def _dispatch_update(self, update: Any) -> None:
        return

    def _dispatch_updates(self, result: Any) -> None:
        return

    async def _post_reconnect_recovery(self) -> None:
        return


class _UploadLane:
    __slots__ = ("conn", "file_id", "big", "total", "index", "stride", "previous")

    def __init__(self, conn: MTNet, file_id: int, big: bool, total: int, index: int, stride: int) -> None:
        self.conn = conn
        self.file_id = file_id
        self.big = big
        self.total = total
        self.index = index
        self.stride = stride
        self.previous: asyncio.Task[int] | None = None

    async def push(self, data: Any) -> int:
        confirmed = await self.previous if self.previous is not None else 0
        self.previous = asyncio.ensure_future(self._push(data))
        return confirmed

    async def _push(self, data: Any) -> int:
        kw: dict[str, Any] = {"file_id": self.file_id, "file_part": self.index, "bytes": data}
        if self.big:
            kw["file_total_parts"] = self.total
        act = "upload.saveBigFilePart" if self.big else "upload.saveFilePart"
        result = await file_call(self.conn.call, act, **kw)
        if result.get("ok") is False or result.get("result") is False or result.get("result") == {"_": "boolFalse"}:
            raise RuntimeError("upload part rejected")
        self.index += self.stride
        return len(data)

    async def finish(self) -> int:
        return await self.previous if self.previous is not None else 0


async def _spawn_sender(mtnet: MTNet, host: str, port: int, auth_key: bytes | None, salt: bytes) -> ChargedSender:
    sender = ChargedSender(
        host,
        port,
        auth_key,
        salt,
        proxy=mtnet.proxy_url,
        app_name=mtnet.app_name,
        app_version=mtnet.app_version,
        device_model=mtnet.device_model,
        system_version=mtnet.system_version,
        system_lang_code=mtnet.system_lang_code,
        lang_pack=mtnet.lang_pack,
        lang_code=mtnet.lang_code,
    )
    sender.api_id = mtnet.api_id
    sender.layer = mtnet.layer
    try:
        await sender.ensure_auth_key()
        await sender.ensure_reader()
    except BaseException:
        await asyncio.gather(sender.close(), return_exceptions=True)
        raise
    return sender


async def _open_senders(
    mtnet: MTNet, count: int, host: str, port: int, key: bytes | None, salt: bytes
) -> list[ChargedSender]:
    tasks = [asyncio.create_task(_spawn_sender(mtnet, host, port, key, salt)) for _ in range(count)]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            task.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        opened = [s for s in results if not isinstance(s, BaseException)]
        await asyncio.gather(*(s.close() for s in opened), return_exceptions=True)
        raise


async def _home_senders(mtnet: MTNet, count: int) -> list[ChargedSender]:
    return await _open_senders(mtnet, count, mtnet.host, mtnet.port, mtnet.auth_key, mtnet.server_salt)


async def _file_dc_senders(mtnet: MTNet, count: int, dc_id: int) -> list[ChargedSender]:
    from goygram.dc_fetcher import get_dynamic_dc_config, pick_dc_endpoint

    endpoint = pick_dc_endpoint(get_dynamic_dc_config(), preferred_dc=int(dc_id))
    if endpoint.host == mtnet.host and endpoint.port == mtnet.port and mtnet.auth_key:
        return await _home_senders(mtnet, count)
    if not getattr(mtnet, "dc_auth_keys", None):
        mtnet.dc_auth_keys = {}
    cached = mtnet.dc_auth_keys.get(int(dc_id))
    senders: list[ChargedSender] = []
    try:
        if isinstance(cached, dict) and cached.get("key"):
            auth_key = cached["key"]
            salt = cached.get("salt") or b"\x00" * 8
        else:
            session = getattr(mtnet, "session", None)
            session_data = getattr(session, "data", {}) if isinstance(getattr(session, "data", None), dict) else {}
            is_bot = False
            if session is not None and getattr(session, "is_bot", False):
                is_bot = True
            elif getattr(mtnet, "is_bot", False):
                is_bot = True
            elif bool(session_data.get("is_bot")) or bool(session_data.get("bot_token")):
                is_bot = True
            first = await _spawn_sender(mtnet, endpoint.host, endpoint.port, None, b"\x00" * 8)
            senders.append(first)
            if is_bot:
                api_id = getattr(mtnet, "api_id", None) or session_data.get("api_id")
                api_hash = getattr(mtnet, "api_hash", None) or session_data.get("api_hash")
                bot_token = getattr(mtnet, "bot_token", None) or session_data.get("bot_token")
                if not api_id or not api_hash or not bot_token:
                    raise RuntimeError("bot authorization requires api_id, api_hash, and bot_token")
                first.api_id = int(api_id)
                await first.call(
                    "auth.importBotAuthorization",
                    flags=0,
                    api_id=int(api_id),
                    api_hash=str(api_hash),
                    bot_auth_token=str(bot_token),
                )
            else:
                export = await mtnet.call("auth.exportAuthorization", dc_id=int(dc_id))
                body = cast(dict[str, Any], export.get("result")) if isinstance(export.get("result"), dict) else export
                export_id = body.get("id")
                export_bytes = body.get("bytes")
                if isinstance(export_bytes, str):
                    export_bytes = bytes.fromhex(export_bytes)
                if not isinstance(export_id, int) or not isinstance(export_bytes, (bytes, bytearray)):
                    raise RuntimeError("auth.exportAuthorization returned no usable payload")
                await first.call("auth.importAuthorization", id=int(export_id), bytes=bytes(export_bytes))
            auth_key = first.auth_key
            if auth_key is None:
                raise RuntimeError("file DC authorization produced no auth key")
            salt = first.server_salt
            mtnet.dc_auth_keys[int(dc_id)] = {"key": auth_key, "salt": salt}
            mtnet.entity_cache_dirty = True
            hook = getattr(mtnet, "entity_flush_hook", None)
            if callable(hook):
                try:
                    hook()
                except Exception:
                    pass
        senders.extend(await _open_senders(mtnet, count - len(senders), endpoint.host, endpoint.port, auth_key, salt))
        return senders
    except BaseException:
        await asyncio.gather(*(sender.close() for sender in senders), return_exceptions=True)
        raise


@asynccontextmanager
async def _native_source(factory: Any, path: Path) -> AsyncGenerator[Any]:
    handle: Any = None

    def open_file() -> None:
        nonlocal handle
        handle = factory(path, False)

    try:
        await disk_call(open_file)
        yield handle
    finally:
        if handle is not None:
            await disk_call(handle.close)


async def charged_upload(
    mtnet: MTNet,
    source: Any,
    *,
    file_name: str | None = None,
    part_size: int = 524288,
    progress: Any = None,
    connections: int | None = None,
) -> dict[str, Any]:
    validate_upload_part_size(part_size)
    if isinstance(source, (str, os.PathLike)):
        path = Path(os.fsdecode(cast("str | os.PathLike[str] | os.PathLike[bytes]", source)))
        factory = _disk_factory(mtnet)
        if factory is not None:
            async with _native_source(factory, path) as source_file:
                size = await disk_call(source_file.size)
                return await _charged_upload_from_handle(
                    mtnet, source_file, file_name or path.name, size, part_size, progress, connections, native=True
                )
        async with open_input_path(path) as handle:
            size = await disk_call(lambda: os.fstat(handle.fileno()).st_size)
            return await _charged_upload_from_handle(
                mtnet, handle, file_name or path.name, size, part_size, progress, connections
            )
    file_name = file_name or "file"
    size = remaining_size(source) if type(source) is io.BytesIO else await disk_call(remaining_size, source)
    if size is None:
        return await mtnet.upload_file(source, file_name=file_name, part_size=part_size, progress=progress)
    return await _charged_upload_from_handle(mtnet, source, file_name, size, part_size, progress, connections)


async def _charged_upload_from_handle(
    mtnet: MTNet,
    handle: Any,
    file_name: str,
    size: int,
    part_size: int,
    progress: Any,
    connections: int | None,
    *,
    native: bool = False,
) -> dict[str, Any]:
    if size <= 0:
        raise ValueError("cannot upload an empty file")
    in_memory = type(handle) is io.BytesIO
    big = size > big_size
    parts_total = (size + part_size - 1) // part_size
    conns = connections or connection_count(size)
    conns = max(1, min(conns, max_connections, parts_total))
    file_id = secrets.randbits(63)
    md5 = hashlib.new("md5") if not (big or native) else None
    senders: list[ChargedSender] = []
    lanes: list[_UploadLane] = []
    read_total = 0
    confirmed = 0
    ticker = 0

    async def report(count: int) -> None:
        nonlocal confirmed
        confirmed += count
        if progress is not None and count:
            result = progress(confirmed, size)
            if inspect.isawaitable(result):
                await result

    try:
        workers: Sequence[MTNet]
        if native and not big:
            workers = (mtnet,) * conns
        else:
            senders = await _home_senders(mtnet, conns)
            workers = senders
        lanes = [_UploadLane(conn, file_id, big, parts_total, i, conns) for i, conn in enumerate(workers)]
        while True:
            if native:
                if read_total == size:
                    if await disk_call(handle.size) != size:
                        raise ValueError("upload source size changed while reading")
                    break
                chunk: Any = await disk_call(handle.read, min(part_size, size - read_total), not big)
            elif in_memory:
                chunk = read_upload_part(handle, part_size)
            else:
                chunk = await disk_call(read_upload_part, handle, part_size)
            read_total += len(chunk)
            if read_total > size or (len(chunk) < part_size and read_total != size):
                raise ValueError("upload source size changed while reading")
            if not chunk:
                break
            if md5 is not None:
                md5.update(chunk)
            await report(await lanes[ticker].push(chunk))
            ticker = (ticker + 1) % conns
        for lane in lanes:
            await report(await lane.finish())
    finally:
        tasks = [lane.previous for lane in lanes if lane.previous is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(*(sender.close() for sender in senders), return_exceptions=True)
    return {
        "id": file_id,
        "parts": parts_total,
        "name": file_name,
        "md5": md5.hexdigest() if md5 is not None else (handle.md5_hex() if not big else ""),
        "big": big,
    }


async def _download_part(
    sender: MTNet, location: Any, offset: int, limit: int, expected: int, precise: bool, disk: bool
) -> bytes:
    flags = {"precise": True} if precise else {}
    if disk:
        flags["_disk_block"] = True
    response = await file_call(
        sender.call, "upload.getFile", location=location, offset=offset, limit=limit, _on_dc=True, **flags
    )
    data = download_bytes(response, disk)
    if len(data) < expected:
        raise RuntimeError(f"short file part at offset {offset}: expected {expected}, received {len(data)}")
    if len(data) > expected:
        raise RuntimeError(
            f"file part exceeds expected length at offset {offset}: expected {expected}, received {len(data)}"
        )
    return data


async def _download_batch(
    workers: Sequence[MTNet],
    location: Any,
    offset: int,
    size: int,
    part_size: int,
    disk: bool,
) -> list[bytes]:
    if len(workers) == 1:
        limit, precise = download_range(offset, part_size)
        return [await _download_part(workers[0], location, offset, limit, min(limit, size - offset), precise, disk)]

    tasks: list[asyncio.Task[bytes]] = []
    try:
        for worker in workers:
            if offset >= size:
                break
            limit, precise = download_range(offset, part_size)
            expected = min(limit, size - offset)
            tasks.append(asyncio.create_task(_download_part(worker, location, offset, limit, expected, precise, disk)))
            offset += expected
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def charged_download(
    mtnet: MTNet,
    location: Any,
    destination: Any,
    *,
    size: int = 0,
    part_size: int = 524288,
    progress: Any = None,
    media_source: Any = None,
    connections: int | None = None,
) -> int:
    validate_download_limit(part_size, "part_size")
    if size <= 0:
        return await mtnet.download_file(
            location, destination, limit=part_size, progress=progress, media_source=media_source
        )
    conns = max(1, min(connections or connection_count(size), max_connections))
    senders: list[ChargedSender] = []
    total = 0
    file_dc: int | None = None
    migrations: set[int] = set()
    refreshes = 0
    factory = _disk_factory(mtnet)
    prefetch: asyncio.Task[list[bytes]] | None = None
    async with atomic_output(destination, factory) as output:
        try:
            while total < size:
                if not senders:
                    remaining_parts = (size - total + part_size - 1) // part_size
                    count = min(conns, remaining_parts)
                    if file_dc is not None:
                        senders = await _file_dc_senders(mtnet, count, file_dc)
                    elif total and count > 1:
                        senders = await _home_senders(mtnet, count)
                workers: Sequence[MTNet] = senders if senders else (mtnet,)
                try:
                    if prefetch is None:
                        chunks = await _download_batch(workers, location, total, size, part_size, output.native)
                    else:
                        pending, prefetch = prefetch, None
                        chunks = await pending
                except FileReferenceExpiredError:
                    if refreshes >= 2 or media_source is None:
                        raise
                    refreshes += 1
                    location = await mtnet.refresh_file_reference(media_source, location)
                    continue
                except GoyGramError as exc:
                    match = _re.search(r"FILE_MIGRATE_(\d+)", str(exc).upper())
                    if match is None:
                        raise
                    target = int(match.group(1))
                    if target in migrations or len(migrations) >= 3:
                        raise
                    migrations.add(target)
                    file_dc = target
                    await asyncio.gather(*(sender.close() for sender in senders), return_exceptions=True)
                    senders = []
                    continue
                if total == 0:
                    await output.reset()
                next_offset = total + sum(map(len, chunks))
                if output.native and next_offset < size and (senders or conns == 1):
                    prefetch = asyncio.create_task(
                        _download_batch(workers, location, next_offset, size, part_size, True)
                    )
                await output.write_many(chunks)
                total = next_offset
                if progress is not None:
                    result = progress(total, size)
                    if inspect.isawaitable(result):
                        await result
        finally:
            if prefetch is not None:
                prefetch.cancel()
                await asyncio.gather(prefetch, return_exceptions=True)
            await asyncio.gather(*(sender.close() for sender in senders), return_exceptions=True)
    return total
