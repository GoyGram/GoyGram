from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
from urllib.error import HTTPError

from goygram import _stub_docs

_INDEX = """{
  "messages.sendMessage": {"summary": "Send a & b", "parameters": {"message": "Body [text](https://example.test/)" }},
  "channels.sendMessage": {"description": "Send to a fixture channel", "parameters": {}},
  "../ignore": {"summary": "Wrong name", "parameters": {}}
}"""

_PAGE = """
<meta property="description" content="Message &amp; context">
<h1 id="dev_page_title">messages.sendMessage</h1>
<h3><a href="#parameters" id="parameters">Parameters</a></h3>
<table><tr><th>Name</th><th>Type</th><th>Description</th></tr>
<tr><td>peer</td><td><a href="/type/InputPeer">InputPeer</a></td><td>Destination <code>peer</code></td></tr>
<tr><td>random_id</td><td>long</td><td>ID<br>of request</td></tr></table>
<h3>Possible errors</h3><table><tr><td>BadError</td><td>400</td><td>Not a parameter</td></tr></table>
"""


class StubDocsRegressions(TestCase):
    def test_explicit_fetch_exact_namespace_and_offline_cached_fields(self):
        with TemporaryDirectory() as root, mock.patch.object(_stub_docs, "_download", side_effect=[_INDEX, _PAGE, _PAGE, None]) as fetch:
            directory = Path(root)
            requested = ["messages.sendMessage", "channels.sendMessage", "channels.fake", "../ignore"]
            self.assertEqual(_stub_docs.load_mtproto_docs(requested, cache_dir=directory), {})
            fetch.assert_not_called()
            docs = _stub_docs.load_mtproto_docs(requested, fetch=True, cache_dir=directory,
                                                       expected_fields={"messages.sendMessage": ("peer",), "channels.sendMessage": ("peer",)})
            self.assertEqual(docs, {
                "messages.sendMessage": _stub_docs.MethodDocs("Message & context", {"message": "Body text", "peer": "Destination peer", "random_id": "ID of request"}),
                "channels.sendMessage": _stub_docs.MethodDocs("Send to a fixture channel", {}),
            })
            self.assertEqual([call.args[0] for call in fetch.call_args_list], [
                _stub_docs._INDEX_URL,
                "https://core.telegram.org/method/messages.sendMessage",
                "https://core.telegram.org/method/channels.sendMessage",
                "https://core.telegram.org/method/channels.fake",
            ])
            with mock.patch.object(_stub_docs, "_download", side_effect=AssertionError("offline")):
                self.assertEqual(_stub_docs.load_mtproto_docs(requested, cache_dir=directory), docs)

    def test_bulk_only_mode_never_requests_method_pages(self):
        with TemporaryDirectory() as root, mock.patch.object(_stub_docs, "_download", return_value=_INDEX) as fetch:
            directory = Path(root)
            docs = _stub_docs.load_mtproto_docs(["messages.sendMessage"], fetch_index=True, cache_dir=directory)
            self.assertEqual(docs["messages.sendMessage"].summary, "Send a & b")
            self.assertEqual(docs["messages.sendMessage"].fields, {"message": "Body text"})
            self.assertEqual(fetch.call_args.args[0], _stub_docs._INDEX_URL)
            _stub_docs.load_mtproto_docs(["messages.sendMessage"], fetch_index=True, cache_dir=directory)
            fetch.assert_called_once()

    def test_stale_cache_survives_fetch_failures(self):
        name = "messages.sendMessage"
        with TemporaryDirectory() as root:
            directory = Path(root)
            with mock.patch.object(_stub_docs, "_download", side_effect=[_INDEX, _PAGE]), mock.patch.object(_stub_docs.time, "time", return_value=10.0):
                first = _stub_docs.load_mtproto_docs([name], fetch=True, cache_dir=directory, expected_fields={name: ("peer",)})
            with mock.patch.object(_stub_docs, "_download", side_effect=OSError), mock.patch.object(_stub_docs.time, "time", return_value=1_000_000.0):
                self.assertEqual(_stub_docs.load_mtproto_docs([name], fetch=True, cache_dir=directory, expected_fields={name: ("peer",)}), first)

    def test_page_cap_and_fresh_index_reuse_with_caching_of_missing_pages(self):
        not_found = HTTPError("https://core.telegram.org", 404, "Not Found", {}, None)
        with TemporaryDirectory() as root, mock.patch.object(_stub_docs, "_MAX_PAGES", 1):
            directory = Path(root)
            names = ["messages.missing", "messages.sendMessage"]
            with mock.patch.object(_stub_docs, "_download", side_effect=[_INDEX, not_found]) as fetch:
                docs = _stub_docs.load_mtproto_docs(names, fetch=True, cache_dir=directory,
                                                           expected_fields={"messages.sendMessage": ("peer",)})
                self.assertEqual(docs["messages.sendMessage"].fields, {"message": "Body text"})
                self.assertEqual(fetch.call_count, 2)
            with mock.patch.object(_stub_docs, "_download", side_effect=[_PAGE]) as fetch:
                docs = _stub_docs.load_mtproto_docs(names, fetch=True, cache_dir=directory,
                                                           expected_fields={"messages.sendMessage": ("peer",)})
                self.assertEqual(docs["messages.sendMessage"].fields["peer"], "Destination peer")
                fetch.assert_called_once()
                self.assertEqual(fetch.call_args.args[0], "https://core.telegram.org/method/messages.sendMessage")

    def test_optional_constructor_pages_use_the_exact_namespace_and_shared_cache(self):
        constructor = _PAGE.replace("messages.sendMessage", "inputPeerUser")
        with TemporaryDirectory() as root, mock.patch.object(_stub_docs, "_download", side_effect=[_INDEX, constructor]) as fetch:
            directory = Path(root)
            methods, constructors = _stub_docs.load_tl_docs(
                ["messages.sendMessage"], ["inputPeerUser", "../ignore"], fetch=True, cache_dir=directory,
            )
            self.assertEqual(methods["messages.sendMessage"].fields, {"message": "Body text"})
            self.assertEqual(constructors["inputPeerUser"].fields["peer"], "Destination peer")
            self.assertEqual([call.args[0] for call in fetch.call_args_list], [
                _stub_docs._INDEX_URL, "https://core.telegram.org/constructor/inputPeerUser",
            ])
            with mock.patch.object(_stub_docs, "_download", side_effect=AssertionError("offline")):
                self.assertEqual(_stub_docs.load_tl_docs(["messages.sendMessage"], ["inputPeerUser"], cache_dir=directory),
                                 (methods, constructors))

    def test_damaged_cache_and_unwritable_directory_do_not_break_stubs(self):
        with TemporaryDirectory() as root:
            directory = Path(root)
            cache = _stub_docs._cache_path(directory)
            cache.write_bytes(b"{malformed")
            self.assertEqual(_stub_docs.load_mtproto_docs(["messages.sendMessage"], cache_dir=directory), {})
            with mock.patch.object(_stub_docs, "_download", side_effect=[_INDEX, _PAGE]):
                docs = _stub_docs.load_mtproto_docs(["messages.sendMessage"], fetch=True, cache_dir=cache)
            self.assertTrue(docs["messages.sendMessage"].summary)
