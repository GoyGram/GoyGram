import unittest

from goygram.sugar import html_to_entities, md_to_entities, parse_entities_html, split_html_text


class FormattingRegressions(unittest.TestCase):
    def test_quoted_angle_is_not_end_of_tag_and_utf16_offsets_are_correct(self):
        text, entities = html_to_entities('🙂<a HREF="tg://resolve?domain=demo&note=a>b">x</a>')
        self.assertEqual(text, "🙂x")
        self.assertEqual(entities, [{"_": "messageEntityTextUrl", "url": "tg://resolve?domain=demo&note=a>b", "offset": 2, "length": 1}])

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

    def test_split_does_not_emit_an_empty_custom_emoji_span(self):
        source = "x" * 255 + '<tg-emoji emoji-id="987">🙂</tg-emoji>'
        self.assertEqual(split_html_text(source, 256), ["x" * 255, '<tg-emoji emoji-id="987">🙂</tg-emoji>'])

    def test_render_mtproto_entities_and_ignore_broken_boundaries(self):
        self.assertEqual(parse_entities_html("🙂ok", [
            {"_":"messageEntityBold","offset":2,"length":2},
            {"type":"italic","offset":1,"length":1},
        ]), "🙂<b>ok</b>")
        self.assertEqual(parse_entities_html("🙂", [
            {"_":"messageEntityCustomEmoji","offset":0,"length":2,"document_id":111},
        ]), '<tg-emoji emoji-id="111">🙂</tg-emoji>')
