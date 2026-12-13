from __future__ import annotations

import asyncio
import hashlib
import inspect
import mimetypes
import os
import secrets
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from goygram import ext
from goygram._security.vault import vault_master
from goygram.logging import get_logger
from goygram.schema_manager import ensure_secret_schema
from goygram.sugar import html_to_entities, md_to_entities

if TYPE_CHECKING:
    from goygram.core.bus import Bus
    from goygram.transports.mtproto import MTNet

log = get_logger("goygram.secret")
_BIG_FILE_THRESHOLD = 10 * 1024 * 1024
_DEFAULT_PART_SIZE = 524288


def _derive_store_key(session_name: str) -> bytes:
    return hashlib.sha256(vault_master() + b"goygram-secret-v1:" + session_name.encode("utf-8")).digest()


def _unwrap_result(res: Any) -> dict[str, Any]:
    if isinstance(res, dict):
        d = cast(dict[str, Any], res)
        inner = d.get("result")
        if isinstance(inner, dict):
            return cast(dict[str, Any], inner)
        return d
    return {}


class SecretManager:
    def __init__(
        self,
        mt: MTNet,
        bus: Bus,
        *,
        store_path: Path | None = None,
        session_name: str = "default",
        rekey_msg_limit: int = 100,
    ) -> None:
        ensure_secret_schema(ext)
        self.mt = mt
        self.bus = bus
        self._store_path = store_path
        self._store_key = _derive_store_key(session_name) if store_path is not None else None
        self.engine = ext._SecretEngine(store_path, self._store_key, rekey_msg_limit)
        self._dh_lock = asyncio.Lock()
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    def _spawn(self, coro: Any) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            return
        task = loop.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _emit(self, event: dict[str, Any]) -> None:
        self.mt.emit_update(event)

    def _input_peer(self, chat_id: int) -> dict[str, Any]:
        info = self.engine.chat_info(chat_id)
        if info is None:
            raise KeyError(f"unknown secret chat {chat_id}")
        return {
            "_": "inputEncryptedChat",
            "chat_id": int(info["chat_id"]),
            "access_hash": int(info["access_hash"]),
        }

    async def ensure_dh_config(self) -> bytes:
        async with self._dh_lock:
            res = _unwrap_result(
                await self.mt.call(
                    "messages.getDhConfig",
                    version=self.engine.dh_version(),
                    random_length=256,
                )
            )
            kind = res.get("_")
            rnd = bytes(res.get("random") or b"")
            if kind == "messages.dhConfig":
                self.engine.set_dh_config(int(res["version"]), bytes(res["p"]), int(res["g"]))
            elif kind != "messages.dhConfigNotModified":
                raise RuntimeError(f"unexpected getDhConfig response: {kind}")
            return rnd

    async def _resolve_input_user(self, user: int | str | dict[str, Any]) -> dict[str, Any]:
        if isinstance(user, dict):
            return user
        peer_bytes = await self.mt.resolve_peer(user)
        decoded = ext.deserialize_constructor(peer_bytes)
        if isinstance(decoded, dict):
            kind = decoded.get("_")
            if kind == "inputPeerUser":
                return {
                    "_": "inputUser",
                    "user_id": int(decoded["user_id"]),
                    "access_hash": int(decoded["access_hash"]),
                }
            if kind == "inputPeerSelf":
                return {"_": "inputUserSelf"}
        raise ValueError("secret chat requires a user peer")

    async def start_chat(self, user: int | str | dict[str, Any]) -> dict[str, Any]:
        rnd = await self.ensure_dh_config()
        token, g_a = self.engine.prepare_request(rnd)
        input_user = await self._resolve_input_user(user)
        random_id = secrets.randbits(31)
        res = _unwrap_result(
            await self.mt.call(
                "messages.requestEncryption",
                user_id=input_user,
                random_id=random_id,
                g_a=g_a,
            )
        )
        chat_id = int(res["id"])
        access_hash = int(res.get("access_hash", 0))
        peer_id = int(res.get("participant_id", 0))
        self.engine.register_waiting(chat_id, access_hash, peer_id, token)
        return self.engine.chat_info(chat_id) or {"chat_id": chat_id, "state": "waiting"}

    async def accept_chat(self, chat_id: int) -> dict[str, Any]:
        info = self.engine.chat_info(chat_id)
        if info is None:
            raise KeyError(f"unknown secret chat request {chat_id}")
        rnd = await self.ensure_dh_config()
        g_b, key_fp, notify_rid, notify_pkt = self.engine.accept_chat(chat_id, rnd)
        peer = {
            "_": "inputEncryptedChat",
            "chat_id": int(info["chat_id"]),
            "access_hash": int(info["access_hash"]),
        }
        await self.mt.call(
            "messages.acceptEncryption",
            peer=peer,
            g_b=g_b,
            key_fingerprint=key_fp,
        )
        await self.mt.call(
            "messages.sendEncryptedService",
            peer=peer,
            random_id=notify_rid,
            data=notify_pkt,
        )
        return self.engine.chat_info(chat_id) or {"chat_id": chat_id, "state": "ready"}

    async def discard_chat(self, chat_id: int, *, delete_history: bool = False) -> bool:
        await self.mt.call(
            "messages.discardEncryption",
            chat_id=chat_id,
            delete_history=delete_history,
        )
        return self.engine.discard_chat(chat_id)

    async def _send_service_packet(self, chat_id: int, random_id: int, packet: bytes) -> dict[str, Any]:
        peer = self._input_peer(chat_id)
        return _unwrap_result(
            await self.mt.call(
                "messages.sendEncryptedService",
                peer=peer,
                random_id=random_id,
                data=packet,
            )
        )

    async def _send_encrypted_packet(
        self, chat_id: int, random_id: int, packet: bytes, *, silent: bool = False
    ) -> dict[str, Any]:
        peer = self._input_peer(chat_id)
        return _unwrap_result(
            await self.mt.call(
                "messages.sendEncrypted",
                peer=peer,
                random_id=random_id,
                data=packet,
                silent=silent,
            )
        )

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        parse_mode: str | None = None,
        entities: list[dict[str, Any]] | None = None,
        media: dict[str, Any] | None = None,
        ttl: int | None = None,
        reply_to_random_id: int | None = None,
        silent: bool = False,
        via_bot_name: str | None = None,
        grouped_id: int | None = None,
    ) -> dict[str, Any]:
        plain = text
        parsed_entities = entities
        if parse_mode and parsed_entities is None:
            mode = parse_mode.lower()
            if mode == "html":
                plain, parsed_entities = html_to_entities(text)
            elif mode in {"md", "markdown", "markdownv2"}:
                plain, parsed_entities = md_to_entities(text)
        random_id, packet, rekey = self.engine.encrypt_message(
            chat_id,
            plain,
            parsed_entities,
            media,
            ttl,
            reply_to_random_id,
            silent,
            via_bot_name,
            grouped_id,
        )
        sent = await self._send_encrypted_packet(chat_id, random_id, packet, silent=silent)
        if rekey is not None:
            await self._send_service_packet(chat_id, rekey[0], rekey[1])
        return {"ok": True, "chat_id": chat_id, "random_id": random_id, "result": sent}

    async def send_file(
        self,
        chat_id: int,
        source: str | os.PathLike[str] | bytes | bytearray | memoryview,
        *,
        caption: str = "",
        parse_mode: str | None = None,
        media_type: str = "document",
        mime_type: str | None = None,
        file_name: str | None = None,
        thumb: bytes = b"",
        thumb_w: int = 0,
        thumb_h: int = 0,
        w: int = 0,
        h: int = 0,
        duration: int = 0,
        ttl: int | None = None,
        reply_to_random_id: int | None = None,
        silent: bool = False,
        part_size: int = _DEFAULT_PART_SIZE,
        progress: Any = None,
    ) -> dict[str, Any]:
        file_id = secrets.randbits(63)
        sent_bytes = 0
        parts = 0
        if isinstance(source, (str, os.PathLike)):
            path = Path(os.fsdecode(source))
            resolved_name = file_name or path.name
            handle = ext._SecretDiskFile.open_upload(path)
            try:
                total_size = handle.size()
                big = total_size > _BIG_FILE_THRESHOLD
                total_parts = max(1, (total_size + part_size - 1) // part_size)
                key = handle.key()
                iv = handle.iv()
                fp = handle.fingerprint()
                while True:
                    chunk = handle.read_encrypted_chunk(part_size)
                    if not chunk:
                        break
                    if big:
                        await self.mt.call(
                            "upload.saveBigFilePart",
                            file_id=file_id,
                            file_part=parts,
                            file_total_parts=total_parts,
                            bytes=chunk,
                        )
                    else:
                        await self.mt.call(
                            "upload.saveFilePart",
                            file_id=file_id,
                            file_part=parts,
                            bytes=chunk,
                        )
                    parts += 1
                    sent_bytes = min(total_size, sent_bytes + len(chunk))
                    if progress is not None:
                        cb = progress(sent_bytes, total_size)
                        if inspect.isawaitable(cb):
                            await cb
            finally:
                handle.close()
        else:
            raw = bytes(source)
            resolved_name = file_name or "file"
            total_size = len(raw)
            big = total_size > _BIG_FILE_THRESHOLD
            encrypted_all, key, iv, fp = ext.secret_file_encrypt_bytes(raw)
            total_parts = max(1, (len(encrypted_all) + part_size - 1) // part_size)
            for idx in range(total_parts):
                chunk = encrypted_all[idx * part_size : (idx + 1) * part_size]
                if big:
                    await self.mt.call(
                        "upload.saveBigFilePart",
                        file_id=file_id,
                        file_part=idx,
                        file_total_parts=total_parts,
                        bytes=chunk,
                    )
                else:
                    await self.mt.call(
                        "upload.saveFilePart",
                        file_id=file_id,
                        file_part=idx,
                        bytes=chunk,
                    )
                parts += 1
                sent_bytes = min(total_size, sent_bytes + len(chunk))
                if progress is not None:
                    cb = progress(sent_bytes, total_size)
                    if inspect.isawaitable(cb):
                        await cb

        if big:
            input_file: dict[str, Any] = {
                "_": "inputEncryptedFileBigUploaded",
                "id": file_id,
                "parts": parts,
                "key_fingerprint": fp,
            }
        else:
            input_file = {
                "_": "inputEncryptedFileUploaded",
                "id": file_id,
                "parts": parts,
                "md5_checksum": "",
                "key_fingerprint": fp,
            }

        resolved_mime = mime_type or mimetypes.guess_type(resolved_name)[0] or "application/octet-stream"
        plain_caption = caption
        entities: list[dict[str, Any]] | None = None
        if caption and parse_mode:
            mode = parse_mode.lower()
            if mode == "html":
                plain_caption, entities = html_to_entities(caption)
            elif mode in {"md", "markdown", "markdownv2"}:
                plain_caption, entities = md_to_entities(caption)

        mtype = media_type.lower()
        if mtype == "photo":
            media: dict[str, Any] = {
                "_": "decryptedMessageMediaPhoto",
                "thumb": thumb,
                "thumb_w": thumb_w,
                "thumb_h": thumb_h,
                "w": w,
                "h": h,
                "size": total_size,
                "key": key,
                "iv": iv,
                "caption": plain_caption,
            }
        elif mtype == "video":
            media = {
                "_": "decryptedMessageMediaVideo",
                "thumb": thumb,
                "thumb_w": thumb_w,
                "thumb_h": thumb_h,
                "duration": duration,
                "mime_type": resolved_mime,
                "w": w,
                "h": h,
                "size": total_size,
                "key": key,
                "iv": iv,
                "caption": plain_caption,
            }
        elif mtype == "audio":
            media = {
                "_": "decryptedMessageMediaAudio",
                "duration": duration,
                "mime_type": resolved_mime,
                "size": total_size,
                "key": key,
                "iv": iv,
            }
        else:
            attrs: list[dict[str, Any]] = [{"_": "documentAttributeFilename", "file_name": resolved_name}]
            media = {
                "_": "decryptedMessageMediaDocument",
                "thumb": thumb,
                "thumb_w": thumb_w,
                "thumb_h": thumb_h,
                "mime_type": resolved_mime,
                "size": total_size,
                "key": key,
                "iv": iv,
                "attributes": attrs,
                "caption": plain_caption,
            }

        random_id, packet, rekey = self.engine.encrypt_message(
            chat_id,
            plain_caption if mtype == "audio" else "",
            entities,
            media,
            ttl,
            reply_to_random_id,
            silent,
        )
        peer = self._input_peer(chat_id)
        sent = _unwrap_result(
            await self.mt.call(
                "messages.sendEncryptedFile",
                peer=peer,
                random_id=random_id,
                data=packet,
                file=input_file,
                silent=silent,
            )
        )
        if rekey is not None:
            await self._send_service_packet(chat_id, rekey[0], rekey[1])
        return {"ok": True, "chat_id": chat_id, "random_id": random_id, "result": sent}

    async def download_file(
        self,
        file_info: dict[str, Any],
        key: bytes,
        iv: bytes,
        size: int,
        destination: str | os.PathLike[str] | None = None,
        *,
        limit: int = _DEFAULT_PART_SIZE,
        progress: Any = None,
    ) -> bytes | Path:
        location = {
            "_": "inputEncryptedFileLocation",
            "id": int(file_info["id"]),
            "access_hash": int(file_info["access_hash"]),
        }
        padded_size = (size + 15) & ~15
        offset = 0
        if destination is not None:
            dest_path = Path(os.fsdecode(destination))
            if dest_path.parent:
                dest_path.parent.mkdir(parents=True, exist_ok=True)
            handle = ext._SecretDiskFile.open_download(dest_path, key, iv, size)
            try:
                written = 0
                while offset < padded_size:
                    res = _unwrap_result(
                        await self.mt.call(
                            "upload.getFile",
                            location=location,
                            offset=offset,
                            limit=limit,
                        )
                    )
                    chunk = bytes(res.get("bytes") or b"")
                    if not chunk:
                        break
                    written += handle.write_encrypted_chunk(chunk)
                    offset += len(chunk)
                    if progress is not None:
                        cb = progress(written, size)
                        if inspect.isawaitable(cb):
                            await cb
                    if len(chunk) < limit:
                        break
            finally:
                handle.close()
            return dest_path

        buf = bytearray()
        while offset < padded_size:
            res = _unwrap_result(
                await self.mt.call(
                    "upload.getFile",
                    location=location,
                    offset=offset,
                    limit=limit,
                )
            )
            chunk = bytes(res.get("bytes") or b"")
            if not chunk:
                break
            buf.extend(chunk)
            offset += len(chunk)
            if progress is not None:
                cb = progress(min(len(buf), size), size)
                if inspect.isawaitable(cb):
                    await cb
            if len(chunk) < limit:
                break
        return ext.secret_file_decrypt_bytes(bytes(buf), key, iv, size)

    async def set_ttl(self, chat_id: int, seconds: int) -> dict[str, Any]:
        rid, pkt = self.engine.encrypt_service(
            chat_id,
            "decryptedMessageActionSetMessageTTL",
            {"ttl_seconds": int(seconds)},
        )
        return await self._send_service_packet(chat_id, rid, pkt)

    async def read_history(self, chat_id: int, max_date: int, *, random_ids: list[int] | None = None) -> dict[str, Any]:
        peer = self._input_peer(chat_id)
        res = _unwrap_result(await self.mt.call("messages.readEncryptedHistory", peer=peer, max_date=int(max_date)))
        if random_ids:
            rid, pkt = self.engine.encrypt_service(
                chat_id,
                "decryptedMessageActionReadMessages",
                {"random_ids": [int(x) for x in random_ids]},
            )
            await self._send_service_packet(chat_id, rid, pkt)
        return res

    async def delete_messages(self, chat_id: int, random_ids: list[int]) -> dict[str, Any]:
        rid, pkt = self.engine.encrypt_service(
            chat_id,
            "decryptedMessageActionDeleteMessages",
            {"random_ids": [int(x) for x in random_ids]},
        )
        return await self._send_service_packet(chat_id, rid, pkt)

    async def flush_history(self, chat_id: int) -> dict[str, Any]:
        rid, pkt = self.engine.encrypt_service(chat_id, "decryptedMessageActionFlushHistory", {})
        return await self._send_service_packet(chat_id, rid, pkt)

    async def send_typing(self, chat_id: int, *, typing: bool = True) -> dict[str, Any]:
        peer = self._input_peer(chat_id)
        return _unwrap_result(await self.mt.call("messages.setEncryptedTyping", peer=peer, typing=bool(typing)))

    def fingerprint(self, chat_id: int) -> dict[str, Any]:
        return self.engine.visual_fingerprint(chat_id)

    def get_chat(self, chat_id: int) -> dict[str, Any] | None:
        return self.engine.chat_info(chat_id)

    def chats(self) -> list[dict[str, Any]]:
        return self.engine.list_chats()

    def flush(self) -> None:
        self.engine.flush_store()

    async def close(self) -> None:
        if self._bg_tasks:
            for t in list(self._bg_tasks):
                t.cancel()
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)
            self._bg_tasks.clear()
        self.engine.flush_store()

    async def _send_replies(self, chat_id: int, replies: list[tuple[int, bool, bytes]]) -> None:
        for rid, is_svc, pkt in replies:
            try:
                if is_svc:
                    await self._send_service_packet(chat_id, rid, pkt)
                else:
                    await self._send_encrypted_packet(chat_id, rid, pkt)
            except Exception as exc:
                log.debug("Secret auto-reply failed for chat %s: %s", chat_id, exc)

    def handle_update(self, update: dict[str, Any]) -> bool:
        utype = str(update.get("_", ""))
        if utype == "updateEncryption":
            chat = update.get("chat")
            if not isinstance(chat, dict):
                return True
            chat_d = cast(dict[str, Any], chat)
            ctype = str(chat_d.get("_", ""))
            chat_id = int(chat_d.get("id", 0))
            if ctype == "encryptedChatRequested":
                access_hash = int(chat_d.get("access_hash", 0))
                admin_id = int(chat_d.get("admin_id", 0))
                g_a = bytes(chat_d.get("g_a") or b"")
                try:
                    self.engine.register_requested(chat_id, access_hash, admin_id, g_a)
                except Exception as exc:
                    log.warning("Invalid secret chat request %s: %s", chat_id, exc)
                    return True
                self._emit(
                    {
                        "kind": "secret_request",
                        "chat_id": chat_id,
                        "access_hash": access_hash,
                        "from_id": admin_id,
                        "peer_id": admin_id,
                        "date": int(update.get("date", chat_d.get("date", 0))),
                        "raw": chat_d,
                    }
                )
            elif ctype == "encryptedChat":
                access_hash = int(chat_d.get("access_hash", 0))
                peer_id = int(chat_d.get("participant_id", 0))
                g_b = bytes(chat_d.get("g_a_or_b") or b"")
                key_fp = int(chat_d.get("key_fingerprint", 0))
                try:
                    rid, notify_pkt = self.engine.finish_request(chat_id, access_hash, peer_id, g_b, key_fp)
                except Exception as exc:
                    log.warning("Secret chat finish failed for %s: %s", chat_id, exc)
                    return True
                self._spawn(self._send_replies(chat_id, [(rid, True, notify_pkt)]))
                self._emit(
                    {
                        "kind": "secret_update",
                        "action": "ready",
                        "chat_id": chat_id,
                        "peer_id": peer_id,
                        "key_fingerprint": key_fp,
                        "date": int(update.get("date", 0)),
                        "raw": chat_d,
                    }
                )
            elif ctype == "encryptedChatDiscarded":
                self.engine.discard_chat(chat_id)
                self._emit(
                    {
                        "kind": "secret_update",
                        "action": "discarded",
                        "chat_id": chat_id,
                        "history_deleted": bool(chat_d.get("history_deleted", False)),
                        "date": int(update.get("date", 0)),
                        "raw": chat_d,
                    }
                )
            elif ctype == "encryptedChatWaiting":
                self._emit(
                    {
                        "kind": "secret_update",
                        "action": "waiting",
                        "chat_id": chat_id,
                        "peer_id": int(chat_d.get("participant_id", 0)),
                        "date": int(update.get("date", 0)),
                        "raw": chat_d,
                    }
                )
            return True

        if utype == "updateNewEncryptedMessage":
            msg = update.get("message")
            if not isinstance(msg, dict):
                return True
            msg_d = cast(dict[str, Any], msg)
            chat_id = int(msg_d.get("chat_id", 0))
            raw_bytes = bytes(msg_d.get("bytes") or b"")
            date = int(msg_d.get("date", 0))
            file_obj = msg_d.get("file")
            try:
                events, replies = self.engine.decrypt_incoming(chat_id, raw_bytes, date, file_obj)
            except Exception as exc:
                log.warning("Secret message decrypt failed for chat %s: %s", chat_id, exc)
                return True
            if replies:
                self._spawn(self._send_replies(chat_id, replies))
            for ev in events:
                self._emit(ev)
            return True

        if utype == "updateEncryptedMessagesRead":
            self._emit(
                {
                    "kind": "secret_read",
                    "action": "read_history",
                    "chat_id": int(update.get("chat_id", 0)),
                    "max_date": int(update.get("max_date", 0)),
                    "date": int(update.get("date", 0)),
                    "raw": update,
                }
            )
            return True

        if utype == "updateEncryptedChatTyping":
            self._emit(
                {
                    "kind": "secret_update",
                    "action": "typing",
                    "chat_id": int(update.get("chat_id", 0)),
                    "raw": update,
                }
            )
            return True

        return False
