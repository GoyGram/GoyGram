import subprocess
import sys
import textwrap
import unittest


class BootstrapSchemaTests(unittest.TestCase):
    def run_fresh(self, script):
        subprocess.run(
            [sys.executable, "-c", textwrap.dedent(script)],
            check=True,
            timeout=10,
        )

    def test_codec_can_use_bootstrap_before_schema_info(self):
        self.run_fresh(r"""
            from goygram import ext
            key, iv, block = bytes(32), bytes(32), bytes(16)
            assert ext.aes_ige_dec(ext.aes_ige_enc(block, key, iv), key, iv) == block
            assert ext.serialize_method("req_pq_multi", {"nonce": b"\x01" * 16}) == bytes.fromhex("f18e7ebe") + b"\x01" * 16
            params = {
                "nonce": b"\x01" * 16, "server_nonce": b"\x02" * 16,
                "pq": b"\x01\x23", "server_public_key_fingerprints": [7, -1],
            }
            wire = bytes.fromhex(
                "632416050101010101010101010101010101010102020202020202020202020202020202"
                "0201230015c4b51c020000000700000000000000ffffffffffffffff"
            )
            assert ext.serialize_constructor("resPQ", params) == wire
            assert ext.deserialize_constructor(wire) == {"_": "resPQ", **params}
            assert ext.schema_info() == {"layer": 0, "methods": 21, "constructors": 27}
        """)

    def test_decode_can_use_bootstrap_before_other_tl_calls(self):
        self.run_fresh(r"""
            from goygram import ext
            wire = bytes.fromhex(
                "632416050101010101010101010101010101010102020202020202020202020202020202"
                "0201230015c4b51c020000000700000000000000ffffffffffffffff"
            )
            decoded = ext.deserialize_constructor(wire)
            assert decoded["_"] == "resPQ" and decoded["server_public_key_fingerprints"] == [7, -1]
            assert ext.schema_info()["layer"] == 0
        """)

    def test_explicit_json_schema_wins_without_prior_schema_access(self):
        self.run_fresh(r"""
            import json
            from goygram import ext
            schema = {"layer": 234, "methods": {"custom.call": {"cid": 0x10203040, "fields": []}}}
            info = ext.load_schema(json.dumps(schema))
            assert info == ext.schema_info() == {"layer": 234, "methods": 1, "constructors": 0}
            assert ext.serialize_method("custom.call", {}) == bytes.fromhex("40302010")
            try:
                ext.serialize_method("req_pq_multi", {"nonce": bytes(16)})
            except ValueError:
                pass
            else:
                raise AssertionError("embedded schema replaced explicit JSON")
        """)

    def test_cached_public_init_does_not_probe_bootstrap(self):
        self.run_fresh(r"""
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from unittest.mock import patch
            from goygram import ext, schema_manager as manager
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                api = root / "api.tl"
                mtproto = root / "mtproto.tl"
                layer = root / "schema.layer"
                api.write_text("---functions---\ncustom.call#10203040 = Result;\n// LAYER 241\n")
                mtproto.write_text("custom.response#40302010 value:int = Result;\n")
                layer.write_text("241")
                with (
                    patch.multiple(manager, CACHE_SCHEMA_PATH=api, CACHE_MTPROTO_PATH=mtproto, CACHE_LAYER_PATH=layer),
                    patch.object(manager, "_http_get", side_effect=AssertionError("unexpected WAN request")) as wan,
                    patch.object(ext, "schema_info", side_effect=AssertionError("unexpected bootstrap discovery")) as discovery,
                ):
                    assert manager.init_schema(ext) == 241
                    discovery.assert_not_called()
                    wan.assert_not_called()
                assert ext.schema_info() == {"layer": 241, "methods": 1, "constructors": 1}
                assert ext.serialize_method("custom.call", {}) == bytes.fromhex("40302010")
        """)

    def test_bad_explicit_schema_preserves_default(self):
        self.run_fresh(r"""
            from goygram import ext
            try:
                ext.load_schema("{")
            except ValueError:
                pass
            else:
                raise AssertionError("malformed JSON accepted")
            assert ext.schema_info() == {"layer": 0, "methods": 21, "constructors": 27}
        """)

    def test_explicit_tl_installation_wins_against_first_access(self):
        self.run_fresh(r"""
            from concurrent.futures import ThreadPoolExecutor
            from threading import Barrier
            from goygram import ext
            ready = Barrier(8)
            def load_or_discover(index):
                ready.wait()
                if index == 0:
                    return ext.load_schema_tl("---functions---\ncustom.call#10203040 = Result;", 241)
                return ext.schema_info()
            with ThreadPoolExecutor(max_workers=8) as pool:
                seen = list(pool.map(load_or_discover, range(8)))
            assert all(info["layer"] in (0, 241) for info in seen)
            assert ext.schema_info() == {"layer": 241, "methods": 1, "constructors": 0}
            assert ext.serialize_method("custom.call", {}) == bytes.fromhex("40302010")
        """)
