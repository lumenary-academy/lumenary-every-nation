import unittest

from helpers import fixture  # noqa: F401  (puts the package on sys.path)

from every_nation import yamlish
from every_nation.yamlish import YamlError


class ParseTests(unittest.TestCase):
    def test_lesson_frontmatter(self):
        text = """slug: collections
topic: math.found.collections
title: Collections
subtitle: Sorting, belonging, and the surprising empty box — the very first ideas of sets.
minutes: 20
order: 1001
objectives:
  - Sort objects into collections using a rule
  - Say whether something belongs
narrators: [chloe, margaret, gideon]
compute: [collections_sorting]
labels: []
translation:
  status: machine-draft
  sourceHash: d6fb718cfdb2
  translatedAt: "2026-10-28"
  reviewers: []"""
        d = yamlish.loads(text)
        self.assertEqual(d["title"], "Collections")
        self.assertEqual(d["minutes"], 20)
        self.assertEqual(d["objectives"], ["Sort objects into collections using a rule", "Say whether something belongs"])
        self.assertEqual(d["narrators"], ["chloe", "margaret", "gideon"])
        self.assertEqual(d["labels"], [])
        self.assertEqual(d["translation"], {"status": "machine-draft", "sourceHash": "d6fb718cfdb2", "translatedAt": "2026-10-28", "reviewers": []})

    def test_references_list_of_maps(self):
        text = """title: Hash tables
references:
  - title: "CPython: notes on dictionaries"
    url: https://github.com/python/cpython/blob/main/Objects/dictnotes.txt
    note: How dictionaries are used in practice.
  - title: Universal classes of hash functions
    author: J. Lawrence Carter and Mark N. Wegman
    year: 1979
"""
        d = yamlish.loads(text)
        self.assertEqual(len(d["references"]), 2)
        self.assertEqual(d["references"][0]["title"], "CPython: notes on dictionaries")
        self.assertEqual(d["references"][0]["url"], "https://github.com/python/cpython/blob/main/Objects/dictnotes.txt")
        self.assertEqual(d["references"][1]["year"], 1979)

    def test_quoting_and_comments(self):
        d = yamlish.loads("a: 'it''s $j : V \\to M$'\nb: \"tab\\there \\u00e9\"\nc: plain # a comment\nd: x#not-a-comment\ne: ~\nf: true\ng: 1.5")
        self.assertEqual(d["a"], "it's $j : V \\to M$")
        self.assertEqual(d["b"], "tab\there é")
        self.assertEqual(d["c"], "plain")
        self.assertEqual(d["d"], "x#not-a-comment")
        self.assertIsNone(d["e"])
        self.assertIs(d["f"], True)
        self.assertEqual(d["g"], 1.5)

    def test_flow_mapping(self):
        d = yamlish.loads("from: { lesson: symmetry, label: trails }")
        self.assertEqual(d["from"], {"lesson": "symmetry", "label": "trails"})

    def test_unsupported_constructs_raise(self):
        for bad in ("a: |\n  block", "a: &x 1", "a: [1, 2", "a: b: c", "a: 1\na: 2", "\ta: 1", 'a: "unterminated'):
            with self.assertRaises(YamlError, msg=bad):
                yamlish.loads(bad)


class ScalarTests(unittest.TestCase):
    def test_round_trip(self):
        for value in ["Colecciones", "a: b", "- dash", "123", "true", "null", "2026-10-28", "x #y", " lead", "trail ", "It's", "{x}", "with \"quotes\"", "日本語", "", "1e5", "0x1F", "Ages 5–8"]:
            text = f"k: {yamlish.scalar(value)}"
            self.assertEqual(yamlish.loads(text)["k"], value, text)

    def test_plain_when_safe(self):
        self.assertEqual(yamlish.scalar("Colecciones"), "Colecciones")
        self.assertEqual(yamlish.scalar("a: b"), '"a: b"')
        self.assertEqual(yamlish.scalar("123"), '"123"')


class RewriterTests(unittest.TestCase):
    def test_replaces_values_in_place(self):
        text = "slug: demo\ntitle: Sets  # note\nobjectives:\n  - One\n  - Two\nnarrators: [chloe]\nshort: [A, B]"
        root = yamlish.parse(text)
        items = dict(root.value)
        rw = yamlish.Rewriter(text)
        rw.set_scalar(items["title"], "Conjuntos: una idea")
        rw.set_scalar(items["objectives"].value[1], "Dos")
        rw.set_flow_seq(items["short"], ["Á", "B, c"])
        out = rw.apply()
        self.assertEqual(
            yamlish.loads(out),
            {"slug": "demo", "title": "Conjuntos: una idea", "objectives": ["One", "Dos"], "narrators": ["chloe"], "short": ["Á", "B, c"]},
        )
        self.assertIn("slug: demo\n", out)
        self.assertIn("narrators: [chloe]", out)


if __name__ == "__main__":
    unittest.main()
