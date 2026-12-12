# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import asyncio
import hashlib
import hmac
from inspect import isawaitable
import json
import os
import re
import sys
import stat
import tempfile
from pathlib import Path
from collections import OrderedDict
from collections.abc import Sequence
from typing import Any, cast
from urllib.parse import unquote

from goygram.logging import get_logger
from goygram.transports._async_files import atomic_output
from goygram.transports._botapi_files import PathUpload
from goygram.errors import (
    BotAPIBadRequestError, BotAPIError, BotAPIForbiddenError, BotAPINotFoundError,
    BotAPITransportError, BotAPIUnauthorizedError, FloodWaitError,
)
from goygram.api.types import dump

try:
    from goygram import ext as _native
except ImportError:
    _native = None

_botapi_decode_json = getattr(_native, "_botapi_decode_json", None)

try:
    import aiohttp
    from aiohttp import web
except ImportError:
    aiohttp = None
    web: Any = None


def _json_wrapper(value: object) -> object:
    result: object = dump(value)
    if result is value:
        raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")
    return result


_json_serialize = json.JSONEncoder(default=_json_wrapper).encode


def _environment_is_direct() -> bool:
    if sys.platform != "linux" or "NETRC" in os.environ:
        return False
    for key in os.environ:
        if (
            (key.endswith(("y", "Y")) or not key.isascii())
            and key[-6:].lower() == "_proxy"
            and key[:-6].lower() not in ("", "no")
            and os.environ.get(key)
        ):
            return False
    path = os.path.expanduser("~/.netrc")
    if path.startswith("~"):
        return False
    try:
        os.stat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


_BOT_ERRORS = {
    400: BotAPIBadRequestError,
    401: BotAPIUnauthorizedError,
    403: BotAPIForbiddenError,
    404: BotAPINotFoundError,
}
_ENVIRONMENT_CHANGED = "Bot API environment changed during redirect"
_WEBHOOK_RECENT_LIMIT = 4096
_WEBHOOK_PENDING_LIMIT = 64


def _object_id(value: object) -> object:
    return cast(dict[str, object], value).get("id") if isinstance(value, dict) else None


_EXTENDED_UPDATE_KINDS = {
    "poll_answer": "poll",
    "chat_join_request": "member",
    "pre_checkout_query": "update",
    "shipping_query": "update",
    "message_reaction": "update",
    "message_reaction_count": "update",
}


class BotNet:
    def __init__(
        self,
        token: str,
        bus: Any,
        timeout: int = 25,
        base: str = "https://api.telegram.org",
        webhook_url: str | None = None,
        webhook_host: str = "127.0.0.1",
        webhook_port: int = 8080,
        webhook_path: str = "/telegram/webhook",
        webhook_secret_token: str | None = None,
        webhook_max_body: int = 1024 * 1024,
        webhook_drop_pending_updates: bool = False,
        offset_path: str | Path | None = None,
        *,
        trust_env: bool = True,
        dev_validate: bool = False,
        webhook_delete_on_close: bool = False,
    ) -> None:
        if dev_validate:
            from goygram.transports._botapi_validation import validate

            request = self.req

            async def validated_req(m: str, data: dict[str, Any] | None = None, _attempt: int = 0) -> Any:
                if _attempt != 0:
                    return await request(m, data, _attempt)
                try:
                    validate(m, data)
                except (ValueError, TypeError) as exc:
                    error = type(exc)(self._redact(str(exc)))
                else:
                    return await request(m, data, _attempt)
                raise error

            self.req = validated_req
        self.token = token
        self.bus = bus
        self.timeout = timeout
        self.trust_env = trust_env
        self.base = f"{base.rstrip('/')}/bot{token}"
        self.sess: Any | None = None
        self._direct_sess: Any | None = None
        self._default_offset_path = offset_path is None
        if offset_path is None:
            offset_path = Path.home() / ".goygram" / "offsets" / f"{hashlib.sha256(token.encode()).hexdigest()[:24]}.offset"
        self.offset_path = Path(offset_path)
        if self._default_offset_path:
            self._default_offset_dirs(create=False)
        self._offset_write: asyncio.Task[None] | None = None
        self._offset_dirty = False
        try:
            if self._default_offset_path:
                info = self.offset_path.lstat()
                if not stat.S_ISREG(info.st_mode) or (os.name == "posix" and info.st_uid != os.geteuid()):
                    raise PermissionError("Unsafe default Bot API offset file")
            self.off = max(0, int(self.offset_path.read_text().strip()))
        except (OSError, ValueError):
            self.off = 0
        self.stop_ev = asyncio.Event()
        self.log = get_logger("goygram.botapi")
        self.webhook_url = webhook_url
        self.webhook_delete_on_close = webhook_delete_on_close
        self.webhook_host = webhook_host
        self.webhook_port = int(webhook_port)
        self.webhook_path = "/" + webhook_path.strip("/")
        self.webhook_secret_token = webhook_secret_token
        self.webhook_max_body = int(webhook_max_body)
        self.webhook_drop_pending_updates = bool(webhook_drop_pending_updates)
        if self.webhook_port < 1 or self.webhook_port > 65535:
            raise ValueError("webhook_port must be between 1 and 65535")
        if self.webhook_max_body < 1024:
            raise ValueError("webhook_max_body must be at least 1024 bytes")
        if self.webhook_secret_token is not None and (
            not 1 <= len(self.webhook_secret_token) <= 256
            or re.fullmatch(r"[A-Za-z0-9_-]+", self.webhook_secret_token) is None
        ):
            raise ValueError("webhook_secret_token must contain 1-256 letters, digits, _ or -")
        self.web_runner: Any | None = None
        self.web_site: Any | None = None
        self.webhook_seen: OrderedDict[int, None] = OrderedDict()
        self._webhook_pending: set[int] = set()

    def _default_offset_dirs(self, *, create: bool) -> None:
        directory = self.offset_path.parent
        for path in (directory.parent, directory):
            if create:
                path.mkdir(mode=0o700, exist_ok=True)
            try:
                info = path.lstat()
            except FileNotFoundError:
                if not create:
                    return
                raise
            if not stat.S_ISDIR(info.st_mode):
                raise PermissionError(f"Bot API default offset path is not a real directory: {path}")
            if os.name == "posix":
                if info.st_uid != os.geteuid() or info.st_mode & 0o022:
                    raise PermissionError(f"Bot API default offset directory is not exclusively writable by its owner: {path}")
                if path == directory and create and info.st_mode & 0o077:
                    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                    try:
                        actual = os.fstat(fd)
                        if actual.st_uid != os.geteuid() or actual.st_mode & 0o022:
                            raise PermissionError(f"Bot API default offset directory is unsafe: {path}")
                        os.fchmod(fd, 0o700)
                    finally:
                        os.close(fd)

    def _save_offset(self, offset: int) -> None:
        if self._default_offset_path:
            self._default_offset_dirs(create=True)
        else:
            self.offset_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=self.offset_path.parent, delete=False) as handle:
                temp_path = Path(handle.name)
                handle.write(str(offset))
            os.replace(temp_path, self.offset_path)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    async def _persist_offset(self) -> None:
        task = asyncio.create_task(asyncio.to_thread(self._save_offset, self.off))
        self._offset_write = task
        cancelled = False
        try:
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    cancelled = True
            task.result()
            self._offset_dirty = False
        finally:
            self._offset_write = None
            if cancelled:
                raise asyncio.CancelledError

    def _redact(self, text: str) -> str:
        if self.token:
            text = unquote(text).replace(self.token, "[redacted]")
        return " ".join(text.split())[:1024]

    def _api_error(self, method: str, status: int, raw: dict[str, Any] | None) -> BotAPIError:
        code: object = raw.get("error_code") if raw is not None else None
        error_code = code if type(code) is int and status < 400 else status
        description: object = raw.get("description") if raw is not None else None
        safe = self._redact(description) if isinstance(description, str) else "Invalid or unsuccessful Bot API response"
        return _BOT_ERRORS.get(error_code, BotAPIError)(self._redact(method), error_code, safe, status)

    def mod(self) -> Any:
        if aiohttp is None:
            raise RuntimeError("aiohttp is not installed; run: pip install aiohttp")
        return aiohttp

    async def boot(self) -> None:
        if self.sess and not self.sess.closed:
            return
        direct = self._direct_sess
        if direct is not None:
            self._direct_sess = None
            await direct.close()
            if self.sess is not None and not self.sess.closed:
                return
        mod = self.mod()
        self.sess = mod.ClientSession(
            timeout=mod.ClientTimeout(total=self.timeout + 10),
            trust_env=self.trust_env,
            json_serialize=_json_serialize,
        )

    def _request_session(self) -> Any:
        if self.sess is None or self.sess.closed:
            raise BotAPITransportError("connect", 0, "Bot API session is not open")
        if not self.trust_env or not _environment_is_direct():
            return self.sess
        if self._direct_sess is None or self._direct_sess.closed:
            mod = self.mod()
            trace = mod.TraceConfig()

            async def guard_redirect(session: Any, context: Any, params: Any) -> None:
                if not _environment_is_direct():
                    raise mod.ClientConnectionError(_ENVIRONMENT_CHANGED)

            trace.on_request_redirect.append(guard_redirect)
            self._direct_sess = mod.ClientSession(
                connector=self.sess.connector,
                connector_owner=False,
                cookie_jar=self.sess.cookie_jar,
                timeout=self.sess.timeout,
                trust_env=False,
                trace_configs=[trace],
                json_serialize=_json_serialize,
            )
        return self._direct_sess

    async def close(self) -> None:
        self.stop_ev.set()
        try:
            if self._offset_write is not None:
                try:
                    await asyncio.shield(self._offset_write)
                except OSError:
                    self.log.warning("Failed to persist Bot API polling offset during shutdown")
            await self.stop_webhook(delete_remote=self.webhook_delete_on_close)
        finally:
            direct = self._direct_sess
            self._direct_sess = None
            try:
                if direct is not None:
                    await direct.close()
            finally:
                if self.sess is not None and not self.sess.closed:
                    await self.sess.close()

    async def set_webhook(self) -> Any:
        if not self.webhook_url:
            raise ValueError("webhook_url is required")
        data: dict[str, Any] = {
            "url": self.webhook_url,
            "drop_pending_updates": self.webhook_drop_pending_updates,
        }
        if self.webhook_secret_token is not None:
            data["secret_token"] = self.webhook_secret_token
        return await self.req("setWebhook", data)

    async def delete_webhook(self, drop_pending_updates: bool = False) -> Any:
        return await self.req("deleteWebhook", {"drop_pending_updates": drop_pending_updates})

    async def get_webhook_info(self) -> Any:
        return await self.req("getWebhookInfo")

    async def _webhook_request(self, request: Any) -> Any:
        if self.webhook_secret_token is not None:
            received = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
            if not received.isascii() or not hmac.compare_digest(received, self.webhook_secret_token):
                return web.json_response({"ok": False, "error": "forbidden"}, status=403)
        content_length = request.headers.get("Content-Length")
        if content_length is not None:
            try:
                if int(content_length) > self.webhook_max_body:
                    return web.json_response({"ok": False, "error": "body too large"}, status=413)
            except ValueError:
                return web.json_response({"ok": False, "error": "invalid content length"}, status=400)
        raw = await request.read()
        if len(raw) > self.webhook_max_body:
            return web.json_response({"ok": False, "error": "body too large"}, status=413)
        try:
            update: dict[str, Any] | list[object] | str | int | None = json.loads(raw)
        except (TypeError, ValueError):
            return web.json_response({"ok": False, "error": "invalid json"}, status=400)
        if not isinstance(update, dict):
            return web.json_response({"ok": False, "error": "invalid update"}, status=400)
        update_id: object = update.get("update_id")
        if type(update_id) is not int:
            return web.json_response({"ok": False, "error": "invalid update"}, status=400)
        if update_id in self.webhook_seen:
            return web.json_response({"ok": True, "duplicate": True})
        if update_id in self._webhook_pending or len(self._webhook_pending) >= _WEBHOOK_PENDING_LIMIT:
            return web.json_response({"ok": False, "error": "delivery pending"}, status=503)
        self._webhook_pending.add(update_id)
        try:
            pkt = self.norm(update)
            if pkt is not None:
                await self.bus.push("bot", pkt)
            self.webhook_seen[update_id] = None
            if len(self.webhook_seen) > _WEBHOOK_RECENT_LIMIT:
                self.webhook_seen.popitem(last=False)
        finally:
            self._webhook_pending.discard(update_id)
        return web.json_response({"ok": True})

    async def start_webhook(self) -> None:
        if not self.webhook_url:
            raise ValueError("webhook_url is required")
        if web is None:
            raise RuntimeError("aiohttp is not installed; run: pip install aiohttp")
        web_mod: Any = web
        if self.web_runner is not None:
            return
        await self.boot()
        app = web_mod.Application(client_max_size=self.webhook_max_body)
        app.router.add_post(self.webhook_path, self._webhook_request)
        runner = web_mod.AppRunner(app, access_log=None)
        self.web_runner = runner
        try:
            await runner.setup()
            site = web_mod.TCPSite(runner, self.webhook_host, self.webhook_port)
            self.web_site = site
            await site.start()
            await self.set_webhook()
        except (Exception, asyncio.CancelledError):
            await self.stop_webhook(delete_remote=False)
            raise
        self.log.info("Bot webhook is enabled")

    async def stop_webhook(self, delete_remote: bool = True) -> None:
        runner = self.web_runner
        if runner is None:
            return
        try:
            if delete_remote and self.sess is not None and not self.sess.closed:
                try:
                    await self.delete_webhook(drop_pending_updates=False)
                except (BotAPIError, FloodWaitError, self.mod().ClientError, asyncio.TimeoutError):
                    self.log.warning("Failed to delete webhook during shutdown")
        finally:
            try:
                await runner.cleanup()
            finally:
                if self.web_runner is runner:
                    self.web_site = None
                    self.web_runner = None

    async def req(self, m: str, data: dict[str, Any] | None = None, _attempt: int = 0) -> Any:
        await self.boot()
        body = self.body(data or {})
        session = self._request_session()
        try:
            async with session.post(f"{self.base}/{m}", **body) as r:
                status = r.status
                raw: object = None
                try:
                    if _botapi_decode_json is not None and status == 200:
                        media_type = r.headers.get("Content-Type", "")
                        if media_type == "application/json" or (
                            media_type.partition(";")[0].strip().lower() == "application/json"
                            and r.get_encoding() == "utf-8"
                        ):
                            raw = _botapi_decode_json(await r.read())
                    if raw is None:
                        raw = await r.json(content_type=None)
                except (json.JSONDecodeError, UnicodeError):
                    raw = None
        except (self.mod().ClientError, asyncio.TimeoutError) as exc:
            if exc.args == (_ENVIRONMENT_CHANGED,) and isinstance(exc, self.mod().ClientConnectionError):
                raise
            failure = type(exc).__name__
        else:
            payload = cast("dict[str, Any] | None", raw if isinstance(raw, dict) else None)
            if status < 400 and payload is not None and payload.get("ok") is True and "result" in payload:
                return payload["result"]
            if status == 429 or (status < 400 and payload is not None and payload.get("error_code") == 429):
                parameters: object = payload.get("parameters") if payload is not None else None
                retry: object = cast("dict[object, object]", parameters).get("retry_after", 1) if isinstance(parameters, dict) else 1
                try:
                    retry_after = max(1, int(retry)) if isinstance(retry, (int, str)) else 1
                except ValueError:
                    retry_after = 1
                if _attempt < 5:
                    await asyncio.sleep(min(retry_after, 300))
                    return await self.req(m, data, _attempt + 1)
                raise FloodWaitError(429, "BOT_API_RATE_LIMIT", retry_after)
            raise self._api_error(m, status, payload)
        raise BotAPITransportError(self._redact(m), 0, failure)

    async def download_file(self, file_id: str, destination: str | Path | None = None, *, progress: Any = None) -> bytes | Path:
        info: dict[str, object] | None = await self.req("getFile", {"file_id": file_id})
        if not isinstance(info, dict) or not isinstance(info.get("file_path"), str):
            raise BotAPIError("getFile", 200, "Bot API getFile returned no file_path", 200)
        try:
            await self.boot()
            url = f"{self.base.rsplit('/bot', 1)[0]}/file/bot{self.token}/{info['file_path']}"
            async with self._request_session().get(url) as response:
                if response.status >= 400:
                    raise self._api_error("downloadFile", response.status, None)
                if destination is None and progress is None:
                    return await response.read()
                total = 0
                if progress is not None:
                    file_size = info.get("file_size")
                    total = response.content_length or (file_size if isinstance(file_size, int) else 0)
                done = 0

                async def report(chunk_size: int) -> None:
                    nonlocal done
                    if progress is not None:
                        done += chunk_size
                        result = progress(done, total)
                        if isawaitable(result):
                            await result

                if destination is None:
                    content = bytearray()
                    async for chunk in response.content.iter_chunked(1024 * 1024):
                        content.extend(chunk)
                        await report(len(chunk))
                    return bytes(content)
                target = Path(destination)
                async with atomic_output(target) as file:
                    async for chunk in response.content.iter_chunked(1024 * 1024):
                        await file.write(chunk)
                        if progress is not None:
                            await report(len(chunk))
                return target
        except BotAPIError:
            raise
        except Exception as exc:
            if not isinstance(exc, (self.mod().ClientError, asyncio.TimeoutError)):
                raise
            failure = type(exc).__name__
        raise BotAPITransportError("downloadFile", 0, failure)

    def body(self, data: dict[str, Any]) -> dict[str, Any]:
        mod = self.mod()
        if not self.has_file(data):
            return {"json": data}
        form = mod.FormData()
        attachments: dict[str, Any] = {}

        def attach(value: Any) -> Any:
            if isinstance(value, (bytes, bytearray, memoryview, PathUpload)) or (
                isinstance(value, tuple) and len(cast(tuple[object, ...], value)) >= 2
                and isinstance(value[1], (bytes, bytearray, memoryview))
            ):
                name = "file" + str(len(attachments))
                while name in data or name in attachments:
                    name += "_"
                attachments[name] = value
                return "attach://" + name
            if isinstance(value, dict):
                return {k: attach(v) for k, v in cast(dict[str, Any], value).items()}
            if isinstance(value, (list, tuple)):
                return [attach(v) for v in cast(Sequence[object], value)]
            return dump(value)

        for k, v in data.items():
            self.add_form(form, k, attach(v) if isinstance(v, (dict, list)) else v)
        for k, v in attachments.items():
            self.add_form(form, k, v)
        return {"data": form}

    def has_file(self, v: Any) -> bool:
        if isinstance(v, (bytes, bytearray, memoryview, PathUpload)):
            return True
        if isinstance(v, tuple) and len(cast(tuple[object, ...], v)) >= 2 and isinstance(v[1], (bytes, bytearray, memoryview)):
            return True
        if isinstance(v, list):
            return any(self.has_file(x) for x in cast(Sequence[object], v))
        if isinstance(v, dict):
            return any(self.has_file(x) for x in cast(dict[object, object], v).values())
        return False

    def add_form(self, form: Any, k: str, v: Any) -> None:
        if v is None:
            return
        if isinstance(v, PathUpload):
            form.add_field(k, v.payload(), filename=v.filename, content_type=v.content_type)
            return
        fn = getattr(cast(type[object], type(v)), "to_dict", None)
        if fn is not None:
            self.add_form(form, k, fn(v))
            return
        if isinstance(v, tuple) and len(cast(tuple[object, ...], v)) >= 2 and isinstance(v[1], (bytes, bytearray, memoryview)):
            parts = cast(tuple[object, ...], v)
            name = str(parts[0])
            data = bytes(cast(Sequence[int], v[1]))
            ct = parts[2] if len(parts) > 2 else "application/octet-stream"
            form.add_field(k, data, filename=name, content_type=ct)
            return
        if isinstance(v, (bytes, bytearray, memoryview)):
            form.add_field(k, bytes(cast(Sequence[int], v)), filename=f"{k}.bin", content_type="application/octet-stream")
            return
        if isinstance(v, (dict, list)):
            form.add_field(k, json.dumps(v, ensure_ascii=False))
            return
        if isinstance(v, bool):
            form.add_field(k, "true" if v else "false")
            return
        form.add_field(k, str(cast(object, v)))

    def norm(self, upd: dict[str, Any]) -> dict[str, Any] | None:
        poll: dict[str, object] | None = upd.get("poll")
        if isinstance(poll, dict):
            return {
                "kind": "poll",
                "src": "bot",
                "upd_id": upd.get("update_id"),
                "poll_id": poll.get("id"),
                "question": poll.get("question", ""),
                "is_closed": bool(poll.get("is_closed", False)),
                "raw": upd,
            }
        mem: dict[str, Any] | None = upd.get("chat_member") or upd.get("my_chat_member")
        if isinstance(mem, dict):
            chat: dict[str, object] = mem.get("chat") or {}
            usr: dict[str, object] = mem.get("from") or {}
            old: dict[str, Any] = mem.get("old_chat_member") or {}
            new: dict[str, Any] = mem.get("new_chat_member") or {}
            target: dict[str, object] = new.get("user") or old.get("user") or {}
            return {
                "kind": "member",
                "src": "bot",
                "update_type": "chat_member" if "chat_member" in upd else "my_chat_member",
                "upd_id": upd.get("update_id"),
                "chat_id": chat.get("id"),
                "from_id": usr.get("id"),
                "user_id": target.get("id"),
                "old_status": old.get("status"),
                "new_status": new.get("status"),
                "raw": upd,
            }
        cb: dict[str, Any] | None = upd.get("callback_query")
        if isinstance(cb, dict):
            msg: dict[str, Any] = cb.get("message") or {}
            chat = msg.get("chat") or {}
            usr = cb.get("from") or {}
            return {
                "kind": "cb",
                "src": "bot",
                "update_type": "callback_query",
                "upd_id": upd.get("update_id"),
                "query_id": cb.get("id"),
                "msg_id": msg.get("message_id"),
                "chat_id": chat.get("id"),
                "from_id": usr.get("id"),
                "inline_message_id": cb.get("inline_message_id"),
                "data": cb.get("data", ""),
                "text": (msg.get("text") or msg.get("caption") or ""),
                "raw": upd,
            }
        inline: dict[str, Any] | None = upd.get("inline_query")
        if isinstance(inline, dict):
            usr = inline.get("from") or {}
            return {
                "kind": "inline",
                "src": "bot",
                "update_type": "inline_query",
                "upd_id": upd.get("update_id"),
                "query_id": inline.get("id"),
                "from_id": usr.get("id"),
                "query": inline.get("query", ""),
                "offset": inline.get("offset", ""),
                "chat_type": inline.get("chat_type"),
                "location": inline.get("location"),
                "raw": upd,
            }
        chosen: dict[str, Any] | None = upd.get("chosen_inline_result")
        if isinstance(chosen, dict):
            usr = chosen.get("from") or {}
            return {
                "kind": "update",
                "src": "bot",
                "update_type": "chosen_inline_result",
                "upd_id": upd.get("update_id"),
                "result_id": chosen.get("result_id"),
                "from_id": usr.get("id"),
                "query": chosen.get("query", ""),
                "inline_message_id": chosen.get("inline_message_id"),
                "raw": upd,
            }
        for message_key in ("message", "edited_message", "channel_post", "edited_channel_post"):
            if not isinstance(upd.get(message_key), dict):
                continue
            msg = upd[message_key]
            chat = msg.get("chat") or {}
            usr = msg.get("from") or {}
            txt = msg.get("text")
            if txt is None:
                txt = msg.get("caption") or ""
            return {
                "kind": "edit" if message_key.startswith("edited_") else "msg",
                "src": "bot",
                "update_type": message_key,
                "upd_id": upd.get("update_id"),
                "msg_id": msg.get("message_id"),
                "chat_id": chat.get("id"),
                "from_id": usr.get("id"),
                "text": txt,
                "raw": upd,
            }
        update_type = next((key for key in upd if key != "update_id"), "unknown")
        event: dict[str, Any] = {
            "kind": "update",
            "src": "bot",
            "upd_id": upd.get("update_id"),
            "update_type": update_type,
            "raw": upd,
        }
        kind = _EXTENDED_UPDATE_KINDS.get(update_type)
        if kind is None:
            return event
        payload: dict[str, Any] | None = upd.get(update_type)
        if not isinstance(payload, dict) or not payload:
            return event
        event["kind"] = kind
        event["raw_update"] = payload
        if update_type == "poll_answer":
            voter = _object_id(payload.get("user"))
            event.update(poll_id=payload.get("poll_id"), from_id=voter, user_id=voter,
                         voter_chat_id=_object_id(payload.get("voter_chat")), option_ids=payload.get("option_ids"))
        elif update_type == "chat_join_request":
            requester = _object_id(payload.get("from"))
            event.update(chat_id=_object_id(payload.get("chat")), from_id=requester, user_id=requester)
        elif update_type in ("pre_checkout_query", "shipping_query"):
            event.update(query_id=payload.get("id"), from_id=_object_id(payload.get("from")))
        else:
            event.update(chat_id=_object_id(payload.get("chat")), msg_id=payload.get("message_id"),
                         reactions=payload.get("new_reaction" if update_type == "message_reaction" else "reactions"),
                         from_id=_object_id(payload.get("user")), actor_chat_id=_object_id(payload.get("actor_chat")))
        return event

    async def send_msg(
        self,
        chat_id: int | str,
        text: str,
        reply_to: int | None = None,
        kbd: Any | None = None,
        topic_id: int | None = None,
        media: Any | None = None,
        link_options: Any | None = None,
        link_preview_options: Any | None = None,
        **kw: Any,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {"chat_id": chat_id, "text": text, **kw}
        if reply_to is not None:
            data["reply_parameters"] = {"message_id": reply_to}
        if kbd is not None:
            data["reply_markup"] = dump(kbd)
        if topic_id is not None:
            data["message_thread_id"] = topic_id
        if media is not None:
            data["media"] = dump(media)
        opts = link_preview_options if link_preview_options is not None else link_options
        if opts is not None:
            data["link_preview_options"] = dump(opts)
        return await self.req("sendMessage", data)

    async def del_msg(self, chat_id: int | str, msg_id: int) -> bool:
        res = await self.req("deleteMessage", {"chat_id": chat_id, "message_id": msg_id})
        return bool(res)

    async def call(self, meth: str, **kw: Any) -> Any:
        return await self.req(meth, {k: v for k, v in kw.items() if v is not None})

    async def spin(self) -> None:
        await self.boot()
        while not self.stop_ev.is_set():
            try:
                if self._offset_dirty:
                    await self._persist_offset()
                res = await self.req(
                    "getUpdates",
                    {
                        "offset": self.off,
                        "timeout": self.timeout,
                        "allowed_updates": [],
                    },
                )
                if not isinstance(res, list):
                    raise BotAPIError("getUpdates", 200, "Bot API getUpdates returned no update list", 200)
                for item in cast(list[object], res):
                    if self.stop_ev.is_set():
                        break
                    if not isinstance(item, dict):
                        continue
                    upd = cast(dict[str, Any], item)
                    uid: object = upd.get("update_id")
                    if isinstance(uid, str):
                        try:
                            uid = int(uid)
                        except ValueError:
                            continue
                    if type(uid) is not int or uid < self.off:
                        continue
                    pkt = self.norm(upd)
                    if pkt:
                        await self.bus.push("bot", pkt)
                    self.off = uid + 1
                    self._offset_dirty = True
                    await self._persist_offset()
            except asyncio.CancelledError:
                raise
            except (BotAPIError, FloodWaitError, OSError, self.mod().ClientError) as e:
                if self.stop_ev.is_set():
                    break
                if isinstance(e, (BotAPIUnauthorizedError, BotAPINotFoundError)):
                    self.log.critical("Bot API authentication or endpoint failure; polling stopped.")
                    self.stop_ev.set()
                    break
                detail = type(e).__name__
                self.log.error("Bot API polling failed: %s", detail)
                await self.bus.push("sys", {"kind": "err", "src": "bot", "text": detail})
                await asyncio.sleep(1.0)
