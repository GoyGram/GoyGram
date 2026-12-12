from __future__ import annotations

import asyncio
import inspect
import secrets
from collections.abc import Awaitable, Buffer, Callable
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
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".mp4": "video/mp4",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".pdf": "application/pdf",
    ".zip": "application/zip",
    ".tar": "application/x-tar",
    ".gz": "application/gzip",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".json": "application/json",
    ".xml": "application/xml",
    ".py": "text/x-python",
    ".js": "text/javascript",
    ".html": "text/html",
    ".css": "text/css",
    ".apk": "application/vnd.android.package-archive",
    ".so": "application/x-sharedlib",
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


_BOT_FILE_MEDIA = ("document", "video", "audio", "voice", "sticker", "animation", "video_note")
_BOT_MESSAGE_FIELDS = (
    "message",
    "edited_message",
    "channel_post",
    "edited_channel_post",
    "business_message",
    "edited_business_message",
)


def _media_dict(value: object) -> dict[str, Any] | None:
    return cast(dict[str, Any], value) if isinstance(value, dict) else None


def _photo_rank(item: dict[str, Any]) -> tuple[int, int]:
    width, height, size = item.get("width"), item.get("height"), item.get("file_size")
    area = width * height if isinstance(width, int) and isinstance(height, int) else 0
    return area, size if isinstance(size, int) else 0


def _bot_media_file_id(source: object) -> str | None:
    if not isinstance(source, dict):
        return None
    values = cast(dict[str, Any], source)
    for key in ("file_id", *_BOT_FILE_MEDIA):
        item: object = values.get(key)
        nested = _media_dict(item)
        file_id: object = nested.get("file_id") if nested is not None else item if key == "file_id" else None
        if isinstance(file_id, str) and file_id:
            return file_id
    photo = values.get("photo")
    if isinstance(photo, list):
        best: dict[str, Any] | None = None
        rank = (-1, -1)
        for item in cast(list[object], photo):
            if not isinstance(item, dict):
                continue
            data = cast(dict[str, Any], item)
            file_id = data.get("file_id")
            if isinstance(file_id, str) and file_id:
                current = _photo_rank(data)
                if current >= rank:
                    rank, best = current, data
        if best is not None:
            return cast(str, best["file_id"])
    return None


def _bot_message_file_id(source: object) -> str | None:
    found = _bot_media_file_id(source)
    if found is not None or not isinstance(source, dict):
        return found
    values = cast(dict[str, Any], source)
    for key in _BOT_MESSAGE_FIELDS:
        found = _bot_media_file_id(values.get(key))
        if found is not None:
            return found
    return None


async def _bot_file(source: Any, filename: str | None = None) -> Any:
    if isinstance(source, Path):
        path, explicit = source, True
    elif isinstance(source, str) and not source.startswith(("http://", "https://", "attach://")):
        explicit = source.startswith("file://")
        path = Path(source[7:] if explicit else source)
    else:
        return source
    if not explicit and not await asyncio.to_thread(path.is_file):
        return source
    from goygram.transports._botapi_files import PathUpload

    return PathUpload(path, filename or path.name)


async def _album_media(
    call: Callable[..., Awaitable[dict[str, Any]]], peer: Any, media: dict[str, Any]
) -> dict[str, Any]:
    kind = media.get("_")
    if kind in ("inputMediaUploadedPhoto", "inputMediaPhotoExternal"):
        field, ctor, input_ctor, optional = (
            "photo",
            "inputMediaPhoto",
            "inputPhoto",
            ("spoiler", "ttl_seconds", "live_photo", "video"),
        )
    elif kind in ("inputMediaUploadedDocument", "inputMediaDocumentExternal"):
        field, ctor, input_ctor, optional = (
            "document",
            "inputMediaDocument",
            "inputDocument",
            ("spoiler", "ttl_seconds", "video_cover", "video_timestamp"),
        )
    else:
        return media
    result = await call("messages.uploadMedia", peer=peer, media=media)
    obj = result.get(field)
    if not isinstance(obj, dict):
        raise RuntimeError(f"messages.uploadMedia did not return a {field}")
    record = cast(dict[str, object], obj)
    ref = record.get("file_reference")
    if (
        not isinstance(record.get("id"), int)
        or not isinstance(record.get("access_hash"), int)
        or not isinstance(ref, (bytes, bytearray, memoryview))
    ):
        raise RuntimeError(f"messages.uploadMedia returned an invalid {field} reference")
    return {
        "_": ctor,
        "id": {
            "_": input_ctor,
            "id": record["id"],
            "access_hash": record["access_hash"],
            "file_reference": bytes(cast(Buffer, ref)),
        },
        **{key: media[key] for key in optional if key in media},
    }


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
        """Download a Bot API file by ID or write it to an optional destination."""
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
            return {
                "_": "inputDocumentFileLocation",
                "id": doc["id"],
                "access_hash": doc["access_hash"],
                "file_reference": bytes(ref),
                "thumb_size": "",
            }
        if isinstance(photo, dict) and isinstance(photo.get("id"), int) and isinstance(photo.get("access_hash"), int):
            ref = photo.get("file_reference", b"")
            if isinstance(ref, str):
                try:
                    ref = bytes.fromhex(ref)
                except ValueError:
                    ref = ref.encode("utf-8")
            return {
                "_": "inputPhotoFileLocation",
                "id": photo["id"],
                "access_hash": photo["access_hash"],
                "file_reference": bytes(ref),
                "thumb_size": photo.get("largest_size", ""),
            }
        return None

    async def download_media(
        self, source: Any, destination: str, *, via: str | None = None, progress: Any = None
    ) -> Any:
        """Download media from a message, file ID, or message reference to a destination."""
        src_kind: object = None
        raw: dict[str, Any] | None
        media: object
        origin: dict[str, Any] | None = None
        if (
            isinstance(source, tuple)
            and len(cast(tuple[object, ...], source)) == 2
            and isinstance(source[0], (int, str))
            and isinstance(source[1], int)
        ):
            origin = {"peer": source[0], "msg_id": int(source[1])}
            source = await self.get_msg(source[0], source[1], via=via)
        if isinstance(source, dict):
            raw = cast(dict[str, Any], source)
            src_kind = raw.get("src")
            media = raw.get("media", raw)
            if origin is None and isinstance(raw.get("msg_id"), int) and raw.get("chat_id") is not None:
                origin = {"peer": raw["chat_id"], "msg_id": raw["msg_id"]}
        else:
            receiver = cast(object, source)
            src_kind = getattr(receiver, "src", None)
            media = getattr(receiver, "media", None)
            raw = _media_dict(getattr(receiver, "raw", None))
            if media is None and raw is not None:
                media = raw.get("media", raw)
        if via is not None:
            src_kind = "bot" if self.via(0, via) == "bot" else "mt"
        if src_kind not in ("mt", "mtproto"):
            raw_update: object = raw.get("raw") if raw is not None else None
            file_id = _bot_message_file_id(media) or _bot_message_file_id(raw) or _bot_message_file_id(raw_update)
            if file_id is not None or src_kind == "bot":
                bot = self.bot
                if bot is None:
                    raise RuntimeError("bot net is not configured")
                if file_id is None:
                    raise ValueError("message has no downloadable Bot API file_id")
                if progress is None:
                    return await bot.download_file(file_id, destination)
                return await bot.download_file(file_id, destination, progress=progress)
        if self.mt is None:
            raise RuntimeError("mt net is not configured")
        location = self._media_location(media) or self._media_location(raw)
        if location is None:
            raise ValueError("no downloadable media found in source")
        details = _media_dict(media)
        media_source: object = {**details, "message": origin} if origin is not None and details is not None else media
        if progress is not None:
            doc = (
                _media_dict(details.get("document") or details.get("photo") or details) if details is not None else None
            )
            size: object = doc.get("size") if doc is not None else None
            wrap_total = size if isinstance(size, int) else 0

            async def progress_cb(done: int, reported_total: int) -> None:
                result = progress(done, wrap_total or reported_total or done)
                if inspect.isawaitable(result):
                    await result

            return await self.mt.download_file(location, destination, progress=progress_cb, media_source=media_source)
        return await self.mt.download_file(location, destination, media_source=media_source)

    async def upload_file(self, source: Any, **kw: Any) -> Any:
        """Upload MTProto file parts and return the input-file metadata."""
        if self.mt is None:
            raise RuntimeError("mt net is not configured")
        return await self.mt.upload_file(source, **kw)

    async def charged_upload(self, source: Any, **kw: Any) -> Any:
        """Upload MTProto file parts using parallel charged connections."""
        if self.mt is None:
            raise RuntimeError("mt net is not configured")
        from goygram.transports.charged import charged_upload

        return await charged_upload(self.mt, source, **kw)

    async def charged_download(self, location: Any, destination: Any, **kw: Any) -> int:
        """Download from an MTProto file location using parallel charged connections."""
        if self.mt is None:
            raise RuntimeError("mt net is not configured")
        from goygram.transports.charged import charged_download

        return await charged_download(self.mt, location, destination, **kw)

    async def send_photo(
        self,
        chat_id: int | str,
        photo: Any,
        caption: str | None = None,
        *,
        via: str | None = None,
        reply_to: int | None = None,
        kbd: Any | None = None,
        **kw: Any,
    ) -> Any:
        """Send a photo with an optional caption, reply target, or keyboard."""
        return await self.send_media(chat_id, photo, "photo", caption, via=via, reply_to=reply_to, kbd=kbd, **kw)

    async def send_doc(
        self,
        chat_id: int | str,
        doc: Any,
        caption: str | None = None,
        *,
        via: str | None = None,
        reply_to: int | None = None,
        kbd: Any | None = None,
        **kw: Any,
    ) -> Any:
        """Send a document without treating its contents as a photo or video."""
        return await self.send_media(chat_id, doc, "document", caption, via=via, reply_to=reply_to, kbd=kbd, **kw)

    async def send_audio(
        self,
        chat_id: int | str,
        audio: Any,
        caption: str | None = None,
        *,
        via: str | None = None,
        reply_to: int | None = None,
        kbd: Any | None = None,
        **kw: Any,
    ) -> Any:
        """Send audio as a Telegram audio attachment."""
        return await self.send_media(chat_id, audio, "audio", caption, via=via, reply_to=reply_to, kbd=kbd, **kw)

    async def send_video(
        self,
        chat_id: int | str,
        video: Any,
        caption: str | None = None,
        *,
        via: str | None = None,
        reply_to: int | None = None,
        kbd: Any | None = None,
        **kw: Any,
    ) -> Any:
        """Send a video with an optional caption, reply target, or keyboard."""
        return await self.send_media(chat_id, video, "video", caption, via=via, reply_to=reply_to, kbd=kbd, **kw)

    async def send_voice(
        self,
        chat_id: int | str,
        voice: Any,
        caption: str | None = None,
        *,
        via: str | None = None,
        reply_to: int | None = None,
        kbd: Any | None = None,
        **kw: Any,
    ) -> Any:
        """Send an audio file as a Telegram voice message."""
        return await self.send_media(chat_id, voice, "voice", caption, via=via, reply_to=reply_to, kbd=kbd, **kw)

    async def send_sticker(
        self,
        chat_id: int | str,
        sticker: Any,
        *,
        via: str | None = None,
        reply_to: int | None = None,
        kbd: Any | None = None,
        **kw: Any,
    ) -> Any:
        """Send a sticker through the selected transport."""
        return await self.send_media(chat_id, sticker, "sticker", None, via=via, reply_to=reply_to, kbd=kbd, **kw)

    async def send_animation(
        self,
        chat_id: int | str,
        anim: Any,
        caption: str | None = None,
        *,
        via: str | None = None,
        reply_to: int | None = None,
        kbd: Any | None = None,
        **kw: Any,
    ) -> Any:
        """Send an animation through the selected transport."""
        return await self.send_media(chat_id, anim, "animation", caption, via=via, reply_to=reply_to, kbd=kbd, **kw)

    async def send_media(
        self,
        chat_id: int | str,
        source: Any,
        kind: str,
        caption: str | None = None,
        *,
        via: str | None = None,
        reply_to: int | None = None,
        kbd: Any | None = None,
        file_name: str | None = None,
        **kw: Any,
    ) -> Any:
        """Send one media attachment through the selected Bot API or MTProto transport."""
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
            else:
                data[kind] = await _bot_file(source, file_name)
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
                    "attributes": [
                        {"_": "documentAttributeSticker", "alt": "", "stickerset": {"_": "inputStickerSetEmpty"}}
                    ],
                }
            else:
                attrs: list[dict[str, Any]] = [{"_": "documentAttributeFilename", "file_name": up["name"]}]
                p = source if isinstance(source, (str, Path)) else None
                dur = None
                if p is not None and kind in {"audio", "voice", "video"}:
                    from goygram.sugar import media_duration

                    dur = await asyncio.to_thread(media_duration, str(p))
                if kind in {"audio", "voice"}:
                    if kind == "voice":
                        attrs.append({"_": "documentAttributeAudio", "voice": True, "duration": dur or 0})
                    else:
                        attrs.append(
                            {
                                "_": "documentAttributeAudio",
                                "voice": False,
                                "duration": dur or 0,
                                "title": Path(p).stem if p else up["name"],
                                "performer": "",
                            }
                        )
                elif kind == "video" and dur:
                    attrs.append({"_": "documentAttributeVideo", "duration": dur, "w": 0, "h": 0})
                media = {
                    "_": "inputMediaUploadedDocument",
                    "file": file_obj,
                    "mime_type": guess_mime(source, kind),
                    "attributes": attrs,
                }
            media_raw = media
        else:
            media_raw = cast(dict[str, Any], source)
        data = dict(kw)
        entities = data.pop("caption_entities", None)
        if entities is not None:
            data.setdefault("entities", entities)
        if data.get("entities") is not None:
            data.pop("parse_mode", None)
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
        return await self.mt_req(
            "messages.sendMedia", peer=peer, media=media_raw, random_id=secrets.randbits(63), **data
        )

    async def send_media_group(
        self, chat_id: int | str, media: list[Any], *, via: str | None = None, reply_to: int | None = None, **kw: Any
    ) -> Any:
        """Send an album from media items, local files, or supported references."""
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
            for item in group:
                for field in ("media", "thumbnail", "cover"):
                    if field in item:
                        item[field] = await _bot_file(item[field])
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
                    im = {
                        "_": "inputMediaUploadedDocument",
                        "file": file,
                        "mime_type": guess_mime(source, kind),
                        "attributes": [{"_": "documentAttributeFilename", "file_name": info["name"]}],
                    }
            im = await _album_media(self.mt_req, peer, im)
            single: dict[str, Any] = {
                "_": "inputSingleMedia",
                "media": im,
                "random_id": secrets.randbits(63),
                "message": caption,
            }
            if entities is not None:
                single["entities"] = entities
            singles.append(single)
        if reply_to is not None:
            data["reply_to"] = {"_": "inputReplyToMessage", "reply_to_msg_id": int(reply_to)}
        return await self.mt_req("messages.sendMultiMedia", peer=peer, multi_media=singles, **data)
