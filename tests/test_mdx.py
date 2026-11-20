import unittest

from helpers import fixture

from every_nation import mdx


class FrontmatterTests(unittest.TestCase):
    def test_split_like_gray_matter(self):
        s = mdx.split_frontmatter("---\ntitle: A\n---\n\n<Section>\n")
        self.assertEqual(s.frontmatter, "title: A")
        self.assertEqual(s.body, "\n<Section>\n")
        self.assertEqual(s.join(), "---\ntitle: A\n---\n\n<Section>\n")

    def test_no_frontmatter(self):
        s = mdx.split_frontmatter("Hello")
        self.assertIsNone(s.frontmatter)
        self.assertEqual(s.body, "Hello")

    def test_bom_and_crlf_after_close(self):
        s = mdx.split_frontmatter("﻿---\na: 1\n---\r\nBody")
        self.assertEqual(s.body, "Body")

    def test_body_hash_ignores_frontmatter(self):
        a = "---\ntitle: A\n---\n\nSame body\n"
        b = "---\ntitle: B\ntranslation:\n  status: machine-draft\n---\n\nSame body\n"
        self.assertEqual(mdx.body_hash(a), mdx.body_hash(b))
        self.assertEqual(len(mdx.body_hash(a)), 12)


class TokenizeTests(unittest.TestCase):
    def kinds(self, text):
        return [(t.kind, t.text) for t in mdx.tokenize(text)]

    def test_maths_code_and_tags(self):
        toks = self.kinds('Use `a<b` and $a<b$ here.\n\n<Section id="x" title="T">\n')
        self.assertIn(("code", "`a<b`"), toks)
        self.assertIn(("math", "$a<b$"), toks)
        self.assertEqual([t for t in toks if t[0] == "tag"], [("tag", '<Section id="x" title="T">')])

    def test_escaped_dollar_is_text(self):
        toks = self.kinds("It costs \\$40 and $x$ more.")
        self.assertEqual([t for t in toks if t[0] == "math"], [("math", "$x$")])

    def test_display_maths_across_lines(self):
        toks = self.kinds("$$\na + b\n$$\n")
        self.assertEqual(toks[0], ("dmath", "$$\na + b\n$$"))

    def test_fence_is_opaque(self):
        body = "Text\n\n```python\nx = {1: '<Section>'}  # $not maths$\n```\n\nAfter"
        toks = self.kinds(body)
        self.assertEqual([k for k, _ in toks], ["text", "fence", "text"])

    def test_tag_attributes(self):
        t = mdx.tokenize('<Viewpoint lens="geometry" title="Slopes" data={[{ a: ">" }]} showTiling />')[0].tag
        self.assertEqual(t.name, "Viewpoint")
        self.assertTrue(t.selfclosing)
        self.assertEqual([(a.name, a.kind) for a in t.attrs], [("lens", "string"), ("title", "string"), ("data", "expr"), ("showTiling", "bool")])

    def test_unescaped_brace_is_an_expression(self):
        toks = self.kinds("a { b")
        self.assertIn(("expr", "{"), toks)

    def test_bad_tag_detected(self):
        toks = self.kinds("if x <y then")
        self.assertIn("badtag", [k for k, _ in toks])

    def test_layout(self):
        tags = [t.tag for t in mdx.tokenize("<Section>\n\nText\n\n</Section>\n") if t.tag]
        self.assertTrue(tags[0].own_line and tags[0].blank_after)
        self.assertTrue(tags[1].own_line and tags[1].blank_before)


class ChunkTests(unittest.TestCase):
    def test_chunks_concatenate_to_body(self):
        body = mdx.split_frontmatter(fixture("content/math/lessons/demo/en.mdx")).body
        for words in (5, 50, 100000):
            chunks = mdx.chunk_body(body, words)
            self.assertEqual("".join(chunks), body)
        self.assertEqual(len(mdx.chunk_body(body, 5)), 3)
        self.assertEqual(len(mdx.chunk_body(body, 100000)), 1)

    def test_urls(self):
        self.assertEqual(
            mdx.urls_in("See [a](https://a.org/x) and https://b.org/y. Also <https://c.org> is an autolink token."),
            ["https://a.org/x", "https://b.org/y"],
        )


if __name__ == "__main__":
    unittest.main()
