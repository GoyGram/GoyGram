import asyncio
import struct
import unittest
from unittest.mock import AsyncMock, patch

from goygram.core.bus import Bus
from goygram.errors import ConnectionClosedError
from goygram.protocol.tl_core import MsgIdGen
from goygram.transports.mtproto import MTNet


def notice(request_id, code):
    return struct.pack("<Iqii", 0xA7EFF811, request_id, 1, code)


def server_id(seconds):
    return seconds * 2**32 + 1


class MessageClock(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.mt = MTNet("localhost", 443, Bus())

    def remember(self, name):
        request_id = self.mt.msg_ids.next()
        result = asyncio.get_running_loop().create_future()
        self.mt.pending[request_id] = (result, {"act": name}, None, None)
        return request_id, result

    async def test_forward_correction_retries_same_future_only_once(self):
        mt = self.mt
        with patch("goygram.protocol.tl_core.time.time", return_value=1_700_000_000):
            request, result = self.remember("help.getConfig")
            session = mt.session_id
            send = AsyncMock()
            with patch.object(mt, "send", send):
                mt._consume_message(notice(request, 16), server_id(1_700_000_400))
                await asyncio.sleep(0)
            fresh = mt._retry_msg_ids[result]
            send.assert_awaited_once_with({"act": "help.getConfig"}, req_msg_id=fresh)
            self.assertEqual(fresh >> 32, 1_700_000_400)
            self.assertEqual(mt.session_id, session)
            self.assertIs(mt.pending[fresh][0], result)
            mt._consume_message(notice(fresh, 16), server_id(1_700_000_401))
            with self.assertRaisesRegex(ConnectionError, "retry failed"):
                await result

    async def test_backward_correction_rotates_session_and_does_not_replay_others(self):
        mt = self.mt
        with patch("goygram.protocol.tl_core.time.time", return_value=1_700_000_000):
            request, result = self.remember("help.getConfig")
            _, other = self.remember("users.getUsers")
            mt.seq = 3
            session = mt.session_id
            send = AsyncMock()
            with patch.object(mt, "send", send):
                mt._consume_message(notice(request, 17), server_id(1_699_999_900))
                await asyncio.sleep(0)
            fresh = mt._retry_msg_ids[result]
            send.assert_awaited_once_with({"act": "help.getConfig"}, req_msg_id=fresh)
            self.assertEqual(fresh >> 32, 1_699_999_900)
            self.assertNotEqual(mt.session_id, session)
            self.assertEqual(mt.seq, 0)
            with self.assertRaises(ConnectionClosedError):
                await other
            result.cancel()

    async def test_unmatched_notice_does_not_change_clock(self):
        mt = self.mt
        with patch("goygram.protocol.tl_core.time.time", return_value=1_700_000_000):
            mt._consume_message(notice(4, 17), server_id(1_699_999_900))
            self.assertEqual(mt.msg_ids.next() >> 32, 1_700_000_000)

    async def test_container_resends_only_its_pending_members(self):
        mt = self.mt
        with patch("goygram.protocol.tl_core.time.time", return_value=1_700_000_000):
            old_child, child = self.remember("help.getConfig")
            outer = mt.msg_ids.next()
            mt.pending[outer] = {"type": "container", "msg_ids": [old_child]}
            mt._pending_containers.add(outer)
            resend = AsyncMock()
            with patch.object(mt, "_resend_container", resend):
                mt._consume_message(notice(outer, 16), server_id(1_700_000_400))
                await asyncio.sleep(0)
            fresh_child = mt._retry_msg_ids[child]
            fresh_outer, = mt._pending_containers
            resend.assert_awaited_once_with(fresh_outer, [{"act": "help.getConfig"}], [fresh_child])
            self.assertLess(fresh_child, fresh_outer)
            child.cancel()

    def test_message_ids_are_monotonic_with_nonempty_fraction(self):
        clock = MsgIdGen()
        with patch("goygram.protocol.tl_core.time.time", side_effect=[1_700_000_000, 1_700_000_000, 1_699_999_999]):
            ids = [clock.next() for _ in range(3)]
        self.assertEqual(ids, sorted(set(ids)))
        self.assertTrue(all(mid % 4 == 0 and mid & 0xFFFFFFFF for mid in ids))
