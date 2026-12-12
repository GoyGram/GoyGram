from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from goygram.stubgen import generate


class ResponseStubTests(TestCase):
    def test_response_shapes_and_dynamic_fallback(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            api = root / "api.tl"
            api.write_text(
                "boolTrue#997275b5 = Bool;\n"
                "message#102 id:int = Message;\n"
                "messageEmpty#103 id:int = Message;\n"
                "---functions---\n"
                "messages.readMessage#201 id:int = Message;\n"
                "messages.readMessages#202 id:int = Vector<Message>;\n"
                "messages.markRead#203 id:int = Bool;\n"
                "auth.sendCode#204 phone_number:string = auth.SentCode;\n",
                encoding="utf-8",
            )
            mtproto = root / "mtproto.tl"
            mtproto.write_text("", encoding="utf-8")
            bot = root / "bot.json"
            bot.write_text(
                '{"types":{"User":{"fields":[{"name":"id","types":["Integer"]}]},'
                '"Message":{"fields":[{"name":"message_id","types":["Integer"]}]}},'
                '"methods":{"getMe":{"returns":["User"]},'
                '"getUpdates":{"returns":["Array of Message"]},'
                '"editMessageText":{"returns":["Message","True"]}}}',
                encoding="utf-8",
            )
            generate(root, api_tl=api, mtproto_tl=mtproto, bot_api_json=bot)
            stub = (root / "client.pyi").read_text(encoding="utf-8")
            compile(stub, "client.pyi", "exec")
            self.assertIn("def getMe(self, **kwargs: Unpack[_types.getMe]) -> _types.User:", stub)
            self.assertIn("def getUpdates(self, **kwargs: Unpack[_types.getUpdates]) -> list[_types.Message]:", stub)
            self.assertIn("def editMessageText(self, **kwargs: Unpack[_types.editMessageText]) -> _types.Message | Literal[True]:", stub)
            self.assertIn("def mt_messages_read_message(self, **kwargs: Unpack[_types.messages_readMessage]) -> _MTReply[_types.message | _types.messageEmpty]:", stub)
            self.assertIn("def mt_messages_read_messages(self, **kwargs: Unpack[_types.messages_readMessages]) -> _MTReply[list[_types.message | _types.messageEmpty]]:", stub)
            self.assertIn("def mt_messages_mark_read(self, **kwargs: Unpack[_types.messages_markRead]) -> _MTReply[_types.boolTrue]:", stub)
            self.assertIn("def mt_auth_send_code(self, **kwargs: Unpack[_types.auth_sendCode]) -> dict[str, Any]:", stub)
            self.assertNotIn("def messages_read_message(", stub)
            self.assertNotIn("def mt_getMe(", stub)
            self.assertIn("def __getattr__(self, name: str) -> Callable[..., Awaitable[Any]]:", stub)
            self.assertIn("def get_me(self, refresh: bool = False) -> dict[str, Any] | None:", stub)
