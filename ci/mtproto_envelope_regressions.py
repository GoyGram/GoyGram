import asyncio
import gzip
import unittest
from unittest.mock import patch

from goygram.protocol.tl_core import build_msg_container, i64, tl_bytes, u32
from goygram.transports import _mtproto_envelopes as envelopes
from goygram.transports import mtproto


_UPDATE_WIRE = u32(0x44332211)
_UPDATE = {"_": "updateExample"}


def packed(value):
    return u32(envelopes.GZIP_PACKED) + tl_bytes(gzip.compress(value, mtime=0))


def decode(data):
    return _UPDATE if data == _UPDATE_WIRE else {"_": "unknownConstructor"}


class MTProtoEnvelopeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.net = mtproto.MTNet("127.0.0.1", 1, None)
        ext_patch = patch.object(mtproto._require_rx(), "deserialize_constructor", side_effect=decode)
        ext_patch.start()
        self.addCleanup(ext_patch.stop)

    def test_unwraps_valid_gzip_members_with_exact_total_limit(self):
        budget = envelopes.GzipBudget(4)
        value = gzip.compress(b"ab") + gzip.compress(b"cd") + gzip.compress(b"") + b"\x00"
        with patch.object(envelopes, "_GZIP_INPUT_CHUNK", 3):
            self.assertEqual(budget.unpack(value), b"abcd")
        self.assertEqual(budget.remaining, 0)

    def test_cumulative_gzip_limit_is_not_reset_for_inner_envelopes(self):
        inner = packed(_UPDATE_WIRE)
        self.assertEqual(self.net._parse_rpc_result(packed(inner)), {"ok": True, "result": _UPDATE})
        with patch.object(envelopes, "_MAX_GZIP_OUTPUT", len(inner)):
            result = self.net._parse_rpc_result(packed(inner))
        self.assertEqual(result["error"], "SCHEMA_DECODE_FAILED")
        self.assertIn("size limit", result["error_message"])

    def test_gzip_depth_limit_is_shared_with_fallback_container(self):
        message = build_msg_container([(17, 0, packed(_UPDATE_WIRE))])
        with patch.object(envelopes, "MAX_ENVELOPE_DEPTH", 1), patch.object(self.net, "_dispatch_update") as dispatch:
            self.net._consume_message(message)
            dispatch.assert_not_called()
        valid = build_msg_container([(21, 0, packed(_UPDATE_WIRE))])
        with patch.object(self.net, "_dispatch_update") as dispatch:
            self.net._consume_message(valid)
            dispatch.assert_called_once_with(_UPDATE)

    def test_sibling_gzip_members_have_one_shared_output_budget(self):
        message = build_msg_container([(17, 0, packed(_UPDATE_WIRE)), (21, 0, packed(_UPDATE_WIRE))])
        with patch.object(envelopes, "_MAX_GZIP_OUTPUT", len(_UPDATE_WIRE)), patch.object(self.net, "_dispatch_update") as dispatch:
            self.net._consume_message(message)
            dispatch.assert_called_once_with(_UPDATE)

    async def test_crossing_the_rpc_envelope_keeps_the_output_budget(self):
        request_id = 12
        future = asyncio.get_running_loop().create_future()
        self.net.pending[request_id] = (future, {"act": "test"})
        message = u32(0xF35C6D01) + i64(request_id) + packed(_UPDATE_WIRE)
        with patch.object(envelopes, "_MAX_GZIP_OUTPUT", len(message)):
            self.net._consume_message(packed(message))
        self.assertTrue(future.done())
        self.assertEqual((await future)["error"], "SCHEMA_DECODE_FAILED")

    def test_truncated_gzip_gives_a_controlled_error(self):
        wire = u32(envelopes.GZIP_PACKED) + tl_bytes(gzip.compress(_UPDATE_WIRE)[:-1])
        self.assertEqual(self.net._parse_rpc_result(wire)["error"], "SCHEMA_DECODE_FAILED")

    def test_container_count_guard_leaves_an_ordinary_small_container_unprocessed(self):
        message = build_msg_container([(17, 0, _UPDATE_WIRE), (21, 0, _UPDATE_WIRE)])
        with patch.object(envelopes, "MAX_CONTAINER_ITEMS", 1), patch.object(self.net, "_dispatch_update") as dispatch:
            self.net._consume_message(message)
            dispatch.assert_not_called()


    def test_a_gzip_child_preserves_the_envelope_id_without_deduping_twice(self):
        with (
            patch.object(self.net, "_consume_message", wraps=self.net._consume_message) as consume,
            patch.object(self.net, "_track_message", wraps=self.net._track_message) as track,
            patch.object(self.net, "_dispatch_update") as dispatch,
        ):
            self.net._consume_message(packed(_UPDATE_WIRE), 17, 1)
        track.assert_called_once_with(17, 1, envelopes.GZIP_PACKED)
        self.assertEqual(consume.call_args.args, (_UPDATE_WIRE, 17, 1))
        dispatch.assert_called_once_with(_UPDATE)

    def test_fallback_container_stops_when_a_child_rotates_the_session(self):
        message = build_msg_container([(17, 0, _UPDATE_WIRE), (21, 0, _UPDATE_WIRE)])

        def rotate(_):
            self.net.session_id = b"new_stat"

        with patch.object(self.net, "_dispatch_update", side_effect=rotate) as dispatch:
            self.net._consume_message(message)
        dispatch.assert_called_once_with(_UPDATE)
