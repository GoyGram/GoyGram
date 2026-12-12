import ast
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from goygram._stub_docs import MethodDocs
from goygram.stubgen import _core_pyi, generate, main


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
            untrusted = "Punctuation \" ' \\ \x00 \n more text."
            bot.write_text(
                json.dumps(
                    {
                        "types": {
                            "User": {"fields": [{"name": "id", "types": ["Integer"], "description": untrusted}]},
                            "Message": {"fields": [{"name": "message_id", "types": ["Integer"]}]},
                            "Dice": {"fields": [{"name": "value", "types": ["Integer"]}]},
                        },
                        "methods": {
                            "getMe": {"returns": ["User"]},
                            "sendDice": {"returns": ["Message"]},
                            "getUpdates": {"returns": ["Array of Message"]},
                            "editMessageText": {
                                "returns": ["Message", "True"],
                                "description": ["Edit a message."],
                                "fields": [{"name": "text", "types": ["String"], "description": untrusted}],
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )
            docs = {"messages.readMessage": MethodDocs(summary="Read a message.", fields={"id": "Message identifier."})}
            with patch(
                "goygram._stub_docs.load_tl_docs",
                return_value=(docs, {"message": MethodDocs("Message type.", {"id": "Message id."})}),
            ) as loader:
                generate(root, api_tl=api, mtproto_tl=mtproto, bot_api_json=bot, docs_cache=root, fetch_docs=True)
            self.assertTrue(loader.call_args.kwargs["fetch"])
            self.assertEqual(loader.call_args.kwargs["cache_dir"], root)
            stub = (root / "client.pyi").read_text(encoding="utf-8")
            module = ast.parse(stub)
            client = next(node for node in module.body if isinstance(node, ast.ClassDef) and node.name == "GoyGram")
            methods = {node.name: node for node in client.body if isinstance(node, ast.AsyncFunctionDef)}
            returns = {name: ast.unparse(node.returns) for name, node in methods.items() if node.returns is not None}
            self.assertEqual(returns["getMe"], "_types.User")
            self.assertEqual(returns["get_updates"], "list[_types.Message]")
            self.assertEqual(returns["getUpdates"], "list[_types.Message]")
            self.assertEqual(returns["edit_message_text"], "_types.Message | Literal[True]")
            self.assertEqual(returns["editMessageText"], returns["edit_message_text"])
            self.assertEqual(returns["mt_messages_read_message"], "_MTReply[_types.message | _types.messageEmpty]")
            self.assertEqual(returns["mt_messages_readMessage"], returns["mt_messages_read_message"])
            self.assertEqual(
                returns["mt_messages_read_messages"], "_MTReply[list[_types.message | _types.messageEmpty]]"
            )
            self.assertEqual(returns["mt_messages_mark_read"], "_MTReply[_types.boolTrue]")
            self.assertEqual(returns["mt_auth_send_code"], "dict[str, Any]")
            self.assertIn("mt_ping", methods)
            self.assertIn("mt_invokeWithLayer", methods)
            self.assertNotIn("mt_invoke_with_layer", methods)
            self.assertNotIn("messages_read_message", methods)
            self.assertNotIn("@overload", stub)
            self.assertEqual(stub.count("def bot_req("), 1)
            self.assertEqual(stub.count("def mt_req("), 1)
            self.assertEqual(returns["mt_req"], "Any")
            self.assertEqual(returns["bot_req"], "Any")
            self.assertNotIn("mt_getMe", methods)
            self.assertIn("def __getattr__(self, name: str) -> Callable[..., Awaitable[Any]]:", stub)
            self.assertEqual(returns["get_me"], "dict[str, Any] | None")
            self.assertIn("# MTProto: messages", stub)
            self.assertIn("# Bot API: Updating messages", stub)
            edit_docs = ast.get_docstring(methods["editMessageText"]) or ""
            self.assertIn("Edit a message.", edit_docs)
            self.assertIn(" ".join(untrusted.split()), " ".join(edit_docs.split()))
            self.assertIn("Message identifier.", ast.get_docstring(methods["mt_messages_read_message"]) or "")
            types = ast.parse((root / "telegram.py").read_text(encoding="utf-8"))
            user = next(node for node in types.body if isinstance(node, ast.ClassDef) and node.name == "User")
            self.assertIn("Punctuation", ast.get_docstring(user) or "")
            message = next(node for node in types.body if isinstance(node, ast.ClassDef) and node.name == "message")
            self.assertIn("Message id.", ast.get_docstring(message) or "")
            generated_types = {node.name for node in types.body if isinstance(node, ast.ClassDef)}
            generated_aliases = {
                node.targets[0].id
                for node in types.body
                if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
            }
            self.assertIn("Dice", generated_types)
            self.assertNotIn("sendDice", generated_types)
            self.assertNotIn("sendDice", methods)
            self.assertNotIn("mt_editMessageText", generated_aliases)
            self.assertNotIn("mt_edit_message_text", generated_aliases)
            self.assertIn("edit_message_text", generated_aliases)
            self.assertLessEqual(max(map(len, stub.splitlines())), 120)

    def test_offline_cli_with_local_schema_does_not_open_urls(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            tl = root / "api.tl"
            bot = root / "bot.json"
            tl.write_text("", encoding="utf-8")
            bot.write_text("{}", encoding="utf-8")
            arguments = [
                "--offline",
                "--api-tl",
                str(tl),
                "--mtproto-tl",
                str(tl),
                "--bot-api-json",
                str(bot),
                "--out",
                str(root),
                "--docs-cache",
                str(root),
                "--fetch-docs",
            ]
            with (
                patch("urllib.request.urlopen", side_effect=AssertionError("network is forbidden")) as schema_network,
                patch("goygram._stub_docs.urlopen", side_effect=AssertionError("network is forbidden")) as docs_network,
            ):
                self.assertEqual(main(arguments), 0)
            schema_network.assert_not_called()
            docs_network.assert_not_called()

    def test_public_bound_methods_are_emitted_with_concrete_signatures(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            modules = root / "_client_parts"
            modules.mkdir()
            (modules / "media.py").write_text(
                "async def send(self: AppCore, name: str, /, *, files: list[bytes]) -> int:\n"
                '    """Send the supplied files."""\n'
                "    return len(files)\n"
                "def report(\n"
                "    self: AppCore,\n"
                "    name: str,\n"
                ") -> str:\n"
                '    """Report the supplied name."""\n'
                "    return name\n",
                encoding="utf-8",
            )
            client = root / "client.py"
            client.write_text(
                "class GoyGram:\n"
                "    @property\n"
                "    def ready(self) -> bool:\n"
                '        """Whether startup has completed."""\n'
                "        return True\n",
                encoding="utf-8",
            )
            client.with_name("_client_core.py").write_text(
                "from ._client_parts import media as _media\n"
                "class AppCore:\n"
                "    send = _media.send\n"
                "    show = _media.report\n"
                "    _hidden = _media.report\n",
                encoding="utf-8",
            )
            signatures, names = _core_pyi(client)
            self.assertEqual(names, {"ready", "send", "show"})
            parsed = ast.parse("class GoyGram:\n" + "\n".join(signatures))
            klass = parsed.body[0]
            assert isinstance(klass, ast.ClassDef)
            methods = {
                node.name: node for node in klass.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            self.assertEqual(ast.get_docstring(methods["send"]), "Send the supplied files.")
            self.assertEqual(ast.get_docstring(methods["show"]), "Report the supplied name.")
            self.assertEqual(ast.get_docstring(methods["ready"]), "Whether startup has completed.")
            self.assertIsNone(methods["send"].args.posonlyargs[0].annotation)
            self.assertEqual(methods["send"].args.posonlyargs[1].arg, "name")
            self.assertEqual(methods["show"].args.args[0].arg, "self")
