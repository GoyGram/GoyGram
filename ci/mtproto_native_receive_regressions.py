import hashlib
import struct
import unittest

from goygram import ext
from goygram.protocol.tl_core import kdf_msg


class NativeReceiveMetadataTests(unittest.TestCase):
    def test_accepts_minimum_and_maximum_normal_padding(self):
        auth = bytes(range(256))
        auth_id = hashlib.sha1(auth).digest()[-8:]
        session = b"session1"
        boolean = bytes.fromhex("b5757299")
        rpc = struct.pack("<Iq", 0xF35C6D01, 8) + boolean

        for body, padding, msg_id in ((boolean, 12, 17), (rpc, 1024, 21)):
            plaintext = b"salt1234" + session + struct.pack("<qii", msg_id, 1, len(body)) + body + b"p" * padding
            message_key = hashlib.sha256(auth[96:128] + plaintext).digest()[8:24]
            key, iv = kdf_msg(auth, message_key, False)
            packet = auth_id + message_key + ext.aes_ige_enc(plaintext, key, iv)
            self.assertEqual(ext.mtproto_open(packet, auth, auth_id, session), (msg_id, 1, body))
