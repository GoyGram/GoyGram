import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from goygram import GoyGram, ext
from goygram.types.obj import Obj


class ConversationAddressRegressions(unittest.IsolatedAsyncioTestCase):
    def app(self):
        return GoyGram(bot_token="42:TEST").core

    def event(self, app, chat, sender, text, **raw):
        return Obj("bot", {"kind": "msg", "chat_id": chat, "from_id": sender, "text": text, **raw}, app)

    async def start(self, waiter):
        task = asyncio.create_task(waiter)
        self.addCleanup(task.cancel)
        await asyncio.sleep(0)
        return task

    async def test_personal_numeric_waiter_wins_and_other_user_reaches_general(self):
        app = self.app()
        personal = await self.start(app.conv_wait("bot:-123", "0032", timeout=0.2))
        general = await self.start(app.conv_wait("-123", timeout=0.2))
        a = self.event(app, -123, 32, "personal")
        await app._conv_dispatch(a)
        self.assertIs(await personal, a)
        self.assertFalse(general.done())
        b = self.event(app, "-123", "45", "general")
        await app._conv_dispatch(b)
        self.assertIs(await general, b)

    async def test_rejected_personal_waiter_does_not_consume_general_match(self):
        app = self.app()
        personal = await self.start(app.conv_wait("1", 2, filt=lambda msg: msg.text == "accepted", timeout=0.2))
        general = await self.start(app.conv_wait(1, timeout=0.2))
        a = self.event(app, 1, 2, "rejected")
        await app._conv_dispatch(a)
        self.assertIs(await general, a)
        self.assertFalse(personal.done())
        b = self.event(app, 1, 2, "accepted")
        await app._conv_dispatch(b)
        self.assertIs(await personal, b)

    async def test_bot_aliases_match_only_the_chat_and_sender(self):
        app = self.app()
        personal = await self.start(app.conv_wait("bot:@ExampleGroup", "@ExampleUser", timeout=0.2))
        general = await self.start(app.conv_wait(-123, timeout=0.2))
        a = self.event(app, -123, 32, "personal", raw={"message": {"chat": {"username": "examplegroup"}, "from": {"username": "exampleuser"}}})
        await app._conv_dispatch(a)
        self.assertIs(await personal, a)
        self.assertFalse(general.done())
        b = self.event(app, -123, 9, "general", raw={"message": {"chat": {"username": "examplegroup"}}})
        await app._conv_dispatch(b)
        self.assertIs(await general, b)

    async def test_ask_registers_before_send_and_keeps_the_original_transport_route(self):
        app = self.app()
        answer = self.event(app, -123, 32, "answer")

        async def send(chat, text, **kwargs):
            self.assertEqual(chat, "bot:-123")
            await app._conv_dispatch(self.event(app, -123, 32, text, is_me=True))
            await app._conv_dispatch(answer)

        with patch.object(app, "send_msg", side_effect=send):
            self.assertIs(await app.ask("bot:-123", "prompt", user_id="32", timeout=0.2), answer)
        self.assertFalse(app.conversation_waiters)

    async def test_mt_username_resolution_uses_supported_peer_path(self):
        app = self.app()
        app.mt = SimpleNamespace(resolve_peer=AsyncMock(return_value=ext.serialize_constructor(
            "inputPeerChannel", {"channel_id": 27, "access_hash": 42}
        )))
        wait = await self.start(app.conv_wait("mt:@ExampleChannel", timeout=0.2))
        event = self.event(app, -1000000000027, 32, "answer")
        await app._conv_dispatch(event)
        self.assertIs(await wait, event)
        app.mt.resolve_peer.assert_awaited_once_with("@ExampleChannel")

    def test_raw_chat_only_coerces_supported_prefixed_decimal_ids(self):
        app = self.app()
        for source, expected in (
            ("bot:-٣٢", -32),
            ("mt:+４２", 42),
            ("bot:³", "³"),
            ("mt:--123", "--123"),
            ("mt:12_3", "12_3"),
            ("mt:−123", "−123"),
            ("bot:@TeSt", "@TeSt"),
            ("other:１２", "other:１２"),
            ("１２", "１２"),
            ("bot:" + "9" * 5000, "9" * 5000),
        ):
            with self.subTest(source=source[:40]):
                self.assertEqual(app.raw_chat(source), expected)
        self.assertEqual(app._conv_address(" -٣٢ "), -32)
        self.assertEqual(app._conv_address("mt:@TeSt"), "test")
        self.assertEqual(app._conv_address("9" * 5000), "9" * 5000)
