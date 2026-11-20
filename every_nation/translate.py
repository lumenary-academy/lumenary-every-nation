"""The translation pipeline: translate, validate, review independently, fix, validate again.

Claude only ever returns text. This module reads the source files, builds the
prompts, checks every answer with the validator, and assembles the translated
files; it never lets Claude touch the file system.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable

from . import mdx, prompts, validate, yamlish
from .claude import Claude, ClaudeError
from .prompts import Language


class Abandon(Exception):
    """The job cannot be completed correctly; it must not be submitted."""

    def __init__(self, reason: str, report: validate.Report | None = None):
        super().__init__(reason)
        self.reason = reason
        self.report = report


@dataclass
class Notes:
    missing_terms: list[dict] = field(default_factory=list)
    review_problems: list[dict] = field(default_factory=list)
    unresolved_problems: list[dict] = field(default_factory=list)
    fix_passes: int = 0
    warnings: list[str] = field(default_factory=list)
    translator_notes: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)

    def add_missing(self, items: Any) -> None:
        if not isinstance(items, list):
            return
        seen = {(m.get("english"), m.get("provisional")) for m in self.missing_terms}
        for m in items:
            if isinstance(m, dict) and m.get("english") and (m.get("english"), m.get("provisional")) not in seen:
                self.missing_terms.append({"english": str(m["english"]), "provisional": str(m.get("provisional", ""))})
                seen.add((m.get("english"), m.get("provisional")))


class Memo:
    """Results of finished steps, kept on disk so that a job interrupted by a usage limit resumes
    without spending the volunteer's capacity twice."""

    def __init__(self, path: str | None):
        self.path = path
        self.data: dict[str, Any] = {}
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    self.data = json.load(f)
            except (OSError, ValueError):
                self.data = {}

    @staticmethod
    def key(*parts: str) -> str:
        h = hashlib.sha256()
        for p in parts:
            h.update(p.encode("utf-8"))
            h.update(b"\0")
        return h.hexdigest()[:32]

    def get(self, key: str) -> Any:
        return self.data.get(key)

    def put(self, key: str, value: Any) -> None:
        self.data[key] = value
        if self.path:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False)
            os.replace(tmp, self.path)

    def clear(self) -> None:
        self.data = {}
        if self.path and os.path.exists(self.path):
            os.remove(self.path)


def _same_whitespace(source: str, text: str) -> str:
    """Give `text` the leading and trailing whitespace of `source` (models tend to trim it)."""
    lead = source[: len(source) - len(source.lstrip())]
    trail = source[len(source.rstrip()) :]
    return lead + text.strip() + trail


Validator = Callable[[Any], validate.Report]

MAX_SCHEMA_CHARS = 12000


class Pipeline:
    def __init__(
        self,
        claude: Claude,
        language: Language,
        glossary: dict | None,
        english_glossary: dict | None,
        memo: Memo | None = None,
        log: Callable[[str], None] = print,
        review: bool = True,
        chunk_words: int = 1200,
    ):
        self.claude = claude
        self.language = language
        self.glossary = glossary or {}
        self.english_glossary = english_glossary or {}
        self.memo = memo or Memo(None)
        self.log = log
        self.review = review
        self.chunk_words = chunk_words
        self.notes = Notes()

    # -- calling Claude -----------------------------------------------------

    def _ask(self, stage: str, system: str, user: str, schema: dict | None) -> Any:
        key = Memo.key(stage, system, user)
        cached = self.memo.get(key)
        if cached is not None:
            return cached
        last_error = ""
        for attempt in range(2):
            result = self.claude.ask(system, user, schema)
            data = result.structured
            if isinstance(data, dict):
                self.memo.put(key, data)
                return data
            last_error = "Claude's answer was not the expected JSON object"
            self.log(f"    {last_error}; asking once more")
        raise Abandon(f"{stage}: {last_error}")

    def _glossary_text(self, text: str) -> str:
        return prompts.glossary_block(self.glossary, self.english_glossary, text, self.language)

    # -- the passes ---------------------------------------------------------

    def run_passes(
        self,
        label: str,
        source_repr: str,
        what: str,
        check: Validator,
        schema: dict,
        decode: Callable[[Any], Any],
        encode: Callable[[Any], str],
        previous: str | None = None,
    ) -> tuple[Any, validate.Report]:
        gloss = self._glossary_text(source_repr)
        self.log(f"    translating {label}")
        data = self._ask(f"translate:{label}", prompts.translate_system(self.language, gloss, what), prompts.translate_input(what, source_repr, previous), schema)
        self.notes.add_missing(data.get("missing_terms"))
        if data.get("notes"):
            self.notes.translator_notes.append(f"{label}: {data['notes']}")
        draft = decode(data.get("translation"))
        report = check(draft)

        problems: list[dict] = []
        if self.review:
            self.log(f"    reviewing {label} (independent pass)")
            rv = self._ask(
                f"review:{label}",
                prompts.review_system(self.language, gloss),
                prompts.review_input(source_repr, encode(draft) if draft is not None else ""),
                prompts.REVIEW_SCHEMA,
            )
            problems = [p for p in rv.get("problems", []) if isinstance(p, dict)]
            for p in problems:
                p.setdefault("where", label)
            self.notes.review_problems += problems

        if report.ok and not problems:
            return draft, report

        self.log(f"    fixing {label}: {len(report.errors)} validator errors, {len(problems)} review notes")
        self.notes.fix_passes += 1
        fixed_data = self._ask(
            f"fix:{label}",
            prompts.fix_system(self.language, gloss, what),
            prompts.fix_input(source_repr, encode(draft) if draft is not None else "", report.errors, problems),
            schema,
        )
        self.notes.add_missing(fixed_data.get("missing_terms"))
        if fixed_data.get("notes"):
            self.notes.translator_notes.append(f"{label} (fix pass): {fixed_data['notes']}")
        fixed = decode(fixed_data.get("translation"))
        fixed_report = check(fixed)
        if fixed_report.ok:
            return fixed, fixed_report
        if report.ok:
            # The fix pass broke something that was valid: keep the draft, and say which review
            # notes were not addressed.
            self.notes.unresolved_problems += problems
            return draft, report
        raise Abandon(f"{label}: the translation still fails validation after the fix pass", fixed_report)

    # -- text (MDX chunks) --------------------------------------------------

    def _text(self, label: str, source: str, previous: str | None) -> tuple[str, validate.Report]:
        def decode(x: Any) -> Any:
            return _same_whitespace(source, x) if isinstance(x, str) else None

        def check(x: Any) -> validate.Report:
            if not isinstance(x, str) or not x.strip():
                r = validate.Report()
                r.error("the translation is empty")
                return r
            return validate.validate_body(source, x, label)

        return self.run_passes(label, source, "a passage of an MDX lesson (Markdown with JSX components and LaTeX maths)", check, prompts.TRANSLATION_SCHEMA, decode, lambda x: x, previous)

    # -- JSON ---------------------------------------------------------------

    def _json(self, label: str, skeleton: Any, what: str, check: Validator) -> tuple[Any, validate.Report]:
        schema = prompts.json_translation_schema(skeleton)
        if len(json.dumps(schema)) > MAX_SCHEMA_CHARS:
            schema = {"type": "object", "properties": {"translation": {"type": "object"}, "missing_terms": prompts.TRANSLATION_SCHEMA["properties"]["missing_terms"], "notes": {"type": "string"}}, "required": ["translation"]}
        source_repr = json.dumps(skeleton, ensure_ascii=False, indent=1)

        def decode(x: Any) -> Any:
            if isinstance(x, str):
                try:
                    return json.loads(x)
                except ValueError:
                    return None
            return x

        def safe_check(x: Any) -> validate.Report:
            if not isinstance(x, (dict, list)):
                r = validate.Report()
                r.error("the translation is not a JSON object")
                return r
            return check(x)

        return self.run_passes(
            label,
            source_repr,
            what + " given as JSON. Translate the string values only; keep every key, the structure, and every value that is an id or a match",
            safe_check,
            schema,
            decode,
            lambda x: json.dumps(x, ensure_ascii=False, indent=1),
        )

    # -- lessons ------------------------------------------------------------

    def translate_lesson(self, source_text: str, kind: str, expected: dict[str, Any], previous_text: str | None = None) -> tuple[str, validate.Report]:
        split = mdx.split_frontmatter(source_text)
        if split.frontmatter is None:
            raise Abandon("the English source has no frontmatter")
        try:
            root = yamlish.parse(split.frontmatter)
        except yamlish.YamlError as e:
            raise Abandon(f"the English frontmatter uses YAML this tool does not support: {e}")
        fields = translatable_fields(root, kind)

        # 1. Frontmatter strings.
        fm_source = {path: node.value for path, node in fields}
        translated_fm: dict[str, str] = {}
        if fm_source:

            def check_fm(d: Any) -> validate.Report:
                r = validate.Report()
                if not isinstance(d, dict) or set(d) != set(fm_source):
                    r.error(f"expected exactly the keys {sorted(fm_source)}")
                    return r
                for k, v in fm_source.items():
                    validate.check_inline(v, d[k], f"frontmatter {k}", r)
                return r

            translated_fm, _ = self._json("frontmatter", fm_source, "the title, subtitle and learning objectives of a lesson", check_fm)

        # 2. Body, by sections.
        previous_sections = sections_by_id(mdx.split_frontmatter(previous_text).body) if previous_text else {}
        chunks = mdx.chunk_body(split.body, self.chunk_words)
        out_chunks = []
        for i, chunk in enumerate(chunks, 1):
            ids = re.findall(r'^<Section id="([^"]+)"', chunk, re.M)
            prev = "".join(previous_sections[x] for x in ids if x in previous_sections) or None
            label = f"part {i} of {len(chunks)}" + (f" (sections {', '.join(ids)})" if ids else "")
            text, _ = self._text(label, chunk, prev)
            out_chunks.append(text)

        # 3. Assemble.
        rw = yamlish.Rewriter(split.frontmatter)
        flows = flow_sequences(root, kind)
        flow_prefixes = tuple(p + "." for p, _ in flows)
        for path, node in fields:
            if flow_prefixes and path.startswith(flow_prefixes):
                continue
            rw.set_scalar(node, translated_fm[path])
        for path, node in flows:
            rw.set_flow_seq(node, [translated_fm[f"{path}.{i}"] for i in range(len(node.value))])
        fm = with_translation_block(rw.apply(), expected)
        text = mdx.Split(fm, "".join(out_chunks)).join()

        # 4. The whole file must pass.
        report = validate.validate_mdx_file(source_text, text, kind, expected)
        if not report.ok:
            raise Abandon("the assembled translation fails validation", report)
        return text, report

    def translate_exercises(self, source_text: str, batch_words: int = 1500) -> tuple[str, validate.Report]:
        source = json.loads(source_text)
        skeleton = validate.exercise_skeleton(source)
        for ex_id in validate.text_answer_exercises(source):
            self.notes.flags.append(
                f"Exercise `{ex_id}` expects a typed text answer. Its accepted answers were kept unchanged (English); "
                "a language expert should decide whether the exercise needs translated answers or a redesign."
            )
        batches: list[list[str]] = [[]]
        words = 0
        for ex_id, sk in skeleton.items():
            w = mdx.word_count(json.dumps(sk, ensure_ascii=False))
            if batches[-1] and words + w > batch_words:
                batches.append([])
                words = 0
            batches[-1].append(ex_id)
            words += w
        overlay: dict[str, Any] = {}
        by_id = {ex["id"]: ex for ex in source["exercises"]}
        for i, ids in enumerate(batches, 1):
            part_src = json.dumps({"lesson": source.get("lesson", ""), "exercises": [by_id[x] for x in ids]})
            part_sk = {x: skeleton[x] for x in ids}
            label = "exercises" if len(batches) == 1 else f"exercises, part {i} of {len(batches)}"
            translated, _ = self._json(label, part_sk, "the prose of a lesson's exercises (prompts, options, feedback, hints and solutions)", lambda d, s=part_src: validate.validate_exercises(s, json.dumps(d)))
            overlay.update({x: translated[x] for x in ids})
        text = json.dumps(overlay, ensure_ascii=False, indent=2) + "\n"
        report = validate.validate_exercises(source_text, text)
        if not report.ok:
            raise Abandon("the exercises translation fails validation", report)
        return text, report

    # -- courses, UI messages, glossary ----------------------------------

    def translate_course(self, source_text: str, expected: dict[str, Any]) -> tuple[str, validate.Report]:
        course = json.loads(source_text)
        skeleton = validate.course_skeleton(course)
        block = translation_block_dict(expected)

        def check(d: Any) -> validate.Report:
            return validate.validate_course(source_text, json.dumps({**d, "translation": block}), expected)

        translated, _ = self._json("course", skeleton, "the title, description, interface words and level names of a course", check)
        text = json.dumps({**translated, "translation": block}, ensure_ascii=False, indent=2) + "\n"
        report = validate.validate_course(source_text, text, expected)
        if not report.ok:
            raise Abandon("the course translation fails validation", report)
        return text, report

    def translate_ui(self, en_text: str, before_text: str | None, keys: list[str], batch: int = 120) -> tuple[str, validate.Report]:
        en = json.loads(en_text)
        flat = validate.flatten(en)
        keys = [k for k in keys if k in flat]
        if not keys:
            raise Abandon("none of the job's keys exist in en.json")
        before = json.loads(before_text) if before_text else {}
        merged_flat = validate.flatten(before)
        for i in range(0, len(keys), batch):
            part = {k: flat[k] for k in keys[i : i + batch]}

            def check(d: Any, part: dict = part) -> validate.Report:
                r = validate.Report()
                if not isinstance(d, dict) or set(d) != set(part):
                    r.error(f"expected exactly the keys {sorted(part)[:5]}…")
                    return r
                for k, v in part.items():
                    validate.check_message(v, d[k], f"message {k}", r)
                return r

            label = "interface messages" if len(keys) <= batch else f"interface messages, part {i // batch + 1}"
            translated, _ = self._json(label, part, "interface messages of a website (ICU message format: keep {placeholders} and <tags> exactly)", check)
            merged_flat.update(translated)
        result = unflatten_like(en, merged_flat)
        text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
        report = validate.validate_ui(en_text, before_text, text, keys)
        if not report.ok:
            raise Abandon("the interface messages fail validation", report)
        return text, report

    def translate_glossary(self, english_text: str, before_text: str, terms: list[str]) -> tuple[str, validate.Report]:
        english = json.loads(english_text)
        before = json.loads(before_text)
        if before.get("status") != "machine-draft":
            raise Abandon(f"the {self.language.tag} glossary has status {before.get('status')!r}; machine-drafted terms must not be added to a reviewed glossary (an expert should add them)")
        terms = [t for t in terms if t in english.get("terms", {}) and t not in before.get("terms", {})]
        if not terms:
            raise Abandon("no missing glossary terms to add")
        src = {t: {"english": english["terms"][t].get("term", t), "english_note": english["terms"][t].get("note", "")} for t in terms}
        schema = {
            "type": "object",
            "properties": {
                "translation": {
                    "type": "object",
                    "properties": {t: {"type": "object", "properties": {"term": {"type": "string"}, "alternatives": {"type": "array", "items": {"type": "string"}}, "note": {"type": "string"}}, "required": ["term", "alternatives"], "additionalProperties": False} for t in terms},
                    "required": terms,
                    "additionalProperties": False,
                },
                "notes": {"type": "string"},
            },
            "required": ["translation"],
        }

        def check(d: Any) -> validate.Report:
            after = dict(before)
            after["terms"] = {**before.get("terms", {}), **{k: _clean_term(v) for k, v in d.items()}} if isinstance(d, dict) else {}
            return validate.validate_glossary(json.dumps(before), json.dumps(after), terms)

        source_repr = json.dumps(src, ensure_ascii=False, indent=1)
        what = (
            "mathematical and technical glossary terms. For each term id give the established term used in "
            "schools and universities (\"term\"), common alternatives (\"alternatives\"), and a short \"note\" "
            "in English on regional variation or uncertainty; if no settled term exists, say so in the note"
        )
        translated, _ = self.run_passes("glossary terms", source_repr, what, check, schema, lambda x: x if isinstance(x, dict) else None, lambda x: json.dumps(x, ensure_ascii=False, indent=1))
        after = dict(before)
        after["terms"] = {**before.get("terms", {}), **{k: _clean_term(translated[k]) for k in terms}}
        text = json.dumps(after, ensure_ascii=False, indent=2) + "\n"
        report = validate.validate_glossary(before_text, text, terms)
        if not report.ok:
            raise Abandon("the glossary additions fail validation", report)
        return text, report


def _clean_term(v: Any) -> Any:
    if not isinstance(v, dict):
        return v
    out = {"term": v.get("term", ""), "alternatives": list(v.get("alternatives") or [])}
    if v.get("note"):
        out["note"] = v["note"]
    return out


# ---------------------------------------------------------------------------
# Frontmatter helpers
# ---------------------------------------------------------------------------

FIELDS = {
    "math-lesson": ("title", "subtitle", "ages", "objectives.*"),
    "course-lesson": ("title", "subtitle", "objectives.*", "references.*.note"),
}


def _items(node: yamlish.Node) -> list[tuple[str, yamlish.Node]]:
    return node.value if node.kind == "map" else []


def translatable_fields(root: yamlish.Node, kind: str) -> list[tuple[str, yamlish.Node]]:
    """(path, node) for every translatable scalar; list items of flow sequences use path.i."""
    out: list[tuple[str, yamlish.Node]] = []
    for pattern in FIELDS.get(kind, ()):
        parts = pattern.split(".")
        _collect(root, parts, "", out)
    return out


def _collect(node: yamlish.Node, parts: list[str], prefix: str, out: list) -> None:
    if not parts:
        if node.kind == "scalar" and isinstance(node.to_py(), str) and node.value.strip():
            out.append((prefix.lstrip("."), node))
        return
    head, rest = parts[0], parts[1:]
    if head == "*":
        if node.kind == "seq":
            for i, child in enumerate(node.value):
                _collect(child, rest, f"{prefix}.{i}", out)
        return
    for k, child in _items(node):
        if k == head:
            _collect(child, rest, f"{prefix}.{k}", out)


def flow_sequences(root: yamlish.Node, kind: str) -> list[tuple[str, yamlish.Node]]:
    """Translatable lists written in flow style ([a, b]); they are rewritten as a whole."""
    out = []
    for pattern in FIELDS.get(kind, ()):
        if pattern.endswith(".*") and "." not in pattern[:-2]:
            for k, child in _items(root):
                if k == pattern[:-2] and child.kind == "seq" and child.style == "flow":
                    out.append((k, child))
    return out


def translation_block_dict(expected: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": expected.get("status", "machine-draft"),
        "source": "en",
        "sourceHash": expected["sourceHash"],
        "translatedAt": expected.get("translatedAt", date.today().isoformat()),
        "reviewers": list(expected.get("reviewers", [])),
    }


def with_translation_block(fm: str, expected: dict[str, Any]) -> str:
    """Replace or append the top-level `translation:` block."""
    lines = fm.split("\n")
    out, skipping = [], False
    for ln in lines:
        if re.match(r"^translation\s*:", ln):
            skipping = True
            continue
        if skipping and (ln.startswith((" ", "\t")) or not ln.strip()):
            continue
        skipping = False
        out.append(ln)
    while out and not out[-1].strip():
        out.pop()
    b = translation_block_dict(expected)
    reviewers = "[]" if not b["reviewers"] else yamlish.flow_seq(b["reviewers"])
    out += [
        "translation:",
        f"  status: {b['status']}",
        "  source: en",
        f'  sourceHash: "{b["sourceHash"]}"',
        f'  translatedAt: "{b["translatedAt"]}"',
        f"  reviewers: {reviewers}",
    ]
    return "\n".join(out)


def sections_by_id(body: str) -> dict[str, str]:
    out = {}
    for part in mdx.split_sections(body):
        m = re.search(r'^<Section id="([^"]+)"', part, re.M)
        if m:
            out[m.group(1)] = part
    return out


def unflatten_like(template: dict, flat: dict[str, Any]) -> dict:
    """Nest dotted keys, in the order of `template` (en.json); keys not in it go last."""

    def build(tpl: dict, prefix: str) -> dict:
        out: dict[str, Any] = {}
        for k, v in tpl.items():
            key = f"{prefix}{k}"
            if isinstance(v, dict):
                child = build(v, key + ".")
                if child:
                    out[k] = child
            elif key in flat:
                out[k] = flat[key]
        return out

    result = build(template, "")
    known = set(validate.flatten(template))
    for key, value in flat.items():
        if key not in known:
            node = result
            parts = key.split(".")
            for p in parts[:-1]:
                node = node.setdefault(p, {})
            node[parts[-1]] = value
    return result


__all__ = ["Abandon", "Notes", "Memo", "Pipeline", "ClaudeError"]
