import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from goygram import schema_manager as schema


class StartupSchemaTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        previous_paths = patch.multiple(
            schema, CACHE_SCHEMA_PATH=self.root / "api.tl",
            CACHE_MTPROTO_PATH=self.root / "mtproto.tl",
            CACHE_LAYER_PATH=self.root / "layer",
        )
        previous_paths.start()
        self.addCleanup(previous_paths.stop)
        self.api = "// LAYER 237\n---types---\n"
        self.mtproto = "---types---\n"
        self.native = Mock()

    def write_cache(self, layer=237):
        schema.CACHE_SCHEMA_PATH.write_text(self.api)
        schema.CACHE_MTPROTO_PATH.write_text(self.mtproto)
        schema.CACHE_LAYER_PATH.write_text(str(layer))

    def test_complete_valid_cache_avoids_foreground_network(self):
        self.write_cache()
        with patch.object(schema, "_latest_layer", side_effect=AssertionError), patch.object(
            schema, "_fetch_and_cache_schema", side_effect=AssertionError
        ), patch.object(schema, "_load_schema") as load, patch.object(schema.threading, "Thread") as thread:
            self.assertEqual(schema.init_schema(self.native), 237)
        load.assert_called_once_with(self.native, self.api, self.mtproto, 237)
        thread.return_value.start.assert_called_once_with()
        self.assertGreater(thread.call_args.kwargs["args"][-1], 0)

    def test_stale_but_valid_cache_schedules_immediate_background_refresh(self):
        self.write_cache()
        past = time.time() - schema.REFRESH_INTERVAL - 60
        os.utime(schema.CACHE_LAYER_PATH, times=(past, past))
        with patch.object(schema, "_load_schema"), patch.object(schema.threading, "Thread") as thread:
            self.assertEqual(schema.init_schema(self.native), 237)
        self.assertEqual(thread.call_args.kwargs["args"][-1], 0)

    def test_inconsistent_cache_stays_on_blocking_fetch_path(self):
        self.write_cache(layer=236)
        with patch.object(schema, "_latest_layer", return_value=237), patch.object(
            schema, "_fetch_and_cache_schema", return_value=(self.api, self.mtproto)
        ) as fetch, patch.object(schema, "_load_schema"), patch.object(schema.threading, "Thread"):
            self.assertEqual(schema.init_schema(self.native), 237)
        fetch.assert_called_once_with(237)

    def test_background_reload_reuses_fetched_update_after_rpcs_drain(self):
        self.native.schema_info.return_value = {"layer": 236}
        active = Mock(side_effect=[False, True])
        on_layer = Mock()
        with patch.object(schema.time, "sleep", side_effect=[None, None, StopIteration]) as sleep, patch.object(
            schema, "_latest_layer", return_value=237
        ), patch.object(schema, "_fetch_and_cache_schema", return_value=(self.api, self.mtproto)) as fetch, patch.object(
            schema, "_load_schema"
        ) as load, patch.object(schema, "_atomic_write"):
            with self.assertRaises(StopIteration):
                schema._background_update(self.native, on_layer, active, 0)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [0, 5, schema.REFRESH_INTERVAL])
        fetch.assert_called_once_with(237)
        load.assert_called_once_with(self.native, self.api, self.mtproto, 237)
        on_layer.assert_called_once_with(237)
