import json
import unittest

from helpers import fixture

from every_nation import validate

EN = fixture("content/math/lessons/demo/en.mdx")
EXPECTED = {"status": "machine-draft", "sourceHash": "dd87ba088de8", "translatedAt": "2026-11-19", "reviewers": []}

# A hand-made Spanish translation of the fixture lesson that should pass.
ES = """---
slug: demo
topic: math.found.demo
title: Los conjuntos y sus miembros
subtitle: "Qué significa pertenecer: el conjunto vacío, y por qué el orden no importa."
level: k2
ages: De 5 a 8 años
minutes: 20
order: 1
objectives:
  - Decir si algo es miembro de un conjunto
  - Reconocer el conjunto vacío $\\varnothing$
narrators: [chloe, gideon]
lean:
  - Lumenary.Demo.nothing_in_empty
compute: []
trails: []
labels: [ai-drafted]
translation:
  status: machine-draft
  source: en
  sourceHash: "dd87ba088de8"
  translatedAt: "2026-11-19"
  reviewers: []
---

<Section id="motivation" kind="motivation" title="Una caja de fruta">

Amara tiene una caja con un plátano y un limón. El **conjunto** de cosas de la caja es $\\{\\text{banana}, \\text{lemon}\\}$, y tiene $2$ miembros.

<Narrator who="chloe">

¿Por qué no importa el orden? Porque a un conjunto solo le importa *qué* cosas hay en él.

</Narrator>

</Section>

<Section id="ideas" kind="definitions" title="Grandes ideas">

<Definition term="conjunto vacío">

El **conjunto vacío** no tiene ningún miembro. Lo escribimos $\\varnothing$, y para todo $x$ tenemos $x \\notin \\varnothing$.

</Definition>

Más información en [Wikipedia](https://en.wikipedia.org/wiki/Empty_set). En Python, `set()` es el conjunto vacío:

```python
empty = set()
print(len(empty))  # prints 0
```

<Lean decl="Lumenary.Demo.nothing_in_empty" />

$$
|A \\cup B| = |A| + |B| - |A \\cap B|
$$

</Section>

<Section id="exercises" kind="exercises" title="Te toca a ti">

Tómate tu tiempo y pide una pista cuando quieras.

<Exercises />

</Section>
"""


def check(target, source=EN, kind="math-lesson", expected=EXPECTED):
    return validate.validate_mdx_file(source, target, kind, expected)


class LessonTests(unittest.TestCase):
    def test_good_translation_passes(self):
        r = check(ES)
        self.assertEqual(r.errors, [])
        self.assertEqual(r.warnings, [])

    def assertFails(self, target, fragment):
        r = check(target)
        self.assertFalse(r.ok, f"expected an error mentioning {fragment!r}")
        self.assertTrue(any(fragment in e for e in r.errors), r.errors)

    def test_changed_maths(self):
        self.assertFails(ES.replace("$x \\notin \\varnothing$", "$x \\in \\varnothing$"), "maths changed")

    def test_dropped_maths(self):
        self.assertFails(ES.replace("y tiene $2$ miembros", "y tiene dos miembros"), "maths changed")

    def test_translated_text_inside_maths_is_a_warning(self):
        r = check(ES.replace("\\text{banana}, \\text{lemon}", "\\text{plátano}, \\text{limón}"))
        self.assertTrue(r.ok, r.errors)
        self.assertTrue(any("\\text" in w for w in r.warnings))

    def test_changed_code_block(self):
        self.assertFails(ES.replace("# prints 0", "# imprime 0"), "fenced code block changed")

    def test_dropped_component(self):
        self.assertFails(ES.replace('<Lean decl="Lumenary.Demo.nothing_in_empty" />\n\n', ""), "structure differs")

    def test_renamed_component(self):
        self.assertFails(ES.replace('<Narrator who="chloe">', '<Narradora who="chloe">'), "structure differs")

    def test_translated_identifier_attribute(self):
        self.assertFails(ES.replace('<Section id="ideas"', '<Section id="ideas-es"'), "attribute id must not change")
        self.assertFails(ES.replace('who="chloe"', 'who="cloe"'), "attribute who must not change")

    def test_translatable_attribute_must_not_be_empty(self):
        self.assertFails(ES.replace('title="Grandes ideas"', 'title=""'), "is empty")

    def test_unescaped_brace(self):
        self.assertFails(ES.replace("Tómate tu tiempo", "Tómate {tu} tiempo"), "JSX expression")
        self.assertFails(ES.replace("Tómate tu tiempo", "Tómate { tu tiempo"), "JSX expression")

    def test_stray_less_than(self):
        self.assertFails(ES.replace("Tómate tu tiempo", "Tómate <tu tiempo"), "&lt;")

    def test_changed_link_url(self):
        self.assertFails(ES.replace("https://en.wikipedia.org/wiki/Empty_set", "https://es.wikipedia.org/wiki/Conjunto_vac%C3%ADo"), "link URLs changed")

    def test_dropped_inline_code(self):
        self.assertFails(ES.replace("`set()` es", "set() es"), "inline code")

    def test_blank_line_after_opening_tag(self):
        self.assertFails(ES.replace('<Narrator who="chloe">\n\n', '<Narrator who="chloe">\n'), "blank line after")

    def test_tag_moved_inline(self):
        self.assertFails(ES.replace('\n\n<Exercises />', " <Exercises />"), "line of its own")

    def test_frontmatter_identifier_changed(self):
        self.assertFails(ES.replace("slug: demo", "slug: demostracion"), "frontmatter slug")
        self.assertFails(ES.replace("narrators: [chloe, gideon]", "narrators: [gideon, chloe]"), "frontmatter narrators")
        self.assertFails(ES.replace("minutes: 20", "minutes: 25"), "frontmatter minutes")

    def test_frontmatter_key_added_or_removed(self):
        self.assertFails(ES.replace("order: 1\n", ""), "keys changed")
        self.assertFails(ES.replace("order: 1\n", "order: 1\nextra: x\n"), "keys changed")

    def test_frontmatter_objective_maths(self):
        self.assertFails(ES.replace("vacío $\\varnothing$", "vacío"), "frontmatter objectives.1")

    def test_frontmatter_objectives_count(self):
        self.assertFails(ES.replace("  - Decir si algo es miembro de un conjunto\n", ""), "list length")

    def test_translation_block(self):
        self.assertFails(ES.replace("status: machine-draft", "status: math-reviewed"), "translation.status must be 'machine-draft'")
        self.assertFails(ES.replace('sourceHash: "dd87ba088de8"', 'sourceHash: "000000000000"'), "translation.sourceHash")
        self.assertFails(ES.replace("  reviewers: []", "  reviewers: [someone]"), "translation.reviewers")
        self.assertFails(ES.replace('translatedAt: "2026-11-19"', "translatedAt: 2026-11-19x"), "translatedAt")
        no_block = ES.replace('translation:\n  status: machine-draft\n  source: en\n  sourceHash: "dd87ba088de8"\n  translatedAt: "2026-11-19"\n  reviewers: []\n', "")
        self.assertFails(no_block, "translation block is missing")

    def test_invalid_yaml(self):
        self.assertFails(ES.replace("title: Los conjuntos y sus miembros", "title: Los conjuntos: y sus miembros"), "not valid YAML")

    def test_untranslated_paragraphs_warn(self):
        en_para = "Amara has a box with a banana and a lemon. The **set** of things in the box is $\\{\\text{banana}, \\text{lemon}\\}$, and it has $2$ members."
        es_para = "Amara tiene una caja con un plátano y un limón. El **conjunto** de cosas de la caja es $\\{\\text{banana}, \\text{lemon}\\}$, y tiene $2$ miembros."
        r = check(ES.replace(es_para, en_para))
        self.assertTrue(r.ok, r.errors)
        self.assertTrue(any("untranslated" in w for w in r.warnings))

    def test_maths_order_change_is_only_a_warning(self):
        target = validate.validate_body("If $a$ divides $b$, then $b$ is a multiple of $a$.\n", "Si $b$ es múltiplo de $a$, entonces $a$ divide a $b$.\n")
        self.assertTrue(target.ok)
        self.assertTrue(any("order" in w for w in target.warnings))

    def test_course_lesson_reference_notes_translatable(self):
        en = fixture("content/cs/lessons/hello/lesson.mdx")
        es = en.replace("note: The official introduction to Python.", "note: La introducción oficial a Python.")
        es = es.replace("title: Hello, world", "title: Hola, mundo")
        es = es.replace("---\n\n<Section", 'translation:\n  status: machine-draft\n  source: en\n  sourceHash: "dd87ba088de8"\n  translatedAt: "2026-11-19"\n  reviewers: []\n---\n\n<Section', 1)
        self.assertEqual(check(es, en, "course-lesson").errors, [])
        bad = es.replace('title: "The Python Tutorial"', 'title: "El tutorial de Python"')
        self.assertFalse(check(bad, en, "course-lesson").ok)
        bad = es.replace("url: https://docs.python.org/3/tutorial/", "url: https://docs.python.org/es/3/tutorial/")
        self.assertFalse(check(bad, en, "course-lesson").ok)


EX_EN = fixture("content/math/lessons/demo/exercises.json")


def overlay():
    return {
        "demo-member": {
            "prompt": "¿Cuál es **miembro** de $\\{\\text{banana}, \\text{lemon}\\}$?",
            "options": [
                {"id": "a", "label": "el plátano", "feedback": "Sí, el plátano está en el conjunto."},
                {"id": "b", "label": "la manzana", "feedback": "Mira otra vez: ¿hay una manzana?"},
            ],
            "hints": ["Lee la lista de miembros uno por uno."],
            "solution": "Solo aparece el plátano, así que es el miembro.",
        },
        "demo-count": {
            "prompt": "¿Cuántos miembros tiene $\\varnothing$?",
            "feedback": [{"match": "1", "message": "El conjunto es una cosa, pero ¿cuántas hay dentro?"}],
            "hints": ["¿Hay algo dentro?", "Cuando no hay nada que contar, el número es cero."],
            "solution": "No hay nada dentro, así que el conjunto vacío tiene **0** miembros.",
        },
        "demo-code": {
            "prompt": "Escribe una función `size(s)` que devuelva cuántos miembros tiene el conjunto `s`.",
            "hints": ["Python tiene una función integrada para esto."],
            "solution": "Usa `len`: `return len(s)`.",
        },
    }


def check_ex(o):
    return validate.validate_exercises(EX_EN, json.dumps(o, ensure_ascii=False))


class ExerciseTests(unittest.TestCase):
    def test_good_overlay_passes(self):
        r = check_ex(overlay())
        self.assertEqual(r.errors, [])

    def assertFails(self, o, fragment):
        r = check_ex(o)
        self.assertTrue(any(fragment in e for e in r.errors), r.errors)

    def test_full_copy_format_rejected(self):
        self.assertFails(json.loads(EX_EN), "overlay format")

    def test_missing_exercise(self):
        o = overlay()
        del o["demo-code"]
        self.assertFails(o, "exercise ids differ")

    def test_answer_or_correct_flag_in_overlay(self):
        o = overlay()
        o["demo-count"]["answer"] = 1
        self.assertFails(o, "must not appear")
        o = overlay()
        o["demo-member"]["options"][0]["correct"] = False
        self.assertFails(o, "only label and feedback")

    def test_code_fields_not_allowed(self):
        o = overlay()
        o["demo-code"]["starter"] = "def tamano(s):\n    pass\n"
        self.assertFails(o, "must not appear")

    def test_option_ids_and_order(self):
        o = overlay()
        o["demo-member"]["options"].reverse()
        self.assertFails(o, "options must keep the ids")

    def test_feedback_match(self):
        o = overlay()
        o["demo-count"]["feedback"][0]["match"] = "uno"
        self.assertFails(o, "match values")

    def test_hint_count(self):
        o = overlay()
        o["demo-count"]["hints"].append("Otra pista")
        self.assertFails(o, "exactly 2 hints")

    def test_maths_and_code_in_prose(self):
        o = overlay()
        o["demo-count"]["prompt"] = "¿Cuántos miembros tiene el conjunto vacío?"
        self.assertFails(o, "maths changed")
        o = overlay()
        o["demo-code"]["prompt"] = "Escribe una función `tamano(s)` que devuelva cuántos miembros tiene el conjunto `s`."
        self.assertFails(o, "inline code")

    def test_empty_string(self):
        o = overlay()
        o["demo-member"]["solution"] = ""
        self.assertFails(o, "empty")

    def test_invalid_json(self):
        r = validate.validate_exercises(EX_EN, "{not json")
        self.assertFalse(r.ok)


class CourseTests(unittest.TestCase):
    def setUp(self):
        self.src = fixture("content/cs/course.json")
        self.course = json.loads(self.src)
        self.expected = {"status": "machine-draft", "sourceHash": "abcdefabcdef", "translatedAt": "2026-11-19", "reviewers": []}
        block = {"status": "machine-draft", "source": "en", "sourceHash": "abcdefabcdef", "translatedAt": "2026-11-19", "reviewers": []}
        sk = validate.course_skeleton(self.course)
        sk["title"] = "Lumenary CS"
        sk["subtitle"] = "Informática desde el primer programa."
        sk["translation"] = block
        self.good = sk

    def test_good(self):
        r = validate.validate_course(self.src, json.dumps(self.good), self.expected)
        self.assertEqual(r.errors, [])

    def test_lessons_never_included(self):
        bad = json.loads(json.dumps(self.good))
        bad["levels"][0]["lessons"] = ["hola"]
        r = validate.validate_course(self.src, json.dumps(bad), self.expected)
        self.assertTrue(any("never include lessons" in e for e in r.errors))

    def test_level_ids_and_ui_keys(self):
        bad = json.loads(json.dumps(self.good))
        bad["levels"][0]["id"] = "inicio"
        self.assertFalse(validate.validate_course(self.src, json.dumps(bad), self.expected).ok)
        bad = json.loads(json.dumps(self.good))
        del bad["ui"]["next"]
        self.assertFalse(validate.validate_course(self.src, json.dumps(bad), self.expected).ok)

    def test_extra_top_level_key(self):
        bad = dict(self.good, id="cs-es")
        self.assertFalse(validate.validate_course(self.src, json.dumps(bad), self.expected).ok)


class MessageTests(unittest.TestCase):
    EN = json.dumps({"a": {"n": "{n} lessons", "b": "<b>Bold</b> {x}", "e": "e.g. {1, 2, 3}", "p": "{n, plural, one {# day} other {# days}}"}})

    def test_placeholders(self):
        good = json.dumps({"a": {"n": "{n} lecciones", "b": "<b>Negrita</b> {x}", "e": "p. ej. {1, 2, 3}", "p": "{n, plural, one {# día} other {# días}}"}})
        self.assertEqual(validate.validate_ui(self.EN, None, good, ["a.n", "a.b", "a.e", "a.p"]).errors, [])

    def test_bad_placeholders(self):
        for key, value, frag in (
            ("a.n", "{num} lecciones", "placeholders"),
            ("a.b", "Negrita {x}", "rich-text"),
            ("a.e", "p. ej. {1; 2; 3}", "inside braces"),
            ("a.p", "{n, plural, one {# día}}", "other"),
        ):
            msgs = {"a": {"n": "{n} lecciones", "b": "<b>N</b> {x}", "e": "p. ej. {1, 2, 3}", "p": "{n, plural, one {# día} other {# días}}"}}
            msgs["a"][key.split(".")[1]] = value
            r = validate.validate_ui(self.EN, None, json.dumps(msgs), ["a.n", "a.b", "a.e", "a.p"])
            self.assertTrue(any(frag in e for e in r.errors), (key, r.errors))

    def test_existing_messages_unchanged(self):
        before = json.dumps({"a": {"n": "{n} lecciones"}})
        after = json.dumps({"a": {"n": "{n} clases", "b": "<b>N</b> {x}"}})
        r = validate.validate_ui(self.EN, before, after, ["a.b"])
        self.assertTrue(any("existing translations" in e for e in r.errors))


class GlossaryTests(unittest.TestCase):
    def test_additions(self):
        before = fixture("content/registry/glossaries/es.json")
        after = json.loads(before)
        after["terms"]["function"] = {"term": "función", "alternatives": ["aplicación"]}
        self.assertEqual(validate.validate_glossary(before, json.dumps(after), ["function"]).errors, [])
        after["terms"]["set"] = {"term": "colección", "alternatives": []}
        self.assertFalse(validate.validate_glossary(before, json.dumps(after), ["function"]).ok)


class RealPairTests(unittest.TestCase):
    """The validator accepts the existing Spanish collections translation (copied shape)."""

    def test_text_inside_maths_and_extra_inline_code_are_warnings_only(self):
        src = 'Write $\\{\\text{apple}\\}$ with `{kiwi, plum}`.'
        tgt = 'Escribe $\\{\\text{manzana}\\}$ (`apple`) con `{kiwi, plum}`.'
        r = validate.Report()
        validate.check_inline(src, tgt, "x", r)
        self.assertTrue(r.ok)
        self.assertEqual(len(r.warnings), 2)


if __name__ == "__main__":
    unittest.main()
