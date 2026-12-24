import unittest

from app.formatting import clean_reply, literal, plain, split_text, to_html, words


class CleanReply(unittest.TestCase):
    def test_doubled_reply_collapses(self):
        once = "✅ Reminder set for 13:00 daily.\n✅ Memory saved: Bruno, golden retriever."
        self.assertEqual(clean_reply(once + once), "Reminder set for 13:00 daily.\nMemory saved: Bruno, golden retriever.")
        self.assertEqual(clean_reply("Added the todo.\n\nAdded the todo."), "Added the todo.")

    def test_stock_closers_and_long_dashes_go(self):
        self.assertEqual(clean_reply("Got it\u2014will ping at 4. Let me know if you need anything else!"), "Got it, will ping at 4.")
        self.assertEqual(clean_reply("Moved to Friday.\n\nAnything else?"), "Moved to Friday.")
        self.assertEqual(clean_reply("Two for today. Let me know when you're done or if anything changes!"), "Two for today.")
        self.assertEqual(clean_reply("Run `a \u2014 b` first"), "Run `a \u2014 b` first")
        for keep in ("Let me know if the build breaks.", "Two left. Want to push one to Monday?"):
            self.assertEqual(clean_reply(keep), keep)

    def test_normal_text_unchanged(self):
        for t in ("ha ha", "Added Buy milk, due tomorrow.", "", "- #1 Fix bug\n- #2 Fix bug"):
            self.assertEqual(clean_reply(t), t)


class ToHtml(unittest.TestCase):
    def test_styles(self):
        self.assertEqual(to_html("**Work** and *Home* _soon_"), "<b>Work</b> and <b>Home</b> <i>soon</i>")

    def test_identifiers_survive(self):
        for t in ("fix user_id in get_user_by_id", "app/__init__.py", "2*3*4", "* item one\n* item two",
                  "https://x.io/_next/a_b_c?q=1"):
            self.assertEqual(to_html(t), t)

    def test_code_and_escaping(self):
        self.assertEqual(to_html("`List<String> a_b*c*`"), "<code>List&lt;String&gt; a_b*c*</code>")
        self.assertEqual(to_html("```sh\nls && pwd\n```"), "<pre>ls &amp;&amp; pwd</pre>")
        self.assertEqual(to_html("a < b & c"), "a &lt; b &amp; c")

    def test_literal(self):
        title = "rename _config_ to *.py,*.js, not `a_b`, ` or __init__"
        self.assertEqual(to_html(literal(title)), title.replace("`a_b`", "<code>a_b</code>"))
        self.assertEqual(to_html(f"*{literal('_a_ to *.py,*.js')}*"), "<b>_a_ to *.py,*.js</b>")
        self.assertEqual(plain(literal(title)), title)

    def test_words(self):
        self.assertEqual(words("Buy ❤️ Milk_2, NOW!"), ["buy", "milk", "2", "now"])
        self.assertNotEqual(words("माँ"), words("मामा"))
        self.assertEqual(words("Cafe\u0301"), words("CAFÉ"))

    def test_split(self):
        parts = split_text("line\n" * 2000)
        self.assertTrue(all(len(p) <= 4000 for p in parts))
        self.assertEqual("\n".join(parts).count("line"), 2000)
