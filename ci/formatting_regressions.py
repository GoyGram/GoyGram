import unittest

from goygram.sugar import html_to_entities, md_to_entities, parse_entities_html, split_html_text


class FormattingRegressions(unittest.TestCase):
    def test_quoted_angle_is_not_end_of_tag_and_utf16_offsets_are_correct(self):
        text, entities = html_to_entities('🙂<a HREF="tg://resolve?domain=demo&note=a>b">x</a>')
        self.assertEqual(text, "🙂x")
        self.assertEqual(entities, [{"_": "messageEntityTextUrl", "url": "tg://resolve?domain=demo&note=a>b", "offset": 2, "length": 1}])

    def test_native_parser_handles_references_duplicate_attrs_and_utf16(self):
        from html.entities import html5
        from goygram import ext

        source = "🐍<a href='discard' HREF='u?a=&#x80;&amp;b=&NotEqualTilde;'>🧪&#x1F514; </a><br><b>&#xD800;</b>"
        expected = ("🐍🧪🔔 \n�", [
            {"_": "messageEntityTextUrl", "url": "u?a=€&b=≂̸", "offset": 2, "length": 4},
            {"_": "messageEntityBold", "offset": 8, "length": 1},
        ])
        self.assertEqual(ext.html_parse_entities(source, html5), expected)
        self.assertEqual(html_to_entities(source), expected)

    def test_native_parser_handles_unicode_attribute_grammar(self):
        from html.entities import html5
        from goygram import ext

        source = '<b\u00a0name="actual">🧪</b>'
        expected = ("🧪", [{"_": "messageEntityBold", "offset": 0, "length": 2}])
        self.assertEqual(ext.html_parse_entities(source, html5), expected)
        self.assertEqual(html_to_entities(source), expected)

    def test_short_unicode_link_has_decoded_url_and_utf16_length(self):
        self.assertEqual(
            html_to_entities('<a href="https://example.org/?ok=1&amp;sort=2">Résumé 🔔</a>'),
            ("Résumé 🔔", [{
                "_": "messageEntityTextUrl", "url": "https://example.org/?ok=1&sort=2", "offset": 0, "length": 9,
            }]),
        )

    def test_duplicate_link_attribute_uses_last_and_does_not_decode_bare_ampersands(self):
        self.assertEqual(
            html_to_entities('🐍<a HREF="https://first.example" href="https://x.example/?x=a>b&notit;=1&next=2">🧑‍🍳 café </A>'),
            ("🐍🧑‍🍳 café ", [{
                "_": "messageEntityTextUrl", "url": "https://x.example/?x=a>b¬it;=1&next=2", "offset": 2, "length": 10,
            }]),
        )

    def test_unpaired_surrogate_and_html_entities_preserve_utf16_offsets(self):
        self.assertEqual(
            html_to_entities("\ud800&#x1f514;<a href='u'>&#x10400;é</a>"),
            ("\ud800🔔𐐀é", [{"_": "messageEntityTextUrl", "url": "u", "offset": 3, "length": 3}]),
        )

    def test_tag_lexer_keeps_quoted_angles_and_unicode_tag_grammar(self):
        self.assertEqual(
            html_to_entities('<a href="x<y" title="a>b">🔔</a><b\u00a0foo>é🙂</b>'),
            ("🔔é🙂", [
                {"_": "messageEntityTextUrl", "url": "x<y", "offset": 0, "length": 2},
                {"_": "messageEntityBold", "offset": 2, "length": 3},
            ]),
        )
        self.assertEqual(html_to_entities("A<x９>😃</x９>B"), ("A😃B", []))
        self.assertEqual(
            html_to_entities('unclosed: <a href="broken <b>ok</b>'),
            ('unclosed: <a href="broken ok', [{"_": "messageEntityBold", "offset": 26, "length": 2}]),
        )

    def test_plain_text_and_unclosed_quoted_tag_keep_existing_behavior(self):
        self.assertEqual(html_to_entities("a &lt; b &amp; 🔔"), ("a < b & 🔔", []))
        self.assertEqual(html_to_entities('<a href="x>y>🔔 &amp;'), ('<a href="x>y>🔔 &', []))

    def test_blank_invalid_ids_do_not_abort_formatting(self):
        text, entities = html_to_entities('<tg-emoji emoji-id="oops">🙂</tg-emoji><a href="tg://user?id=no">user</a><b>x</b>')
        self.assertEqual(text, "🙂userx")
        self.assertEqual(entities, [{"_": "messageEntityBold", "offset": 6, "length": 1}])
        self.assertEqual(md_to_entities("[user](tg://user?id=no)"), ("user", []))

    def test_expandable_quote_and_pretag_language(self):
        text, entities = html_to_entities('<blockquote expandable><b>Hi</b></blockquote><pre><code class="language-py">x</code></pre>')
        self.assertEqual(text, "Hix")
        self.assertIn({"_":"messageEntityBlockquote","offset":0,"length":2,"collapsed":True}, entities)
        self.assertIn({"_":"messageEntityPre","offset":2,"length":1,"language":"py"}, entities)

    def test_skip_blank_entities_and_do_not_include_trailing_whitespace(self):
        text, entities = html_to_entities("<b></b><i>hi \n</i><u> </u>")
        self.assertEqual(text, "hi \n ")
        self.assertEqual(entities, [{"_":"messageEntityItalic","offset":0,"length":2}])

    def test_split_preserves_literal_lt_and_counts_breaks(self):
        source = "<B>" + "x" * 255 + "<br>" + "y < 3</b>"
        parts = split_html_text(source, 256)
        decoded = [html_to_entities(x)[0] for x in parts]
        self.assertEqual("".join(decoded), "x" * 255 + "\ny < 3")
        self.assertTrue(all(len(x.encode("utf-16-le")) // 2 <= 256 for x in decoded))
        self.assertEqual(len(parts), 2)

    def test_split_repairs_mismatched_nested_closing_tags(self):
        source = "<b>first<i>" + "x" * 255 + "</b>tail</i>"
        parts = split_html_text(source, 256)
        self.assertEqual(parts, [
            "<b>first<i>" + "x" * 251 + "</i></b>",
            "<b><i>xxxx</i></b>tail",
        ])
        self.assertEqual("".join(html_to_entities(p)[0] for p in parts), "first" + "x" * 255 + "tail")

    def test_markdown_only_pairs_real_unescaped_delimiters(self):
        text, entities = md_to_entities(r"*plain\* and _word_")
        self.assertEqual(text, "*plain* and word")
        self.assertEqual(entities, [{"_": "messageEntityItalic", "offset": 12, "length": 4}])
        self.assertEqual(md_to_entities(r"`code\`"), ("`code`", []))

    def test_markdown_balances_parentheses_and_escaped_brackets(self):
        text, entities = md_to_entities(r"🙂 [la\]bel](https://example.org/a(b(c))d\(e\)) tail")
        self.assertEqual(text, "🙂 la]bel tail")
        self.assertEqual(entities, [{
            "_": "messageEntityTextUrl", "url": "https://example.org/a(b(c))d(e)",
            "offset": 3, "length": 6,
        }])

    def test_split_does_not_emit_an_empty_custom_emoji_span(self):
        source = "x" * 255 + '<tg-emoji emoji-id="987">🙂</tg-emoji>'
        self.assertEqual(split_html_text(source, 256), ["x" * 255, '<tg-emoji emoji-id="987">🙂</tg-emoji>'])

    def test_render_ascii_nested_and_crossing_entities(self):
        text = "a<&>bc"
        entities = [
            {"type": "bold", "offset": 0, "length": 5},
            {"type": "italic", "offset": 1, "length": 3},
            {"type": "strikethrough", "offset": 4, "length": 2},
            {"type": "code", "offset": -1, "length": 3},
        ]
        self.assertEqual(parse_entities_html(text, entities), "<b>a<i>&lt;&amp;&gt;</i><s>b</s></b><s>c</s>")

    def test_dense_unicode_offsets_match_utf16_for_html_and_markdown(self):
        expected = [
            {"_": "messageEntityBold", "offset": 0, "length": 4},
            {"_": "messageEntityItalic", "offset": 4, "length": 2},
            {"_": "messageEntityCode", "offset": 6, "length": 3},
        ]
        for parse, source in (
            (html_to_entities, "<b>👋🏻</b><em>🌍</em><code>é🙂</code>"),
            (md_to_entities, "*👋🏻*_🌍_`é🙂`"),
        ):
            with self.subTest(parse=parse):
                self.assertEqual(parse(source), ("👋🏻🌍é🙂", expected))

    def test_dense_markup_with_unpaired_surrogate_keeps_offsets(self):
        self.assertEqual(
            html_to_entities("<b>👋🏻</b><i>\ud800🌍</i><code>é🙂</code>"),
            ("👋🏻\ud800🌍é🙂", [
                {"_": "messageEntityBold", "offset": 0, "length": 4},
                {"_": "messageEntityItalic", "offset": 4, "length": 3},
                {"_": "messageEntityCode", "offset": 7, "length": 3},
            ]),
        )

    def test_sparse_astral_offsets_across_multiple_entities(self):
        text, entities = html_to_entities("X" * 60 + "<b>🙂 x</b><i>Y</i>" + "Z" * 60 + "<code>x🙂</code>")
        self.assertEqual(text, "X" * 60 + "🙂 xY" + "Z" * 60 + "x🙂")
        self.assertEqual(entities, [
            {"_": "messageEntityBold", "offset": 60, "length": 4},
            {"_": "messageEntityItalic", "offset": 64, "length": 1},
            {"_": "messageEntityCode", "offset": 125, "length": 3},
        ])

    def test_render_mtproto_entities_and_ignore_broken_boundaries(self):
        self.assertEqual(parse_entities_html("🙂ok", [
            {"_":"messageEntityBold","offset":2,"length":2},
            {"type":"italic","offset":1,"length":1},
        ]), "🙂<b>ok</b>")
        self.assertEqual(parse_entities_html("🙂", [
            {"_":"messageEntityCustomEmoji","offset":0,"length":2,"document_id":111},
        ]), '<tg-emoji emoji-id="111">🙂</tg-emoji>')
