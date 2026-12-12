import unittest

from goygram import tl
from goygram.protocol.tl_core import MTCodec, tl_bytes
from goygram.tl import schema


class LegacyTLSchemaTests(unittest.TestCase):
    def test_legacy_scalar_and_vector_wire_stays_identical(self):
        for size in (0, 1, 253, 254, 255, 1024):
            value = bytes((i & 255 for i in range(size)))
            self.assertEqual(schema.enc_bytes(value), tl_bytes(value))
            self.assertEqual(schema.pad4(size), -size % 4)
        self.assertEqual(schema.enc_str("🦊"), tl_bytes("🦊".encode()))
        self.assertEqual(schema.enc_val("Vector<long>", [7, -1]),
                         bytes.fromhex("15c4b51c020000000700000000000000ffffffffffffffff"))
        self.assertEqual(schema.enc_val("Vector<Vector<int>>", [[42], []]),
                         bytes.fromhex("15c4b51c0200000015c4b51c010000002a00000015c4b51c00000000"))

    def test_classes_and_reg_are_still_exported_and_serialize(self):
        for name in ("TlObj", "Ping", "ResPQ", "MsgsAck", "PQInnerData", "InvokeWithLayer", "REG", "enc_val"):
            self.assertIs(getattr(tl, name), getattr(schema, name))
        self.assertIs(tl.REG[tl.Ping.cid], tl.Ping)
        ping = tl.Ping(17)
        self.assertEqual(ping.to_dict(), {"ping_id": 17})
        self.assertEqual(ping.to_bytes(), bytes.fromhex("ec77be7a1100000000000000"))
        self.assertEqual(tl.MsgsAck([17]).to_bytes(), bytes.fromhex("59b4d66215c4b51c010000001100000000000000"))
        self.assertEqual(tl.InvokeWithLayer(237, ping).to_bytes(), bytes.fromhex("0d0d9bdaed000000") + ping.to_bytes())
        self.assertEqual(tl.InvokeWithLayer(237, ping.to_bytes()).to_bytes(), tl.InvokeWithLayer(237, ping).to_bytes())
        fields = {"pq": b"\x0f", "p": b"\x03", "q": b"\x05", "nonce": bytes(16), "server_nonce": bytes(16), "new_nonce": bytes(32)}
        self.assertEqual(tl.PQInnerData(**fields).to_bytes(), MTCodec().p_q_inner_data(**fields))
        bad_pq = tl.PQInnerData(**(fields | {"new_nonce": b"short"}))
        with self.assertRaisesRegex(ValueError, "32 bytes"):
            bad_pq.to_bytes()
