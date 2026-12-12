from __future__ import annotations

import secrets
from typing import Any, cast
from goygram._client_media import guess_mime as _guess_mime, input_upload as _input_upload
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from goygram._client_core import AppCore


async def get_stars_balance(self: AppCore, *, via: str | None = None) -> Any:
    """Get the MTProto account's Telegram Stars balance."""
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer("me")
    return await self.mt_req("payments.getStarsStatus", peer=peer)


async def get_star_gifts(self: AppCore, *, hash: int = 0, via: str | None = None) -> Any:
    """Fetch the list of Telegram Star Gifts available to the account."""
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    return await self.mt_req("payments.getStarGifts", hash=int(hash))


async def send_star_gift(
    self: AppCore,
    chat_id: int | str,
    gift_id: int | str,
    *,
    message: str | None = None,
    hide_name: bool = False,
    via: str | None = None,
) -> Any:
    """Send a Telegram Star Gift through the MTProto payment flow."""
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(self.raw_chat(chat_id))
    invoice: dict[str, Any] = {"_": "inputInvoiceStarGift", "peer": peer, "gift_id": int(gift_id)}
    if message is not None:
        invoice["message"] = {"_": "textWithEntities", "text": message}
    if hide_name:
        invoice["hide_name"] = True
    form: dict[str, Any] | None = await self.mt_req("payments.getPaymentForm", invoice=invoice)
    form_id = form.get("form_id")
    while form_id is None and isinstance(form, dict):
        form = cast("dict[str, Any] | None", form.get("result"))
        form_id = form.get("form_id") if isinstance(form, dict) else None
    return await self.mt_req("payments.sendStarsForm", form_id=form_id, invoice=invoice)


async def get_stories(
    self: AppCore, chat_id: int | str, *, ids: list[int] | None = None, via: str | None = None
) -> Any:
    """Fetch stories for a peer through MTProto."""
    transport = self.via(chat_id, via)
    target = self.raw_chat(chat_id)
    if transport == "bot":
        return await self.bot_req("getChat", chat_id=target)
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(target)
    if ids:
        return await self.mt_req("stories.getStoriesByID", peer=peer, id=[int(i) for i in ids])
    return await self.mt_req("stories.getPeerStories", peer=peer)


async def story_media(self: AppCore, source: Any) -> dict[str, Any]:
    if isinstance(source, dict) and str(cast(dict[str, Any], source).get("_", "")).startswith("inputMedia"):
        return cast(dict[str, Any], source)
    upload = await self.upload_file(source)
    file = _input_upload(upload)
    mime = _guess_mime(source, "photo")
    if mime.startswith("image/"):
        return {"_": "inputMediaUploadedPhoto", "file": file}
    return {
        "_": "inputMediaUploadedDocument",
        "file": file,
        "mime_type": mime,
        "attributes": [{"_": "documentAttributeFilename", "file_name": upload["name"]}],
    }


async def send_story(
    self: AppCore,
    chat_id: int | str,
    media: Any,
    caption: str | None = None,
    *,
    pinned: bool = False,
    period: int = 86400,
    privacy: list[dict[str, Any]] | None = None,
    via: str | None = None,
    **kw: Any,
) -> Any:
    """Publish a Telegram story through MTProto."""
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(self.raw_chat(chat_id))
    doc = await story_media(self, media)
    data: dict[str, Any] = {
        "peer": peer,
        "media": doc,
        "privacy_rules": privacy or [{"_": "inputPrivacyValueAllowAll"}],
    }
    if caption:
        data["caption"] = caption
    if pinned:
        data["pinned"] = True
    if period != 86400:
        data["period"] = int(period)
    data.update(kw)
    return await self.mt_req("stories.sendStory", random_id=secrets.randbits(63), **data)


async def edit_story(
    self: AppCore,
    chat_id: int | str,
    story_id: int,
    *,
    caption: str | None = None,
    privacy: list[dict[str, Any]] | None = None,
    media: Any | None = None,
    via: str | None = None,
) -> Any:
    """Update the caption, media, or privacy of an existing story."""
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(self.raw_chat(chat_id))
    data: dict[str, Any] = {"peer": peer, "id": int(story_id)}
    if media is not None:
        data["media"] = await story_media(self, media)
    if caption is not None:
        data["caption"] = caption
    if privacy is not None:
        data["privacy_rules"] = privacy
    return await self.mt_req("stories.editStory", **data)


async def delete_story(self: AppCore, chat_id: int | str, story_ids: list[int] | int, via: str | None = None) -> Any:
    """Delete one or more Telegram stories."""
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(self.raw_chat(chat_id))
    ids = [int(story_ids)] if isinstance(story_ids, int) else [int(i) for i in story_ids]
    return await self.mt_req("stories.deleteStories", peer=peer, id=ids)


async def read_stories(self: AppCore, chat_id: int | str, max_id: int, via: str | None = None) -> Any:
    """Mark stories through the supplied story ID as read."""
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(self.raw_chat(chat_id))
    return await self.mt_req("stories.readStories", peer=peer, max_id=int(max_id))


async def get_story_views(self: AppCore, chat_id: int | str, story_ids: list[int] | int, via: str | None = None) -> Any:
    """Get view counts for one or more Telegram stories."""
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(self.raw_chat(chat_id))
    ids = [int(story_ids)] if isinstance(story_ids, int) else [int(i) for i in story_ids]
    return await self.mt_req("stories.getStoriesViews", peer=peer, id=ids)


async def export_story_link(self: AppCore, chat_id: int | str, story_id: int, via: str | None = None) -> Any:
    """Request a shareable link for a story."""
    if self.mt is None:
        raise RuntimeError("mt net is not configured")
    peer = await self.mt.resolve_peer(self.raw_chat(chat_id))
    return await self.mt_req("stories.exportStoryLink", peer=peer, id=int(story_id))
