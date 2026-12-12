import unittest
from unittest.mock import AsyncMock, Mock, call, patch

from goygram.client import AppCore
from goygram.dc_fetcher import DcEndpoint, pick_dc_endpoint, pick_reachable_dc


class DeleteMessageIDs(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = AppCore.__new__(AppCore)
        self.app.via = Mock(return_value="bot")
        self.app.bot_req = AsyncMock()

    async def test_decimal_string_is_one_message(self):
        self.assertTrue(await self.app.delete_msg("bot:8", "123"))
        self.app.bot_req.assert_awaited_once_with("deleteMessage", chat_id=8, message_id=123)

    async def test_empty_sequence_does_not_resolve_route_or_call_api(self):
        self.assertTrue(await self.app.delete_msg("mt:8", []))
        self.app.via.assert_not_called()
        self.app.bot_req.assert_not_awaited()

    async def test_bad_ids_reject_whole_batch_before_calling_api(self):
        for values in ([123, "not an ID"], [123, 0], [123, True]):
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, "positive decimal"):
                await self.app.delete_msg("bot:8", values)
        self.app.bot_req.assert_not_awaited()


class DCSelection(unittest.TestCase):
    def test_unresponsive_sparse_map_returns_first_configured_endpoint(self):
        endpoint = DcEndpoint(8, "::1", 443)
        candidates = {4: [], 8: [endpoint], 0: [endpoint]}
        with patch("goygram.dc_fetcher.probe_dc_endpoint", return_value=False) as probe:
            self.assertIs(pick_reachable_dc(candidates, 4), endpoint)
            probe.assert_called_once_with(endpoint)
        self.assertIs(pick_dc_endpoint({4: [], 8: [endpoint]}, 4), endpoint)

    def test_preferred_probe_then_reachable_alternative(self):
        preferred = DcEndpoint(2, "127.0.0.2", 443)
        fallback = DcEndpoint(1, "127.0.0.1", 443)
        with patch("goygram.dc_fetcher.probe_dc_endpoint", side_effect=[False, True]) as probe:
            self.assertIs(pick_reachable_dc({1: [fallback], 2: [preferred]}, 2), fallback)
        self.assertEqual(probe.call_args_list, [call(preferred), call(fallback)])

    def test_empty_maps_fail_explicitly(self):
        for picker in (pick_dc_endpoint, pick_reachable_dc):
            with self.subTest(picker=picker), self.assertRaisesRegex(RuntimeError, "No available endpoint"):
                picker({4: []}, 4)
