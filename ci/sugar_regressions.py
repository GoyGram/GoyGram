import asyncio
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, patch

from goygram._client_media import ClientMedia
from goygram.sugar import b64d, chunk_text, html, html_to_entities, human_duration, md_to_entities, media_duration, parse_entities_html, progress_bar


class SugarTests(unittest.TestCase):
    def test_chunk_text_preserves_whitespace_and_legacy_tail_signature(self):
        for size in (1, 2, 3, 8):
            for source in ("  a b\n\n c \t ✅  ", " \n \t ", "words words\n"):
                with self.subTest(size=size, source=source):
                    chunks = chunk_text(source, size, tail="unused legacy value")
                    self.assertEqual("".join(chunks), source)
                    self.assertTrue(all(0 < len(chunk) <= size for chunk in chunks))
        self.assertEqual(chunk_text("", 2), [])

    def test_render_links_preserves_text_and_escapes_attributes(self):
        self.assertEqual(html.link("label", 'https://example.org/?a="x"&b=2'),
                         '<a href="https://example.org/?a=&quot;x&quot;&amp;b=2">label</a>')
        self.assertEqual(html.link("label", "urn:example:label"), "label")
        self.assertEqual(parse_entities_html("link", [{"type": "text_link", "url": "urn:example:label", "offset": 0, "length": 4}]), "link")
        self.assertEqual(parse_entities_html("urn:example", [{"type": "url", "offset": 0, "length": 11}]), "urn:example")

    def test_native_fallback_and_markdown_apply_same_explicit_scheme_policy(self):
        markup = '<a href="urn:example:label">label</a><a href="https://example.org">example</a>'
        expected = ("labelexample", [{"_": "messageEntityTextUrl", "url": "https://example.org", "offset": 5, "length": 7}])
        self.assertEqual(html_to_entities(markup), expected)
        with patch("goygram.sugar._native_html_parser", return_value=None):
            self.assertEqual(html_to_entities(markup), expected)
        self.assertEqual(md_to_entities("[label](urn:example:label)[example](https://example.org)"), expected)

    def test_misc_helpers_handle_edge_inputs(self):
        self.assertEqual(progress_bar(-5, 10, 4), "[    ]")
        self.assertEqual(progress_bar(100, 10, 4), "[####]")
        self.assertEqual(progress_bar(1, 0, 4), "[    ]")
        self.assertEqual(progress_bar(1, 3, -4), "[]")
        self.assertEqual(progress_bar(10 ** 400, 10 ** 401, 10), "[#         ]")
        self.assertEqual(human_duration(-65), "-1m 5s")
        self.assertEqual(human_duration(-90000), "-1d 1h")
        self.assertEqual(human_duration(float("inf")), "?")
        self.assertEqual(b64d(" aG Vs\nbG8 "), b"hello")
        self.assertEqual(b64d("aGVsbG8="), b"hello")
        with self.assertRaises(ValueError):
            b64d("a")

    def test_html_helpers_compose_markup_and_escape_text_and_attributes(self):
        self.assertEqual(html.b(html.i("<hello> & bye")), "<b><i>&lt;hello&gt; &amp; bye</i></b>")
        self.assertEqual(html.b(html.text("<x>")), "<b>&lt;x&gt;</b>")
        self.assertEqual(html.code("<x> & y"), "<code>&lt;x&gt; &amp; y</code>")
        self.assertEqual(html.b(html.raw("<i>trusted</i>")), "<b><i>trusted</i></b>")
        self.assertEqual(html.b(parse_entities_html("<x>", [])), "<b>&lt;x&gt;</b>")
        self.assertEqual(html.b(html.join("x < y", html.i("go"))), "<b>x &lt; y <i>go</i></b>")
        self.assertEqual(html.pre("x", 'f"o&o'), '<pre><code class="language-f&quot;o&amp;o">x</code></pre>')
        self.assertEqual(html.emoji('12"3'), '<tg-emoji emoji-id="12&quot;3">❤</tg-emoji>')
        self.assertEqual(html.quote(html.i("line")), "<blockquote><i>line</i></blockquote>")
        self.assertEqual(html.quote("line", expandable=True), "<blockquote expandable>line</blockquote>")
        self.assertNotIn("collapsed", html_to_entities(html.quote("line"))[1][0])
        self.assertTrue(html_to_entities(html.quote("line", expandable=True))[1][0]["collapsed"])

    def test_crossing_entities_keep_both_styles_and_utf16_boundaries(self):
        markup = parse_entities_html("🙂abcd", [
            {"type": "bold", "offset": 0, "length": 4},
            {"type": "italic", "offset": 3, "length": 3},
        ])
        self.assertEqual(markup, "<b>🙂a<i>b</i></b><i>cd</i>")
        self.assertEqual(html_to_entities(markup)[0], "🙂abcd")

    def test_crossing_text_links_keep_original_address_and_never_nest_anchors(self):
        markup = parse_entities_html("abcdefgh", [
            {"type": "text_link", "url": "https://example.org/one", "offset": 0, "length": 5},
            {"type": "text_link", "url": "https://example.org/two", "offset": 3, "length": 5},
        ])
        self.assertEqual(markup, '<a href="https://example.org/one">abcde</a><a href="https://example.org/two">fgh</a>')

    def test_media_probe_uses_absolute_existing_local_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "-sample.mp4"
            path.touch()
            with (patch("shutil.which", return_value="/bin/ffprobe"),
                  patch("subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="3.2")) as run,
                  patch("goygram.sugar.importlib.import_module", side_effect=ImportError("no optional metadata reader"))):
                self.assertIsNone(media_duration(str(path.parent / "missing.mp4")))
                run.assert_not_called()
                self.assertEqual(media_duration(str(path)), 3)
            args = run.call_args.args[0]
            self.assertEqual(args[0], "/bin/ffprobe")
            self.assertEqual(args[args.index("-protocol_whitelist") + 1], "file")
            self.assertEqual(args[args.index("-i") + 1], str(path.resolve()))


class MediaProbeDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_mtproto_video_duration_is_probed_off_loop(self):
        class Sender(ClientMedia):
            mt = SimpleNamespace(resolve_peer=AsyncMock(return_value={}), upload_file=AsyncMock(
                return_value={"id": 1, "parts": 1, "name": "sample.mp4"}))
            mt_req = AsyncMock(return_value={})

            def via(self, chat_id, via=None):
                return "mtproto"

            def raw_chat(self, chat_id):
                return chat_id

        sender = Sender()
        running = asyncio.get_running_loop()
        loop_thread = threading.get_ident()
        called = asyncio.Event()
        threads = []

        def probe(path):
            threads.append(threading.get_ident())
            running.call_soon_threadsafe(called.set)
            return 7

        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / "sample.mp4"
            p.touch()
            with patch("goygram.sugar.media_duration", probe):
                await sender.send_video(1, p)
        await asyncio.wait_for(called.wait(), 1)
        self.assertNotEqual(threads, [loop_thread])
        attrs = sender.mt_req.call_args.kwargs["media"]["attributes"]
        self.assertEqual(attrs[-1]["duration"], 7)


class SugarCompatibilityTests(unittest.TestCase):
    def test_facade_keeps_public_helpers_and_native_parser_override(self):
        from goygram import sugar
        from goygram._sugar_formatting import human_size
        from goygram._sugar_html import html, parse_entities_html
        from goygram._sugar_markdown import md_escape
        from goygram._sugar_media_probe import media_duration

        for helper in (human_size, parse_entities_html, md_escape, media_duration):
            self.assertIs(getattr(sugar, helper.__name__), helper)
        self.assertIs(sugar.html, html)
        self.assertTrue(all(hasattr(sugar, name) for name in sugar.__all__))

        marker = ("native sentinel", [])
        with patch("goygram.sugar._native_html_parser", return_value=lambda *args: marker):
            self.assertIs(sugar.html_to_entities("<b>hello</b>"), marker)
