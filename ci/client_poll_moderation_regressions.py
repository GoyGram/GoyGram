import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

from goygram import ext
from goygram.client import AppCore


_CHAT = {"_": "inputPeerChat", "chat_id": 73}
_CHANNEL = {"_": "inputPeerChannel", "channel_id": 83, "access_hash": 100}
_IN_CHANNEL = dict(_CHANNEL, _="inputChannel")
_USER = {"_": "inputUser", "user_id": 47, "access_hash": 120}
_NATIVE_OPTION = b"\xff\x00poll-b"


def poll_response(msg_id=42):
    return {"ok": True, "result": {"messages": [
        {"_": "message", "id": msg_id, "media": {"_": "messageMediaPoll", "poll": {"answers": [
            {"option": b"poll-a"}, {"option": _NATIVE_OPTION},
        ]}}},
    ]}}


class PollModerationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = AppCore.__new__(AppCore)
        self.app.mt = SimpleNamespace(resolve_peer=AsyncMock(return_value=b"peer"))
        self.app.mt_req = AsyncMock(return_value={"ok": True})
        self.app.via = lambda *_: "mt"
        self.app._typed_peer = AsyncMock(return_value=_USER)

    async def test_vote_indexes_resolve_real_opaque_option_ids(self):
        for peer in (_CHAT, _CHANNEL):
            with self.subTest(peer=peer), patch.object(ext, "deserialize_constructor", return_value=peer):
                self.app.mt_req.reset_mock()
                self.app.mt_req.side_effect = [poll_response(), {"ok": True}]
                self.assertEqual(await self.app.vote_poll(-73, 42, [1, b"poll-a"]), {"ok": True})
                args = {"id": [{"_": "inputMessageID", "id": 42}]}
                if peer is _CHANNEL:
                    get = call("channels.getMessages", channel=_IN_CHANNEL, **args)
                else:
                    get = call("messages.getMessages", **args)
                self.assertEqual(self.app.mt_req.await_args_list, [
                    get, call("messages.sendVote", peer=b"peer", msg_id=42, options=[_NATIVE_OPTION, b"poll-a"]),
                ])

    async def test_opaque_votes_and_retraction_do_not_fetch_poll(self):
        for options in ([_NATIVE_OPTION], []):
            with self.subTest(options=options):
                self.app.mt_req.reset_mock()
                await self.app.vote_poll(-73, 42, options)
                self.app.mt_req.assert_awaited_once_with("messages.sendVote", peer=b"peer", msg_id=42, options=options)

    async def test_bad_vote_index_or_wrong_message_does_not_send_a_vote(self):
        for options in ([-1], [True], b"not-a-list", ""):
            with self.subTest(options=options), self.assertRaises((ValueError, TypeError)):
                await self.app.vote_poll(-73, 42, options)
        self.app.mt_req.assert_not_called()
        with patch.object(ext, "deserialize_constructor", return_value=_CHAT):
            self.app.mt_req.return_value = poll_response()
            with self.assertRaisesRegex(ValueError, "index"):
                await self.app.vote_poll(-73, 42, [2])
            self.app.mt_req.assert_awaited_once_with("messages.getMessages", id=[{"_": "inputMessageID", "id": 42}])
            self.app.mt_req.reset_mock()
            self.app.mt_req.return_value = poll_response(msg_id=43)
            with self.assertRaisesRegex(ValueError, "poll"):
                await self.app.vote_poll(-73, 42, [0])
            self.assertEqual(self.app.mt_req.await_count, 1)

    async def test_basic_group_ban_and_kick_remove_one_member_without_channel_call(self):
        with patch.object(ext, "deserialize_constructor", return_value=_CHAT):
            for action in (self.app.ban_member, self.app.kick_member):
                self.app.mt_req.reset_mock()
                self.app._typed_peer.reset_mock()
                await action(-73, 47)
                self.app._typed_peer.assert_awaited_once_with(47, "user")
                self.app.mt_req.assert_awaited_once_with("messages.deleteChatUser", chat_id=73, user_id=_USER)

    async def test_basic_group_timed_ban_unban_restriction_dont_mutate(self):
        with patch.object(ext, "deserialize_constructor", return_value=_CHAT):
            for method, kwargs in (
                (self.app.ban_member, {"until": 42}), (self.app.unban_member, {}),
                (self.app.restrict_member, {"rights": {"send_messages": True}}),
            ):
                with self.assertRaisesRegex(NotImplementedError, "basic group"):
                    await method(-73, 47, **kwargs)
        self.app.mt_req.assert_not_called()
        self.app._typed_peer.assert_not_called()

    async def test_channel_ban_and_restriction_keep_channel_rights(self):
        with patch.object(ext, "deserialize_constructor", return_value=_CHANNEL):
            await self.app.ban_member(-1000000000083, 47, until=42)
            await self.app.restrict_member(-1000000000083, 47, {"send_messages": True})
        self.assertEqual(self.app.mt_req.await_args_list, [
            call("channels.editBanned", channel=_IN_CHANNEL, participant=b"peer", banned_rights={
                "_": "chatBannedRights", "until_date": 42, "view_messages": True,
            }),
            call("channels.editBanned", channel=_IN_CHANNEL, participant=b"peer", banned_rights={
                "_": "chatBannedRights", "until_date": 0, "send_messages": True,
            }),
        ])
