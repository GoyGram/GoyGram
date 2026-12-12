from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from goygram.stubgen import _core_pyi, generate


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
                "auth.sendCode#204 phone_number:string = auth.SentCode;\n"
                "invokeWithLayer#205 layer:int = Bool;\n"
                "ping#206 ping_id:long = Bool;\n",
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
            self.assertNotIn("def getMe(", stub)
            self.assertIn("def get_updates(self, **kwargs: Unpack[_types.getUpdates]) -> list[_types.Message]:", stub)
            self.assertIn("def edit_message_text(self, **kwargs: Unpack[_types.editMessageText]) -> _types.Message | Literal[True]:", stub)
            self.assertIn("def mt_messages_read_message(self, **kwargs: Unpack[_types.messages_readMessage]) -> _MTReply[_types.message | _types.messageEmpty]:", stub)
            self.assertIn("def mt_messages_read_messages(self, **kwargs: Unpack[_types.messages_readMessages]) -> _MTReply[list[_types.message | _types.messageEmpty]]:", stub)
            self.assertIn("def mt_messages_mark_read(self, **kwargs: Unpack[_types.messages_markRead]) -> _MTReply[_types.boolTrue]:", stub)
            self.assertIn("def mt_auth_send_code(self, **kwargs: Unpack[_types.auth_sendCode]) -> dict[str, Any]:", stub)
            self.assertIn("def mt_ping(self, **kwargs: Unpack[_types.ping])", stub)
            self.assertNotIn("def mt_invoke_with_layer(", stub)
            self.assertNotIn("def mt_messages_readMessage(", stub)
            self.assertNotIn("def getUpdates(", stub)
            self.assertNotIn("def messages_read_message(", stub)
            self.assertNotIn("@overload", stub)
            self.assertEqual(stub.count("def bot_req("), 1)
            self.assertEqual(stub.count("def mt_req("), 1)
            self.assertIn("def mt_req(self, act: str, **kw: Any) -> dict[str, Any]:", stub)
            self.assertIn("def bot_req(self, meth: str, **kw: Any) -> Any:", stub)
            self.assertNotIn("def mt_getMe(", stub)
            self.assertIn("def __getattr__(self, name: str) -> Callable[..., Awaitable[Any]]:", stub)
            self.assertIn("def get_me(self, refresh: bool = False) -> dict[str, Any] | None:", stub)


    def test_public_bound_methods_are_emitted_with_concrete_signatures(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            modules = root / "_client_parts"
            modules.mkdir()
            (modules / "media.py").write_text(
                "async def send(self: AppCore, name: str, /, *, files: list[bytes]) -> int:\n"
                "    return len(files)\n"
                "def report(\n"
                "    self: AppCore,\n"
                "    name: str,\n"
                ") -> str:\n"
                "    return name\n",
                encoding="utf-8",
            )
            client = root / "client.py"
            client.write_text("class GoyGram:\n    pass\n", encoding="utf-8")
            client.with_name("_client_core.py").write_text(
                "from ._client_parts import media as _media\n"
                "class AppCore:\n"
                "    send = _media.send\n"
                "    show = _media.report\n"
                "    _hidden = _media.report\n",
                encoding="utf-8",
            )
            signatures, names = _core_pyi(client)
            self.assertEqual(names, {"send", "show"})
            self.assertEqual(signatures, [
                "    async def send(self, name: str, /, *, files: list[bytes]) -> int: ...",
                "    def show(",
                "        self,",
                "        name: str,",
                "    ) -> str: ...",
            ])
