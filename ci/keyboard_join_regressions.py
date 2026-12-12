import unittest

from goygram.types.kbd import KbdBuilder, kbd_to_tl


class KeyboardJoinRegressions(unittest.TestCase):
    def test_reply_join_preserves_buttons_and_options(self):
        left = KbdBuilder("reply", resize_keyboard=True, selective=False).btn("phone", request_contact=True)
        right = KbdBuilder("reply", selective=True, is_persistent=True).btn("location", request_location=True)
        expected = {
            "keyboard": [[{"text": "phone", "request_contact": True}], [{"text": "location", "request_location": True}]],
            "resize_keyboard": True,
            "selective": False,
            "is_persistent": True,
        }
        self.assertIs(left.join(right), left)
        self.assertEqual(left.build(), expected)
        self.assertEqual(len(right), 1)
        self.assertTrue(kbd_to_tl(left)["persistent"])

    def test_inline_join_retains_url(self):
        left = KbdBuilder().cb("first", "a")
        right = KbdBuilder().url("second", "https://example.com")
        self.assertEqual(left.join(right).build()["inline_keyboard"][1][0]["url"], "https://example.com")

    def test_force_reply_can_be_persistent(self):
        data = kbd_to_tl(KbdBuilder("force", single_use=False, selective=True, input_field_placeholder="Reply"))
        self.assertEqual(data, {"_": "replyKeyboardForceReply", "single_use": False, "selective": True, "placeholder": "Reply"})
        self.assertTrue(kbd_to_tl(KbdBuilder("force"))["single_use"])
