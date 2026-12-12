# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import json as _json
import re as _re
from typing import Any, cast

from goygram.types.obj import Obj

from ._core import Filter
from ._event import event_get, same_event_int


class cb_data(Filter):
    def __init__(self, data: str):
        self._d = data
        super().__init__(fn=self._matches_event, name=f"cb_data({data!r})")

    def _matches_event(self, e: Obj) -> bool:
        return getattr(e, "data", None) == self._d


class cb_startswith(Filter):
    def __init__(self, prefix: str):
        self._p = prefix
        super().__init__(fn=self._matches_event, name=f"cb_startswith({prefix!r})")

    def _matches_event(self, e: Obj) -> bool:
        d = getattr(e, "data", None) or ""
        return d.startswith(self._p)


class cb_endswith(Filter):
    def __init__(self, suffix: str):
        self._s = suffix
        super().__init__(fn=self._matches_event, name=f"cb_endswith({suffix!r})")

    def _matches_event(self, e: Obj) -> bool:
        d = getattr(e, "data", None) or ""
        return d.endswith(self._s)


class cb_contains(Filter):
    def __init__(self, substring: str):
        self._s = substring
        super().__init__(fn=self._matches_event, name=f"cb_contains({substring!r})")

    def _matches_event(self, e: Obj) -> bool:
        d = getattr(e, "data", None) or ""
        return self._s in d


class cb_regex(Filter):
    def __init__(self, pattern: str, flags: int = 0):
        self._rx = _re.compile(pattern, flags)
        super().__init__(fn=self._matches_event, name=f"cb_regex({pattern!r})")

    def _matches_event(self, e: Obj) -> bool:
        d = getattr(e, "data", None) or ""
        m = self._rx.search(d)
        if m:
            try:
                object.__setattr__(e, "match", m)
            except (AttributeError, TypeError):
                pass
            return True
        return False


class cb_payload(Filter):
    def __init__(self, prefix: str, sep: str = ":"):
        self._p = prefix + sep
        super().__init__(fn=self._matches_event, name=f"cb_payload({prefix!r})")

    def _matches_event(self, e: Obj) -> bool:
        d = getattr(e, "data", None) or ""
        if d.startswith(self._p):
            try:
                object.__setattr__(e, "payload", d[len(self._p) :])
            except (AttributeError, TypeError):
                pass
            return True
        return False


class cb_json(Filter):
    def __init__(self, key: str, value: Any = None):
        self._key = key
        self._val = value
        super().__init__(fn=self._matches_event, name=f"cb_json({key!r})")

    def _matches_event(self, e: Obj) -> bool:
        d = getattr(e, "data", None) or ""
        try:
            obj = _json.loads(d)
            if not isinstance(obj, dict):
                return False
            if self._val is not None:
                ok = cast(dict[str, object], obj).get(self._key) == self._val
            else:
                ok = self._key in obj
            if ok:
                try:
                    object.__setattr__(e, "json_data", obj)
                except (AttributeError, TypeError):
                    pass
            return ok
        except Exception:
            return False


class cb_kvp(Filter):
    def __init__(self, key: str, sep: str = "=", pair_sep: str = "&"):
        self._key = key
        self._sep = sep
        self._ps = pair_sep
        super().__init__(fn=self._matches_event, name=f"cb_kvp({key!r})")

    def _matches_event(self, e: Obj) -> bool:
        d = getattr(e, "data", None) or ""
        for pair in d.split(self._ps):
            if self._sep in pair:
                k, v = pair.split(self._sep, 1)
                if k == self._key:
                    try:
                        object.__setattr__(e, "payload", v)
                    except (AttributeError, TypeError):
                        pass
                    return True
        return False


class cb_from(Filter):
    def __init__(self, user_id: int):
        self._uid = user_id
        super().__init__(fn=self._matches_event, name=f"cb_from({user_id})")

    def _matches_event(self, e: Obj) -> bool:
        fid = getattr(e, "from_id", None)
        return same_event_int(fid, self._uid)


class cb_chat(Filter):
    def __init__(self, chat_id: int):
        self._cid = chat_id
        super().__init__(fn=self._matches_event, name=f"cb_chat({chat_id})")

    def _matches_event(self, e: Obj) -> bool:
        cid = getattr(e, "chat_id", None)
        return same_event_int(cid, self._cid)


class cb_msg(Filter):
    def __init__(self, msg_id: int):
        self._mid = msg_id
        super().__init__(fn=self._matches_event, name=f"cb_msg({msg_id})")

    def _matches_event(self, e: Obj) -> bool:
        mid = getattr(e, "msg_id", None)
        return same_event_int(mid, self._mid)


cb_game = Filter(lambda e: bool(event_get(e, "game_short_name")), name="cb_game")


cb_any = Filter(lambda e: True, name="cb_any")


poll_filter = Filter(lambda e: True, name="poll_filter")


poll_closed = Filter(lambda e: bool(getattr(e, "closed", False)), name="poll_closed")


poll_open = Filter(
    lambda e: e.update_type != "poll_answer" and not bool(getattr(e, "closed", True)),
    name="poll_open",
)


class poll_question(Filter):
    def __init__(self, question: str):
        self._q = question
        super().__init__(fn=self._matches_event, name=f"poll_question({question!r})")

    def _matches_event(self, e: Obj) -> bool:
        return (getattr(e, "question", None) or "") == self._q


class poll_contains(Filter):
    def __init__(self, text: str):
        self._t = text.lower()
        super().__init__(fn=self._matches_event, name=f"poll_contains({text!r})")

    def _matches_event(self, e: Obj) -> bool:
        q = (getattr(e, "question", None) or "").lower()
        return self._t in q


class poll_regex(Filter):
    def __init__(self, pattern: str, flags: int = 0):
        self._rx = _re.compile(pattern, flags)
        super().__init__(fn=self._matches_event, name=f"poll_regex({pattern!r})")

    def _matches_event(self, e: Obj) -> bool:
        q = getattr(e, "question", None) or ""
        return bool(self._rx.search(q))


class poll_type(Filter):
    def __init__(self, pt: str):
        self._pt = pt
        super().__init__(fn=self._matches_event, name=f"poll_type({pt})")

    def _matches_event(self, e: Obj) -> bool:
        return event_get(e, "type") == self._pt


class poll_chat(Filter):
    def __init__(self, chat_id: int):
        self._cid = chat_id
        super().__init__(fn=self._matches_event, name=f"poll_chat({chat_id})")

    def _matches_event(self, e: Obj) -> bool:
        cid = getattr(e, "chat_id", None)
        return same_event_int(cid, self._cid)


class poll_option(Filter):
    def __init__(self, idx: int):
        self._idx = idx
        super().__init__(fn=self._matches_event, name=f"poll_option({idx})")

    def _matches_event(self, e: Obj) -> bool:
        raw: dict[str, Any] | None = getattr(e, "raw", None)
        if not isinstance(raw, dict):
            return False
        for src in ("options", "chosen_options", "option_ids"):
            opts: list[int | str | dict[str, object]] | None = e.get(src)
            if isinstance(opts, list):
                for o in opts:
                    v = o if not isinstance(o, dict) else (o.get("option_id") or o.get("option") or o.get("id"))
                    if same_event_int(v, self._idx):
                        return True
        return False


poll_any = poll_filter


poll_answer = Filter(lambda e: getattr(e, "update_type", None) == "poll_answer", name="poll_answer")


def _mtrans(e: Obj, old_s: str | None, new_s: str | None) -> bool:
    old_ok = old_s is None or getattr(e, "old", None) == old_s
    new_ok = new_s is None or getattr(e, "new", None) == new_s
    return old_ok and new_ok


member_joined = Filter(lambda e: _mtrans(e, None, "member"), name="member_joined")


member_left = Filter(
    lambda e: _mtrans(e, "member", "left") or _mtrans(e, "member", "kicked"),
    name="member_left",
)


member_banned = Filter(lambda e: _mtrans(e, None, "kicked"), name="member_banned")


member_unbanned = Filter(
    lambda e: _mtrans(e, "kicked", "member") or _mtrans(e, "restricted", "member"),
    name="member_unbanned",
)


member_promoted = Filter(lambda e: _mtrans(e, "member", "administrator"), name="member_promoted")


member_demoted = Filter(lambda e: _mtrans(e, "administrator", "member"), name="member_demoted")


member_restricted = Filter(lambda e: _mtrans(e, "member", "restricted"), name="member_restricted")


member_unrestricted = Filter(lambda e: _mtrans(e, "restricted", "member"), name="member_unrestricted")


class member_status(Filter):
    def __init__(self, status: str):
        self._st = status
        super().__init__(fn=self._matches_event, name=f"member_status({status})")

    def _matches_event(self, e: Obj) -> bool:
        return getattr(e, "new", None) == self._st


class member_chat(Filter):
    def __init__(self, chat_id: int):
        self._cid = chat_id
        super().__init__(fn=self._matches_event, name=f"member_chat({chat_id})")

    def _matches_event(self, e: Obj) -> bool:
        cid = getattr(e, "chat_id", None)
        return same_event_int(cid, self._cid)


class member_user(Filter):
    def __init__(self, user_id: int):
        self._uid = user_id
        super().__init__(fn=self._matches_event, name=f"member_user({user_id})")

    def _matches_event(self, e: Obj) -> bool:
        uid = getattr(e, "user_id", None)
        return same_event_int(uid, self._uid)


class member_by(Filter):
    def __init__(self, admin_id: int):
        self._aid = admin_id
        super().__init__(fn=self._matches_event, name=f"member_by({admin_id})")

    def _matches_event(self, e: Obj) -> bool:
        fid = getattr(e, "from_id", None)
        return same_event_int(fid, self._aid)


member_self = Filter(
    lambda e: (
        getattr(e, "user_id", None) is not None
        and getattr(e, "user_id", None) == getattr(getattr(e, "app", None), "self_id", object())
    ),
    name="member_self",
)


member_any = Filter(lambda e: True, name="member_any")


class poll_answered_by(Filter):
    def __init__(self, uid: int):
        def chk(e: Obj) -> bool:
            raw: dict[str, Any] | None = getattr(e, "raw", {})
            if not isinstance(raw, dict):
                return False
            data: dict[str, int] | str | None = raw.get("data")
            d = data if isinstance(data, dict) else {}
            user: dict[str, int] | None = e.get("user")
            u = user.get("id") if isinstance(user, dict) else None
            return same_event_int(u or d.get("user_id"), uid)

        super().__init__(fn=chk, name=f"poll_answered_by({uid})")
