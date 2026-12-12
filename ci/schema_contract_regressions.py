import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from goygram import schema_manager as schema


def fixture(section, layer=None):
    lines = []
    for section_kind in ("types", "functions"):
        lines.append(f"---{section_kind}---")
        for index, ((group, name), (result, fields, _)) in enumerate(section.items(), 1):
            if group == section_kind:
                field_defs = []
                for bit, token in enumerate(fields.split()):
                    field, kind = token.split(":", 1)
                    field_defs.append(f"{field}:flags.{bit}?{kind[1:]}" if kind.startswith("?") else token)
                if any("?" in token for token in field_defs):
                    field_defs.insert(0, "flags:#")
                lines.append(f"{name}#{index:x} {' '.join(field_defs)} = {result};")
    if layer is not None:
        lines.append(f"// LAYER {layer}")
    return "\n".join(lines) + "\n"


class SchemaContractTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        patches = patch.multiple(
            schema, CACHE_DIR=root, CACHE_SCHEMA_PATH=root / "api.tl",
            CACHE_MTPROTO_PATH=root / "mtproto.tl", CACHE_LAYER_PATH=root / "schema.layer",
            CACHE_ETAG_PATH=root / "api.tl.etag", CACHE_MTPROTO_ETAG_PATH=root / "mtproto.tl.etag",
        )
        patches.start()
        self.addCleanup(patches.stop)
        self.ext = Mock()
        self.ext.schema_info.return_value = {"layer": 240}
        self.layer = 241

    def responses(self, change=None, layer=None):
        api = fixture(schema._API_CONTRACT, self.layer if layer is None else layer)
        return [(change(api) if change else api, '"new-api"'), (fixture(schema._MTPROTO_CONTRACT), '"new-mtp"')]

    def test_optional_field_and_new_cid_are_compatible(self):
        api, mtp = self.responses(lambda api: api.replace(
            "peer:InputPeer message:string random_id:long", "peer:InputPeer note:flags.31?string message:string random_id:long"
        ))
        self.assertIsNone(schema._contract_issue(api[0], mtp[0]))

    def test_bad_input_contract_keeps_last_good_schema_and_etags(self):
        for change in (
            lambda api: api.replace("random_id:long", "random_id:string"),
            lambda api: api.replace("random_id:long", "random_id:long extra:int"),
            lambda api: api.replace("messages.sendMessage", "messages.notSendMessage"),
            lambda api: api.replace("file_total_parts:int", "file_total_parts:flags.1?int"),
            lambda api: api.replace("mime_type:string", "mime_type:bytes"),
        ):
            with self.subTest(change=change):
                original = self.responses(layer=240)
                schema.CACHE_SCHEMA_PATH.write_text(original[0][0])
                schema.CACHE_MTPROTO_PATH.write_text(original[1][0])
                schema.CACHE_LAYER_PATH.write_text("240")
                schema.CACHE_ETAG_PATH.write_text('"old-api"')
                schema.CACHE_MTPROTO_ETAG_PATH.write_text('"old-mtp"')
                with patch.object(schema, "_http_get", side_effect=self.responses(change)) as wan:
                    with self.assertLogs(schema.log, level="WARNING"):
                        self.assertIsNone(schema._fetch_schema(minimum_layer=240))
                self.assertEqual(schema.CACHE_SCHEMA_PATH.read_text(), original[0][0])
                self.assertEqual(schema.CACHE_MTPROTO_PATH.read_text(), original[1][0])
                self.assertEqual(schema.CACHE_LAYER_PATH.read_text(), "240")
                self.assertEqual(schema.CACHE_ETAG_PATH.read_text(), '"old-api"')
                self.assertEqual(schema.CACHE_MTPROTO_ETAG_PATH.read_text(), '"old-mtp"')
                self.assertEqual(wan.call_args_list[0].args, (schema.SCHEMA_URL, '"old-api"'))
                self.assertEqual(wan.call_args_list[1].args, (schema.MTPROTO_SCHEMA_URL, '"old-mtp"'))

    def test_conditional_mtproto_body_is_reused_then_saved_after_load(self):
        previous = self.responses(layer=240)
        schema.CACHE_MTPROTO_PATH.write_text(previous[1][0])
        schema.CACHE_MTPROTO_ETAG_PATH.write_text('"old-mtp"')
        new_api = self.responses()[0]

        def activate(_ext, api, mtproto, layer):
            self.assertEqual((api, mtproto, layer), (new_api[0], previous[1][0], self.layer))
            self.assertFalse(schema.CACHE_SCHEMA_PATH.exists())
            self.assertFalse(schema.CACHE_LAYER_PATH.exists())

        with (
            patch.object(schema, "_http_get", side_effect=[new_api, (None, '"old-mtp"')]) as wan,
            patch.object(schema, "_load_schema", side_effect=activate),
            patch.object(schema.threading, "Thread"),
        ):
            self.assertEqual(schema.init_schema(self.ext), self.layer)
        self.assertEqual(wan.call_args_list[1].args, (schema.MTPROTO_SCHEMA_URL, '"old-mtp"'))
        self.assertEqual(schema.CACHE_ETAG_PATH.read_text(), new_api[1])
        self.assertEqual(schema.CACHE_MTPROTO_ETAG_PATH.read_text(), '"old-mtp"')
        self.assertEqual(schema.CACHE_LAYER_PATH.read_text(), str(self.layer))

    def test_background_incompatible_schema_is_not_loaded_or_cached(self):
        with (
            patch.object(schema.time, "sleep", side_effect=[None, StopIteration]),
            patch.object(schema, "_http_get", side_effect=self.responses(
                lambda api: api.replace("file_total_parts:int", "file_total_parts:long")
            )),
            patch.object(schema, "_load_schema") as load,
            patch.object(schema, "_cache_schema") as save,
            self.assertLogs(schema.log, level="WARNING"),
        ):
            with self.assertRaises(StopIteration):
                schema._background_update(self.ext)
        load.assert_not_called()
        save.assert_not_called()

    def test_offline_uses_cache_and_does_not_start_network_worker(self):
        api, mtp = self.responses()
        schema.CACHE_SCHEMA_PATH.write_text(api[0])
        schema.CACHE_MTPROTO_PATH.write_text(mtp[0])
        schema.CACHE_LAYER_PATH.write_text(str(self.layer))
        with (
            patch.object(schema, "_http_get", side_effect=AssertionError("network")),
            patch.object(schema, "_load_schema") as load,
            patch.object(schema.threading, "Thread", side_effect=AssertionError("refresh thread")),
        ):
            self.assertEqual(schema.init_schema(self.ext, offline_schema=True), self.layer)
        load.assert_called_once_with(self.ext, api[0], mtp[0], self.layer)

    def test_offline_does_not_downgrade_active_schema(self):
        api, mtp = self.responses()
        schema.CACHE_SCHEMA_PATH.write_text(api[0])
        schema.CACHE_MTPROTO_PATH.write_text(mtp[0])
        schema.CACHE_LAYER_PATH.write_text(str(self.layer))
        self.ext.schema_info.return_value = {"layer": self.layer + 1}
        with (
            patch.object(schema, "_http_get", side_effect=AssertionError("network")),
            patch.object(schema, "_load_schema", side_effect=AssertionError("downgrade")),
            patch.object(schema.threading, "Thread", side_effect=AssertionError("refresh thread")),
        ):
            self.assertEqual(schema.init_schema(self.ext, offline_schema=True), self.layer + 1)

    def test_offline_missing_cache_raises_without_network(self):
        with patch.object(schema, "_http_get", side_effect=AssertionError("network")):
            with self.assertRaisesRegex(RuntimeError, "offline_schema=True"):
                schema.init_schema(self.ext, offline_schema=True)

    def test_loader_failure_does_not_persist_candidate(self):
        with (
            patch.object(schema, "_http_get", side_effect=self.responses()),
            patch.object(schema, "_load_schema", side_effect=ValueError("invalid")),
        ):
            with self.assertRaises(ValueError):
                schema.init_schema(self.ext)
        self.assertFalse(schema.CACHE_SCHEMA_PATH.exists())
        self.assertFalse(schema.CACHE_ETAG_PATH.exists())
        self.assertFalse(schema.CACHE_LAYER_PATH.exists())
