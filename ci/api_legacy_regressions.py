import subprocess
import sys
import unittest


class LegacyTypes(unittest.TestCase):
    def test_legacy_types_load_only_when_requested_and_keep_wire_shape(self):
        statement = """
import pickle
import sys
from goygram import GoyGram
from goygram.api import types
assert GoyGram
assert "goygram.api._legacy_types" not in sys.modules
assert {"Chat", "User", "Message"} <= set(dir(types))
message = types.Message(42, 7, types.Chat(5, "private"), "Hello")
assert types.dump(message) == {"message_id": 42, "date": 7, "chat": {"id": 5, "type": "private"}, "text": "Hello"}
assert type(message).__module__ == "goygram.api.types"
assert types.dump(pickle.loads(pickle.dumps(message))) == types.dump(message)
"""
        subprocess.run([sys.executable, "-c", statement], check=True)
