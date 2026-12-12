import unittest
from unittest.mock import AsyncMock

from goygram import GoyGram


class NamedAPITests(unittest.IsolatedAsyncioTestCase):
    async def test_removed_named_methods_do_not_reappear_through_dynamic_dispatch(self):
        app = GoyGram(bot_token="42:test", bot_trust_env=False)
        for name in ("send_dice", "sendDice", "SendDice", "mt_send_dice", "iter_members", "iterMembers"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(app, name))
                self.assertFalse(hasattr(app.api, name))
        self.assertTrue(callable(app.send_message))
        self.assertTrue(callable(app.sendMessage))
        self.assertTrue(callable(app.iter_participants))
        self.assertTrue(callable(app.get_stars_balance))
        self.assertTrue(callable(app.get_stories))
        app.core.bot.req = AsyncMock(return_value={"ok": True})
        result = await app.bot_req("futureTelegramMethod", chat_id=21)
        self.assertEqual(result, {"ok": True})
        app.core.bot.req.assert_awaited_once_with("futureTelegramMethod", {"chat_id": 21})
        await app.core.close()

    async def test_convenience_methods_expose_runtime_docstrings(self):
        app = GoyGram(bot_token="42:test", bot_trust_env=False)
        self.assertIn("selected transport", app.send_msg.__doc__)
        self.assertIn("inline keyboard", app.ikb.__doc__)
        self.assertIn("slash commands", app.on_cmd.__doc__)
        await app.core.close()
