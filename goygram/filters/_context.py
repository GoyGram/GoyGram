# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

from collections.abc import Hashable
from typing import Any, cast

from goygram.core.fsm import FSMEngine
from goygram.types.obj import Obj
from goygram.utils import parse_decimal_int

from ._core import Filter
from ._event import event_chat_type, event_get, event_int, same_event_int

private = Filter(lambda e: event_chat_type(e) == "private", name="private")


group = Filter(lambda e: event_chat_type(e) == "group", name="group")


supergroup = Filter(lambda e: event_chat_type(e) == "supergroup", name="supergroup")


channel = Filter(lambda e: event_chat_type(e) == "channel", name="channel")


forum = Filter(
    lambda e: bool(event_get(e, "is_forum") or event_get(e, "chat", "is_forum")),
    name="forum",
)


class chat_type(Filter):
    def __init__(self, ct: str):
        self.event_chat_type = ct
        super().__init__(fn=lambda e: event_chat_type(e) == ct, name=f"chat_type({ct})")


class chat(Filter):
    def __init__(self, chat_id: int | str):
        self._cid = chat_id
        super().__init__(fn=self._matches_event, name=f"chat({chat_id})")

    def _matches_event(self, e: Obj) -> bool:
        cid = getattr(e, "chat_id", None)
        if cid is None:
            return False
        try:
            return int(cid) == int(self._cid)
        except (TypeError, ValueError, OverflowError):
            return str(cid) == str(self._cid)


class any_chat(Filter):
    def __init__(self, *chat_ids: int | str):
        self._ids = {str(c) for c in chat_ids}
        super().__init__(fn=self._matches_event, name=f"any_chat({chat_ids})")

    def _matches_event(self, e: Obj) -> bool:
        cid = getattr(e, "chat_id", None)
        return str(cid) in self._ids if cid is not None else False


class not_chat(Filter):
    def __init__(self, *chat_ids: int | str):
        self._ids = {str(c) for c in chat_ids}
        super().__init__(fn=self._matches_event, name=f"not_chat({chat_ids})")

    def _matches_event(self, e: Obj) -> bool:
        cid = getattr(e, "chat_id", None)
        return str(cid) not in self._ids if cid is not None else True


class topic(Filter):
    def __init__(self, topic_id: int):
        self._tid = topic_id
        super().__init__(fn=self._matches_event, name=f"topic({topic_id})")

    def _matches_event(self, e: Obj) -> bool:
        tid = event_get(e, "message_thread_id")
        if tid is None:
            return False
        try:
            return int(tid) == int(self._tid)
        except (TypeError, ValueError, OverflowError):
            return False


me = Filter(
    lambda e: bool(
        getattr(e, "is_me", False)
        or (
            getattr(e, "from_id", None) is not None
            and getattr(e, "from_id", None) == getattr(getattr(e, "app", None), "self_id", object())
        )
    ),
    name="me",
)


class from_user(Filter):
    def __init__(self, user_id: int):
        self._uid = user_id
        super().__init__(fn=self._matches_event, name=f"from_user({user_id})")

    def _matches_event(self, e: Obj) -> bool:
        fid = getattr(e, "from_id", None)
        if fid is None:
            return False
        return same_event_int(fid, self._uid)


class from_any(Filter):
    def __init__(self, *user_ids: int):
        self._ids = set(user_ids)
        super().__init__(fn=self._matches_event, name=f"from_any({user_ids})")

    def _matches_event(self, e: Obj) -> bool:
        fid = getattr(e, "from_id", None)
        if fid is None:
            return False
        try:
            return int(fid) in self._ids
        except (TypeError, ValueError, OverflowError):
            return False


class not_from(Filter):
    def __init__(self, *user_ids: int):
        self._ids = set(user_ids)
        super().__init__(fn=self._matches_event, name=f"not_from({user_ids})")

    def _matches_event(self, e: Obj) -> bool:
        fid = getattr(e, "from_id", None)
        if fid is None:
            return True
        try:
            return int(fid) not in self._ids
        except (TypeError, ValueError, OverflowError):
            return True


is_bot = Filter(lambda e: bool(event_get(e, "from", "is_bot")), name="is_bot")


is_premium = Filter(lambda e: bool(event_get(e, "from", "is_premium")), name="is_premium")


is_verified = Filter(lambda e: bool(event_get(e, "from", "is_verified")), name="is_verified")


is_scam = Filter(lambda e: bool(event_get(e, "from", "is_scam")), name="is_scam")


is_fake = Filter(lambda e: bool(event_get(e, "from", "is_fake")), name="is_fake")


is_support = Filter(lambda e: bool(event_get(e, "from", "is_support")), name="is_support")


is_contact = Filter(lambda e: bool(event_get(e, "from", "is_contact")), name="is_contact")


is_mutual_contact = Filter(lambda e: bool(event_get(e, "from", "is_mutual_contact")), name="is_mutual_contact")


class lang_code(Filter):
    def __init__(self, lang: str):
        self._lang = lang.lower()
        super().__init__(fn=self._matches_event, name=f"lang_code({lang})")

    def _matches_event(self, e: Obj) -> bool:
        lc = event_get(e, "from", "language_code")
        return str(lc or "").lower() == self._lang


edited = Filter(lambda e: bool(event_get(e, "edit_date")), name="edited")


forwarded = Filter(
    lambda e: bool(
        event_get(e, "forward_date")
        or event_get(e, "forward_from")
        or event_get(e, "forward_from_chat")
        or event_get(e, "forward_from_message_id")
    ),
    name="forwarded",
)


reply = Filter(
    lambda e: bool(event_get(e, "reply_to_message") or event_get(e, "reply_to")),
    name="reply",
)


pinned = Filter(lambda e: bool(event_get(e, "pinned_message")), name="pinned")


has_protected_content = Filter(lambda e: bool(event_get(e, "has_protected_content")), name="has_protected_content")


has_media_spoiler = Filter(lambda e: bool(event_get(e, "has_media_spoiler")), name="has_media_spoiler")


via_bot = Filter(lambda e: bool(event_get(e, "via_bot")), name="via_bot")


is_topic_message = Filter(
    lambda e: bool(event_get(e, "is_topic_message") or event_get(e, "message_thread_id")),
    name="is_topic_message",
)


has_markup = Filter(lambda e: bool(event_get(e, "reply_markup")), name="has_markup")


has_inline_kbd = Filter(
    lambda e: bool(cast(dict[str, object], event_get(e, "reply_markup") or {}).get("inline_keyboard")),
    name="has_inline_kbd",
)


has_reply_kbd = Filter(
    lambda e: bool(cast(dict[str, object], event_get(e, "reply_markup") or {}).get("keyboard")),
    name="has_reply_kbd",
)


silent = Filter(lambda e: bool(event_get(e, "disable_notification")), name="silent")


from_offline = Filter(lambda e: bool(event_get(e, "from_offline")), name="from_offline")


effect = Filter(lambda e: bool(event_get(e, "effect_id")), name="effect")


has_web_preview = Filter(lambda e: bool(event_get(e, "web_page")), name="has_web_preview")


noforwards = Filter(lambda e: bool(event_get(e, "noforwards")), name="noforwards")


class views(Filter):
    def __init__(self, min_views: int):
        self._min = min_views
        super().__init__(fn=self._matches_event, name=f"views({min_views})")

    def _matches_event(self, e: Obj) -> bool:
        v = event_get(e, "views")
        value = event_int(v if v is not None else 0)
        return value is not None and value >= self._min


class forwards(Filter):
    def __init__(self, min_forwards: int):
        self._min = min_forwards
        super().__init__(fn=self._matches_event, name=f"forwards({min_forwards})")

    def _matches_event(self, e: Obj) -> bool:
        f = event_get(e, "forwards")
        value = event_int(f if f is not None else 0)
        return value is not None and value >= self._min


reaction = Filter(
    lambda e: bool(event_get(e, "reactions")) or e.update_type in ("message_reaction", "message_reaction_count"),
    name="reaction",
)


has_sender_name = Filter(lambda e: bool(event_get(e, "sender_name")), name="has_sender_name")


signature = Filter(lambda e: bool(event_get(e, "author_signature")), name="signature")


class message_id(Filter):
    def __init__(self, msg_id: int):
        self._mid = msg_id
        super().__init__(fn=self._matches_event, name=f"message_id({msg_id})")

    def _matches_event(self, e: Obj) -> bool:
        mid = getattr(e, "id", None) or getattr(e, "msg_id", None)
        return same_event_int(mid, self._mid)


new_chat_members = Filter(lambda e: bool(event_get(e, "new_chat_members")), name="new_chat_members")


left_chat_member = Filter(lambda e: bool(event_get(e, "left_chat_member")), name="left_chat_member")


new_chat_title = Filter(lambda e: bool(event_get(e, "new_chat_title")), name="new_chat_title")


new_chat_photo = Filter(lambda e: bool(event_get(e, "new_chat_photo")), name="new_chat_photo")


delete_chat_photo = Filter(lambda e: bool(event_get(e, "delete_chat_photo")), name="delete_chat_photo")


group_created = Filter(lambda e: bool(event_get(e, "group_chat_created")), name="group_created")


supergroup_created = Filter(lambda e: bool(event_get(e, "supergroup_chat_created")), name="supergroup_created")


channel_created = Filter(lambda e: bool(event_get(e, "channel_chat_created")), name="channel_created")


migrate_to = Filter(lambda e: bool(event_get(e, "migrate_to_chat_id")), name="migrate_to")


migrate_from = Filter(lambda e: bool(event_get(e, "migrate_from_chat_id")), name="migrate_from")


pinned_msg = Filter(lambda e: bool(event_get(e, "pinned_message")), name="pinned_msg")


connected_website = Filter(lambda e: bool(event_get(e, "connected_website")), name="connected_website")


proximity_alert = Filter(lambda e: bool(event_get(e, "proximity_alert_triggered")), name="proximity_alert")


video_chat_started = Filter(lambda e: bool(event_get(e, "video_chat_started")), name="video_chat_started")


video_chat_ended = Filter(lambda e: bool(event_get(e, "video_chat_ended")), name="video_chat_ended")


video_chat_scheduled = Filter(lambda e: bool(event_get(e, "video_chat_scheduled")), name="video_chat_scheduled")


message_auto_delete_timer = Filter(
    lambda e: bool(event_get(e, "message_auto_delete_timer_changed")),
    name="message_auto_delete_timer",
)


successful_payment = Filter(lambda e: bool(event_get(e, "successful_payment")), name="successful_payment")


refunded_payment = Filter(lambda e: bool(event_get(e, "refunded_payment")), name="refunded_payment")


users_shared = Filter(lambda e: bool(event_get(e, "users_shared")), name="users_shared")


chat_shared = Filter(lambda e: bool(event_get(e, "chat_shared")), name="chat_shared")


write_access_allowed = Filter(lambda e: bool(event_get(e, "write_access_allowed")), name="write_access_allowed")


boost_added = Filter(lambda e: bool(event_get(e, "boost_added")), name="boost_added")


forum_topic_created = Filter(lambda e: bool(event_get(e, "forum_topic_created")), name="forum_topic_created")


forum_topic_edited = Filter(lambda e: bool(event_get(e, "forum_topic_edited")), name="forum_topic_edited")


forum_topic_closed = Filter(lambda e: bool(event_get(e, "forum_topic_closed")), name="forum_topic_closed")


forum_topic_reopened = Filter(lambda e: bool(event_get(e, "forum_topic_reopened")), name="forum_topic_reopened")


general_forum_topic_hidden = Filter(
    lambda e: bool(event_get(e, "general_forum_topic_hidden")),
    name="general_forum_topic_hidden",
)


general_forum_topic_unhidden = Filter(
    lambda e: bool(event_get(e, "general_forum_topic_unhidden")),
    name="general_forum_topic_unhidden",
)


giveaway_created = Filter(lambda e: bool(event_get(e, "giveaway_created")), name="giveaway_created")


giveaway_completed = Filter(lambda e: bool(event_get(e, "giveaway_completed")), name="giveaway_completed")


giveaway_winners = Filter(lambda e: bool(event_get(e, "giveaway_winners")), name="giveaway_winners")


service = Filter(
    lambda e: any(
        event_get(e, k)
        for k in (
            "new_chat_members",
            "left_chat_member",
            "new_chat_title",
            "new_chat_photo",
            "delete_chat_photo",
            "group_chat_created",
            "supergroup_chat_created",
            "channel_chat_created",
            "migrate_to_chat_id",
            "migrate_from_chat_id",
            "pinned_message",
            "connected_website",
            "proximity_alert_triggered",
            "video_chat_started",
            "video_chat_ended",
            "video_chat_scheduled",
            "message_auto_delete_timer_changed",
            "successful_payment",
            "forum_topic_created",
            "forum_topic_edited",
            "forum_topic_closed",
            "forum_topic_reopened",
            "general_forum_topic_hidden",
            "general_forum_topic_unhidden",
            "boost_added",
            "giveaway_created",
            "giveaway_completed",
            "giveaway_winners",
            "write_access_allowed",
            "users_shared",
            "chat_shared",
        )
    ),
    name="service",
)


class update_type(Filter):
    _MAP = {
        "msg": "msg",
        "cb": "cb",
        "poll": "poll",
        "member": "member",
        "inline": "inline",
        "update": "update",
        "edit": "edit",
    }

    def __init__(self, *types: str):
        self._ts = {self._MAP.get(t, t) for t in types}
        super().__init__(fn=self._matches_event, name=f"update_type({types})")

    def _matches_event(self, e: Obj) -> bool:
        return getattr(e, "kind", None) in self._ts or getattr(e, "update_type", None) in self._ts


class network(Filter):
    def __init__(self, net: str):
        self._net = net
        super().__init__(fn=self._matches_event, name=f"network({net})")

    def _matches_event(self, e: Obj) -> bool:
        return getattr(e, "src", None) == self._net


class user(Filter):
    def __init__(self, user_id: int):
        self._uid = user_id
        super().__init__(fn=self._matches_event, name=f"user({user_id})")

    def _matches_event(self, e: Obj) -> bool:
        fid = getattr(e, "from_id", None) or getattr(e, "user_id", None)
        return same_event_int(fid, self._uid)


def _state_key(e: Obj) -> tuple[int, int] | None:
    chat_id, user_id = e.chat_id, e.from_id
    if chat_id is None or user_id is None:
        return None
    try:
        return int(chat_id), int(user_id)
    except (TypeError, ValueError, OverflowError):
        return None


class state_any(Filter):
    def __init__(self, *names: str):
        self._names = set(names)
        super().__init__(fn=self._matches_event, name=f"state_any({names})", _async_fn=self._matches_event_async)

    def _matches_event(self, e: Obj) -> bool:
        key = _state_key(e)
        fsm = getattr(e.app, "fsm", None)
        return key is not None and fsm is not None and fsm.get(*key) in self._names

    async def _matches_event_async(self, e: Obj) -> bool:
        key = _state_key(e)
        fsm = getattr(e.app, "fsm", None)
        if key is None or fsm is None:
            return False
        if type(fsm) is FSMEngine:
            return await fsm.aget_event_state(e, key) in self._names
        return await fsm.aget(*key) in self._names


class state(state_any):
    def __init__(self, name: str):
        super().__init__(name)
        self.name = f"state({name!r})"


class in_chat(Filter):
    def __init__(self, *chats: Hashable):
        def normalize(value: Hashable) -> Hashable:
            if isinstance(value, str):
                parsed = parse_decimal_int(value.strip())
                if parsed is not None:
                    return parsed
            return value

        ids = {normalize(value) for value in chats}

        def chk(e: Obj) -> bool:
            try:
                return normalize(e.chat_id) in ids
            except TypeError:
                return False

        super().__init__(fn=chk, name=f"in_chat({chats})")


class chat_id_range(Filter):
    def __init__(self, lo: int, hi: int):
        def chk(e: Obj) -> bool:
            cid = getattr(e, "chat_id", None)
            if cid is None:
                return False
            try:
                return lo <= int(cid) <= hi
            except (TypeError, ValueError, OverflowError):
                return False

        super().__init__(fn=chk, name=f"chat_id_range({lo},{hi})")


class reply_to_me(Filter):
    def __init__(self):
        def chk(e: Obj) -> bool:
            raw: dict[str, Any] | None = getattr(e, "raw", {})
            r: dict[str, int] | None = raw.get("reply_to_message") if isinstance(raw, dict) else None
            if not isinstance(r, dict):
                return False
            app = getattr(e, "app", None)
            self_id = getattr(app, "self_id", None) if app is not None else None
            if self_id is None:
                return False
            rf = r.get("from_id")
            return same_event_int(rf, self_id)

        super().__init__(fn=chk, name="reply_to_me")


class forwarded_from(Filter):
    def __init__(self, uid: int):
        def chk(e: Obj) -> bool:
            raw: dict[str, Any] | None = getattr(e, "raw", {})
            fwd: dict[str, int] | int | None = (
                raw.get("forward_from") or raw.get("forward_from_id") if isinstance(raw, dict) else None
            )
            u = fwd.get("id") if isinstance(fwd, dict) else fwd
            try:
                return u is not None and int(u) == int(uid)
            except (TypeError, ValueError, OverflowError):
                return False

        super().__init__(fn=chk, name=f"forwarded_from({uid})")


class silent_msg(Filter):
    def __init__(self):
        super().__init__(
            fn=lambda e: bool(
                getattr(e, "raw", {}).get("has_silent_silent", False)
                or getattr(e, "raw", {}).get("silent", False)
                or getattr(e, "raw", {}).get("disable_notification", False)
            ),
            name="silent_msg",
        )


class outgoing(Filter):
    def __init__(self):
        def chk(e: Obj) -> bool:
            raw: dict[str, Any] | None = getattr(e, "raw", {})
            if not isinstance(raw, dict):
                return False
            if raw.get("out") is not None:
                return bool(raw["out"])
            app = getattr(e, "app", None)
            sid = getattr(app, "self_id", None) if app is not None else None
            f = raw.get("from_id")
            return same_event_int(f, sid)

        super().__init__(fn=chk, name="outgoing")


class incoming(Filter):
    def __init__(self):
        def chk(e: Obj) -> bool:
            raw: dict[str, Any] | None = getattr(e, "raw", {})
            if not isinstance(raw, dict):
                return False
            if raw.get("out") is not None:
                return not raw["out"]
            app = getattr(e, "app", None)
            sid = getattr(app, "self_id", None) if app is not None else None
            f = raw.get("from_id")
            return not same_event_int(f, sid)

        super().__init__(fn=chk, name="incoming")


class from_chat_type(Filter):
    def __init__(self, *types: str):
        ts = set(types)
        super().__init__(
            fn=lambda e: (getattr(e, "chat_type", None) or "") in ts,
            name=f"from_chat_type({types})",
        )
