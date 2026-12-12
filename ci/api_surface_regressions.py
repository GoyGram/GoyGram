import importlib.util
import unittest

from goygram.api import types
from goygram.protocol.tl_core import Reader, tl_bytes
from goygram.telegram import Chat, Message


class APISurfaceTests(unittest.TestCase):
    def test_current_typed_dicts_use_plain_wire_payloads(self):
        chat: Chat = {"id": 5, "type": "private"}
        message: Message = {"message_id": 42, "date": 7, "chat": chat, "text": "Hello"}
        self.assertEqual(types.dump(message), message)
        for name in ("User", "Chat", "Message"):
            self.assertFalse(hasattr(types, name))

    def test_one_python_tl_codec(self):
        self.assertIsNone(importlib.util.find_spec("goygram.tl"))
        for length in (0, 1, 253, 254, 255, 1024):
            value = b"x" * length
            wire = tl_bytes(value)
            self.assertEqual(len(wire) % 4, 0)
            self.assertEqual(Reader(wire).tl_bytes(), value)
