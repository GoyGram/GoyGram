import subprocess
import sys
import unittest


class PublicImportTest(unittest.TestCase):
    def test_mtproto_core_import_does_not_load_bot_http_or_full_client(self):
        subprocess.run([sys.executable, "-I", "-c", """
import sys
from goygram import ext
from goygram.transports import MTNet
assert MTNet.__module__ == 'goygram.transports.mtproto'
assert 'aiohttp' not in sys.modules
assert 'goygram.client' not in sys.modules
"""], check=True)

    def test_lazy_exports_preserve_discovery_and_object_identity(self):
        subprocess.run([sys.executable, "-I", "-c", """
import goygram
import goygram.transports as transports
assert {'GoyGram', 'Session', 'StopPropagation'} <= set(dir(goygram))
assert {'BotNet', 'MTNet'} <= set(dir(transports))
from goygram import GoyGram, Session, StopPropagation
from goygram.client import GoyGram as original
from goygram.session import Session as original_session
from goygram.transports import BotNet, MTNet
from goygram.transports.botapi import BotNet as original_bot
from goygram.transports.mtproto import MTNet as original_mt
assert GoyGram is original and Session is original_session
assert BotNet is original_bot and MTNet is original_mt
assert callable(StopPropagation)
"""], check=True)
