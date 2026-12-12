from __future__ import annotations

import asyncio
import inspect
import secrets
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from goygram.api.types import dump

if TYPE_CHECKING:
    from goygram.transports.botapi import BotNet
    from goygram.transports.mtproto import MTNet


_SEND_METHODS = {
    "photo": "sendPhoto",
    "document": "sendDocument",
    "audio": "sendAudio",
    "video": "sendVideo",
    "voice": "sendVoice",
    "sticker": "sendSticker",
    "animation": "sendAnimation",
    "video_note": "sendVideoNote",
}

_MIME_GUESS = {
    "photo": "image/jpeg",
    "audio": "audio/mpeg",
    "video": "video/mp4",
    "voice": "audio/ogg",
    "sticker": "image/webp",
    "animation": "video/mp4",
    "document": "application/octet-stream",
}

_MIME_EXT = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif",
    ".mp4": "video/mp4", ".mkv": "video/x-matroska", ".webm": "video/webm", ".mov": "video/quicktime",
    ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".opus": "audio/opus", ".wav": "audio/wav", ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".pdf": "application/pdf", ".zip": "application/zip", ".tar": "application/x-tar", ".gz": "application/gzip",
    ".txt": "text/plain", ".md": "text/markdown", ".json": "application/json", ".xml": "application/xml",
    ".py": "text/x-python", ".js": "text/javascript", ".html": "text/html", ".css": "text/css",
    ".apk": "application/vnd.android.package-archive", ".so": "application/x-sharedlib",
}


def input_upload(info: dict[str, Any]) -> dict[str, Any]:
    output = {key: info[key] for key in ("id", "parts", "name")}
    if info.get("big"):
        output["_"] = "inputFileBig"
    else:
        output["_"] = "inputFile"
        output["md5_checksum"] = info.get("md5", "")
    return output


def guess_mime(source: Any, kind: str) -> str:
    name = ""
    if isinstance(source, (str, Path)):
        name = str(source)
    elif isinstance(source, dict):
        name = str(cast(dict[str, object], source).get("name", ""))
    elif hasattr(source, "name"):
        name = str(source.name)
    dot = name.rfind(".")
    if dot > 0:
        ext = name[dot:].lower()
        if ext in _MIME_EXT:
            if kind == "voice" and _MIME_EXT[ext] != "audio/ogg":
                return "audio/ogg"
            return _MIME_EXT[ext]
    return _MIME_GUESS.get(kind, "application/octet-stream")


class ClientMedia:
    if TYPE_CHECKING:
        bot: BotNet | None
        mt: MTNet | None

        def via(self, chat_id: int | str, via: str | None = None) -> str: ...
        def raw_chat(self, chat_id: int | str) -> int | str: ...
        async def get_msg(self, chat_id: int | str, msg_id: int, via: str | None = None) -> Any: ...
        async def bot_req(self, meth: str, **kw: Any) -> Any: ...
        async def mt_req(self, act: str, **kw: Any) -> dict[str, Any]: ...

    async def download_file(self, file_id: str | dict[str, Any], destination: str | None = None) -> Any:
        if self.bot is not None and isinstance(file_id, str) and not str(file_id).startswith("{"):
            return await self.bot.download_file(file_id, destination)
        if self.mt is None:
            raise RuntimeError("mt net is not configured")
        return await self.mt.download_file(file_id, destination)

    def _media_location(self, media: Any) -> dict[str, Any] | None:
        if not isinstance(media, dict):
            return None
        media = cast(dict[str, Any], media)
        doc: dict[str, Any] | None = media.get("document") if isinstance(media.get("document"), dict) else None
        photo: dict[str, Any] | None = media.get("photo") if isinstance(media.get("photo"), dict) else None
        if doc is None and media.get("_") == "document":
            doc = media
        if photo is None and media.get("_") == "photo":
            photo = media
        if isinstance(doc, dict) and isinstance(doc.get("id"), int) and isinstance(doc.get("access_hash"), int):
            ref = doc.get("file_reference", b"")
            if isinstance(ref, str):
                try:
                    ref = bytes.fromhex(ref)
                except ValueError:
                    ref = ref.encode("utf-8")
            return {"_": "inputDocumentFileLocation", "id": doc["id"], "access_hash": doc["access_hash"], "file_reference": bytes(ref), "thumb_size": ""}
        if isinstance(photo, dict) and isinstance(photo.get("id"), int) and isinstance(photo.get("access_hash"), int):
            ref = photo.get("file_reference", b"")
            if isinstance(ref, str):
                try:
                    ref = bytes.fromhex(ref)
                except ValueError:
                    ref = ref.encode("utf-8")
            return {"_": "inputPhotoFileLocation", "id": photo["id"], "access_hash": photo["access_hash"], "file_reference": bytes(ref), "thumb_size": photo.get("largest_size", "")}
        return None

    async def download_media(self, source: Any, destination: str, *, via: str | None = None, progress: Any = None) -> Any:
        media: dict[str, Any] | None = None
        src_kind = None
        origin: dict[str, Any] | None = None
        if isinstance(source, tuple) and len(cast(tuple[object, ...], source)) == 2 and isinstance(source[0], (int, str)) and isinstance(source[1], int):
            origin = {"peer": source[0], "msg_id": int(source[1])}
            source = await self.get_msg(source[0], source[1], via=via)
        if isinstance(source, dict):
            source = cast(dict[str, Any], source)
            src_kind = source.get("src")
            media = source.get("media") if isinstance(source.get("media"), dict) else source
            if origin is None and isinstance(source.get("msg_id"), int) and source.get("chat_id") is not None:
                origin = {"peer": source.get("chat_id"), "msg_id": int(cast(int, source.get("msg_id")))}
        else:
            src_kind = getattr(cast(object, source), "src", None)
            media = getattr(cast(object, source), "media", None)
            raw: dict[str, Any] | None = getattr(cast(object, source), "raw", None)
            if media is None and isinstance(raw, dict):
                media = raw.get("media")
        if via is not None:
            src_kind = "bot" if self.via(0, via) == "bot" else "mtproto"
        if src_kind == "bot" and self.bot is not None and isinstance(media, dict):
            doc: dict[str, Any] | None = media.get("document") if isinstance(media.get("document"), dict) else media
            file_id = doc.get("file_id") if isinstance(doc, dict) else None
            if file_id:
                return await self.bot.download_file(file_id, destination)
        if self.mt is None:
            raise RuntimeError("mt net is not configured")
        location = self._media_location(media) or self._media_location(source if isinstance(source, dict) else getattr(cast(object, source), "raw", None))
        if location is None:
            raise ValueError("no downloadable media found in source")
        media_source: Any = {**media, "message": origin} if (origin is not None and isinstance(media, dict)) else media
        if progress is not None:
            size = 0
            doc = media.get("document") if isinstance(media, dict) and isinstance(media.get("document"), dict) else media
            if isinstance(doc, dict):
                size = int(doc.get("size") or 0)
            wrap_total = size

            if inspect.iscoroutinefunction(progress):
                async def async_progress_cb(done: int, _t: int) -> Any:
                    return await progress(done, wrap_total or done)
                progress_cb = async_progress_cb
            else:
                def sync_progress_cb(done: int, _t: int) -> None:
                    progress(done, wrap_total or done)
                progress_cb = sync_progress_cb
            return await self.mt.download_file(location, destination, progress=progress_cb, media_source=media_source)
        return await self.mt.download_file(location, destination, media_source=media_source)

    async def upload_file(self, source: Any, **kw: Any) -> Any:
        if self.mt is None:
            raise RuntimeError("mt net is not configured")
        return await self.mt.upload_file(source, **kw)

    async def charged_upload(self, source: Any, **kw: Any) -> Any:
        if self.mt is None:
            raise RuntimeError("mt net is not configured")
        from goygram.transports.charged import charged_upload
        return await charged_upload(self.mt, source, **kw)

    async def charged_download(self, location: Any, destination: Any, **kw: Any) -> int:
        if self.mt is None:
            raise RuntimeError("mt net is not configured")
        from goygram.transports.charged import charged_download
        return await charged_download(self.mt, location, destination, **kw)

    async def send_photo(self, chat_id: int | str, photo: Any, caption: str | None = None, *, via: str | None = None, reply_to: int | None = None, kbd: Any | None = None, **kw: Any) -> Any:
        return await self.send_media(chat_id, photo, "photo", caption, via=via, reply_to=reply_to, kbd=kbd, **kw)

    async def send_doc(self, chat_id: int | str, doc: Any, caption: str | None = None, *, via: str | None = None, reply_to: int | None = None, kbd: Any | None = None, **kw: Any) -> Any:
        return await self.send_media(chat_id, doc, "document", caption, via=via, reply_to=reply_to, kbd=kbd, **kw)

    async def send_audio(self, chat_id: int | str, audio: Any, caption: str | None = None, *, via: str | None = None, reply_to: int | None = None, kbd: Any | None = None, **kw: Any) -> Any:
        return await self.send_media(chat_id, audio, "audio", caption, via=via, reply_to=reply_to, kbd=kbd, **kw)

    async def send_video(self, chat_id: int | str, video: Any, caption: str | None = None, *, via: str | None = None, reply_to: int | None = None, kbd: Any | None = None, **kw: Any) -> Any:
        return await self.send_media(chat_id, video, "video", caption, via=via, reply_to=reply_to, kbd=kbd, **kw)

    async def send_voice(self, chat_id: int | str, voice: Any, caption: str | None = None, *, via: str | None = None, reply_to: int | None = None, kbd: Any | None = None, **kw: Any) -> Any:
        return await self.send_media(chat_id, voice, "voice", caption, via=via, reply_to=reply_to, kbd=kbd, **kw)

    async def send_sticker(self, chat_id: int | str, sticker: Any, *, via: str | None = None, reply_to: int | None = None, kbd: Any | None = None, **kw: Any) -> Any:
        return await self.send_media(chat_id, sticker, "sticker", None, via=via, reply_to=reply_to, kbd=kbd, **kw)

    async def send_animation(self, chat_id: int | str, anim: Any, caption: str | None = None, *, via: str | None = None, reply_to: int | None = None, kbd: Any | None = None, **kw: Any) -> Any:
        return await self.send_media(chat_id, anim, "animation", caption, via=via, reply_to=reply_to, kbd=kbd, **kw)

    async def send_media(self, chat_id: int | str, source: Any, kind: str, caption: str | None = None, *, via: str | None = None, reply_to: int | None = None, kbd: Any | None = None, file_name: str | None = None, **kw: Any) -> Any:
        transport = self.via(chat_id, via)
        target = self.raw_chat(chat_id)
        if transport == "bot":
            data = dict(kw)
            if caption is not None:
                data["caption"] = caption
            if reply_to is not None:
                data["reply_parameters"] = {"message_id": reply_to}
            if kbd is not None:
                data["reply_markup"] = dump(kbd)
            if isinstance(source, (bytes, bytearray)):
                data[kind] = (file_name or "file.bin", bytes(source))
            elif isinstance(source, str) and (source.startswith("http://") or source.startswith("https://")):
                data[kind] = source
            elif isinstance(source, (str, Path)):
                from goygram.transports._botapi_files import PathUpload

                if isinstance(source, Path):
                    path, force_file = source, True
                else:
                    force_file = source.startswith("file://")
                    path = Path(source[7:] if force_file else source)
                if force_file or await asyncio.to_thread(path.is_file):
                    data[kind] = PathUpload(path, file_name or path.name)
                else:
                    data[kind] = str(source)
            else:
                data[kind] = source
            return await self.bot_req(_SEND_METHODS.get(kind, "sendDocument"), chat_id=target, **data)
        if self.mt is None:
            raise RuntimeError("mt net is not configured")
        from goygram.types.kbd import kbd_to_tl
        peer = await self.mt.resolve_peer(target)
        if not isinstance(source, dict) or "_" not in source:
            up = await self.mt.upload_file(source, file_name=file_name)
            file_obj = input_upload(up)
            if kind == "photo":
                media = {"_": "inputMediaUploadedPhoto", "file": file_obj}
            elif kind == "sticker":
                media = {
                    "_": "inputMediaUploadedDocument",
                    "file": file_obj,
                    "mime_type": "image/webp",
                    "attributes": [{"_": "documentAttributeSticker", "alt": "", "stickerset": {"_": "inputStickerSetEmpty"}}],
                }
            else:
                attrs: list[dict[str, Any]] = [{"_": "documentAttributeFilename", "file_name": up["name"]}]
                if kind in {"audio", "voice"}:
                    from goygram.sugar import media_duration
                    p = source if isinstance(source, (str, Path)) else None
                    dur = media_duration(str(p)) if p is not None and Path(p).exists() else None
                    if kind == "voice":
                        attrs.append({"_": "documentAttributeAudio", "voice": True, "duration": dur or 0})
                    else:
                        attrs.append({"_": "documentAttributeAudio", "voice": False, "duration": dur or 0, "title": Path(p).stem if p else up["name"], "performer": ""})
                elif kind == "video":
                    from goygram.sugar import media_duration
                    p = source if isinstance(source, (str, Path)) else None
                    dur = media_duration(str(p)) if p is not None and Path(p).exists() else None
                    if dur:
                        attrs.append({"_": "documentAttributeVideo", "duration": dur, "w": 0, "h": 0})
                media = {"_": "inputMediaUploadedDocument", "file": file_obj, "mime_type": guess_mime(source, kind), "attributes": attrs}
            media_raw = media
        else:
            media_raw = cast(dict[str, Any], source)
        data = dict(kw)
        if caption is not None:
            data["message"] = caption
        elif "message" not in data:
            data["message"] = ""
        if reply_to is not None:
            data["reply_to"] = reply_to
        if kbd is not None:
            tl_kbd = kbd_to_tl(kbd)
            if tl_kbd is not None:
                data["reply_markup"] = tl_kbd
        return await self.mt_req("messages.sendMedia", peer=peer, media=media_raw, random_id=secrets.randbits(63), **data)

    async def send_media_group(self, chat_id: int | str, media: list[Any], *, via: str | None = None, reply_to: int | None = None, **kw: Any) -> Any:
        transport = self.via(chat_id, via)
        target = self.raw_chat(chat_id)
        data = dict(kw)
        parse_mode = data.pop("parse_mode", None)
        group: list[dict[str, Any]] = []
        for value in media:
            item: dict[str, Any]
            if isinstance(value, dict) and "media" in value:
                item = dict(cast(dict[str, Any], value))
            elif isinstance(value, tuple):
                kind, source, *caption = cast(tuple[Any, ...], value)
                item = {"type": kind, "media": source}
                if caption:
                    item["caption"] = caption[0]
            else:
                item = {"type": "photo", "media": value}
            if item.get("caption") is not None and parse_mode and item.get("caption_entities") is None:
                item.setdefault("parse_mode", parse_mode)
            group.append(item)
        if transport == "bot":
            if reply_to is not None:
                data["reply_parameters"] = {"message_id": reply_to}
            return await self.bot_req("sendMediaGroup", chat_id=target, media=group, **data)
        if self.mt is None:
            raise RuntimeError("mt net is not configured")
        peer = await self.mt.resolve_peer(target)
        singles: list[dict[str, Any]] = []
        from goygram.sugar import html_to_entities, md_to_entities
        for item in group:
            kind, source = str(item.get("type", "photo")), item["media"]
            caption = str(item.get("caption") or "")
            entities = item.get("caption_entities")
            mode = str(item.get("parse_mode") or "").lower()
            if entities is None and mode in {"html", "md", "markdown", "markdownv2"}:
                caption, entities = (html_to_entities if mode == "html" else md_to_entities)(caption)
            existing = cast(dict[str, Any], source) if isinstance(source, dict) else None
            im: dict[str, Any]
            if existing is not None and str(existing.get("_", "")).startswith("inputMedia"):
                im = existing
            else:
                info = await self.mt.upload_file(source)
                file = input_upload(info)
                if kind == "photo":
                    im = {"_": "inputMediaUploadedPhoto", "file": file}
                else:
                    im = {"_": "inputMediaUploadedDocument", "file": file, "mime_type": guess_mime(source, kind), "attributes": [{"_": "documentAttributeFilename", "file_name": info["name"]}]}
            single: dict[str, Any] = {"_": "inputSingleMedia", "media": im, "random_id": secrets.randbits(63), "message": caption}
            if entities is not None:
                single["entities"] = entities
            singles.append(single)
        if reply_to is not None:
            data["reply_to"] = {"_": "inputReplyToMessage", "reply_to_msg_id": int(reply_to)}
        return await self.mt_req("messages.sendMultiMedia", peer=peer, multi_media=singles, **data)
