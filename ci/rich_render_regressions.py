import unittest

from goygram.rich import Rich, btn_html, rich_html


class RichRendering(unittest.TestCase):
    def test_text_and_markup_composition(self):
        self.assertEqual(
            Rich().text("A < B & C").b(Rich().i("x > y")).add("<u>raw</u>").build(),
            "A &lt; B &amp; C<b><i>x &gt; y</i></b><u>raw</u>",
        )

    def test_literal_blocks_and_attributes(self):
        self.assertEqual(
            Rich().pre("x < y\n    z", 'say"hi').nl().math("x & y\nz").nl().text("ok").to_html(),
            '<pre><code class="language-say&quot;hi">x &lt; y\n    z</code></pre><br>'
            '<tg-math>x &amp; y\nz</tg-math><br>ok',
        )

    def test_raw_html_retains_exact_attributes_and_literal_newlines(self):
        source = 'hi\n<div title="a > b\nc">x &amp;\ny</div>\n<PRE>1\n2</PRE>\n'
        want = 'hi<br><div title="a > b\nc">x &amp;<br>y</div><br><PRE>1\n2</PRE><br>'
        self.assertEqual(rich_html(source), {"html": want})

    def test_media_labels_and_buttons_escape_ordinary_values(self):
        self.assertEqual(
            Rich().img("https://example.test/a", "Art & more", "A < B").build(),
            '<img src="https://example.test/a"/><figcaption>Art &amp; more<cite>A &lt; B</cite></figcaption>',
        )
        self.assertEqual(
            Rich().btn_user("A & B", 'user"tag').build(),
            '<tg-button type="url" url="tg://user?id=user&quot;tag">A &amp; B</tg-button>',
        )
        self.assertEqual(btn_html({"type": "disabled", "label": "Count < 4"}),
                         '<tg-button type="disabled">Count &lt; 4</tg-button>')

    def test_heading_and_newline_count(self):
        self.assertEqual(Rich().heading("x", "top").build(), "<h1>x</h1>")
        self.assertEqual(Rich().heading("x", 99).build(), "<h6>x</h6>")
        self.assertEqual(Rich().nl(0).build(), "")
        with self.assertRaisesRegex(ValueError, "nonnegative"):
            Rich().nl(-1)
