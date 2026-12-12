import pickle
import unittest
from types import SimpleNamespace
from typing import get_type_hints

from goygram import filters
from goygram.types.obj import Obj


class FilterFacadeTests(unittest.TestCase):
    def test_public_names_keep_class_and_function_identity(self):
        exported = {}
        exec("from goygram.filters import *", exported)
        for name in filters.__all__:
            self.assertIs(exported[name], getattr(filters, name))
        for obj in (
            filters.Filter,
            filters.command,
            filters.media_kind,
            filters.all_of,
        ):
            self.assertEqual(obj.__module__, "goygram.filters")
            self.assertIs(pickle.loads(pickle.dumps(obj)), obj)
        self.assertIn("fn", get_type_hints(filters.Filter))
        self.assertIs(get_type_hints(filters.media_bytes)["e"], Obj)

    def test_duck_typed_mentions_and_media(self):
        fields = {
            "entities": [
                None,
                {"type": "mention", "offset": "bad", "length": 1},
                {"type": "mention", "offset": 3, "length": 4},
            ],
            "photo": [{"file_size": "30"}, {"file_size": "40"}],
        }
        duck = SimpleNamespace(raw=fields, text="😀 @sam", get=fields.get)
        obj = Obj("bot", {"kind": "msg", "text": duck.text, **fields}, None)
        for event in (duck, obj):
            self.assertTrue(filters.mentioned(event))
        self.assertTrue(filters.photo(obj))
        self.assertEqual(filters.media_bytes(obj), 40)
