"""The validator: checks that a translation kept everything that must not change.

Every translation must pass before a pull request is opened. Errors block
submission; warnings are listed in the pull request for the reviewer.

What is checked (see README, "What the validator checks"):

- MDX lessons: frontmatter keys and non-translatable values identical, the
  ``translation`` block well formed; the same sequence of component tags with
  the same non-translatable attributes and line layout; maths spans identical
  (per passage; order differences inside a passage are a warning); fenced code
  identical; inline code kept; link URLs identical; no stray ``{``, ``}`` or
  ``<`` that would break MDX; a warning for paragraphs that look untranslated.
- Exercise overlays (``exercises.<locale>.json``): only prose fields, the same
  exercise ids, option ids, feedback ``match`` values and hint counts; maths,
  inline code and URLs kept in each string.
- Course overlays, UI messages and glossary additions: their own shapes.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Iterable

from . import mdx, yamlish


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def error(self, msg: str) -> None:
        self.errors.append(msg)

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)

    def extend(self, other: "Report", prefix: str = "") -> None:
        self.errors += [prefix + e for e in other.errors]
        self.warnings += [prefix + w for w in other.warnings]

    def summary(self, limit: int = 20) -> str:
        lines = []
        for e in self.errors[:limit]:
            lines.append(f"  error: {e}")
        if len(self.errors) > limit:
            lines.append(f"  … and {len(self.errors) - limit} more errors")
        for w in self.warnings[:limit]:
            lines.append(f"  warning: {w}")
        if len(self.warnings) > limit:
            lines.append(f"  … and {len(self.warnings) - limit} more warnings")
        return "\n".join(lines) if lines else "  no problems found"


def _short(s: str, n: int = 60) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


_TEXT_IN_MATH = re.compile(r"\\(text|textrm|textit|textbf|textsf|mbox)\s*\{([^{}]*)\}")


def math_shape(m: str) -> str:
    """Maths with the words inside \\text{…} blanked: those words are prose and may be translated."""
    return _TEXT_IN_MATH.sub(lambda x: "\\" + x.group(1) + "{…}", m)


def compare_math(src: list[str], tgt: list[str], where: str, report: Report, order: bool = True) -> None:
    missing, extra = _multiset_diff([math_shape(m) for m in src], [math_shape(m) for m in tgt])
    if missing or extra:
        report.error(
            f"{where}: maths changed (missing {[_short(m, 40) for m in missing] or 'none'}, "
            f"added {[_short(m, 40) for m in extra] or 'none'})"
        )
        return
    if order and [math_shape(m) for m in src] != [math_shape(m) for m in tgt]:
        report.warn(f"{where}: maths appears in a different order in one passage; check the word order")
    changed = sorted(set(tgt) - set(src))
    if changed:
        report.warn(f"{where}: words inside \\text{{…}} in maths were translated: {[_short(m, 40) for m in changed][:3]}; check they are not answer data")


def _multiset_diff(src: list[str], tgt: list[str]) -> tuple[list[str], list[str]]:
    a, b = Counter(src), Counter(tgt)
    missing = list((a - b).elements())
    extra = list((b - a).elements())
    return missing, extra


# ---------------------------------------------------------------------------
# Leftover English (a heuristic; warnings only)
# ---------------------------------------------------------------------------

ENGLISH_STOPWORDS = frozenset(
    "the and of to is are that this with for it its which when from have has can be by was were there "
    "their they will would these those because into than then what where who how does do not".split()
)
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)
_ASCII_WORD = re.compile(r"^[A-Za-z]+$")


def _paragraphs(text: str) -> list[str]:
    return [p for p in re.split(r"\n[ \t]*\n", text) if p.strip()]


def _clean_prose(p: str) -> str:
    return p.replace(mdx.OBJ, " ")


def looks_english(paragraph: str, latin_target: bool) -> bool:
    words = _WORD.findall(_clean_prose(paragraph))
    if len(words) < 8:
        return False
    ascii_words = [w for w in words if _ASCII_WORD.match(w)]
    if not latin_target:
        return len(ascii_words) >= 8 and len(ascii_words) / len(words) > 0.6
    stops = sum(1 for w in words if w.lower() in ENGLISH_STOPWORDS)
    return stops / len(words) >= 0.2


def is_latin_text(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return True
    latin = sum(1 for c in letters if ord(c) < 0x250)
    return latin / len(letters) >= 0.5


def leftover_english(source_texts: Iterable[str], target_texts: Iterable[str], where: str, report: Report) -> None:
    target_texts = list(target_texts)
    source_paras = {" ".join(p.split()) for t in source_texts for p in _paragraphs(_clean_prose(t))}
    latin = is_latin_text("".join(target_texts))
    flagged = 0
    examples = []
    total = 0
    for t in target_texts:
        for p in _paragraphs(t):
            total += 1
            norm = " ".join(_clean_prose(p).split())
            copied = norm in source_paras and len(_WORD.findall(norm)) >= 6
            if copied or looks_english(p, latin):
                flagged += 1
                if len(examples) < 3:
                    examples.append(_short(norm, 70))
    if flagged:
        report.warn(
            f"{where}: {flagged} of {total} passages look untranslated (heuristic), e.g. "
            + "; ".join(f"“{e}”" for e in examples)
        )


# ---------------------------------------------------------------------------
# Strings with maths, code and links (exercise prose, titles, descriptions)
# ---------------------------------------------------------------------------


def check_inline(src: str, tgt: str, where: str, report: Report, check_braces: bool = False) -> None:
    if not isinstance(tgt, str) or not tgt.strip():
        report.error(f"{where}: translation is empty or not a string")
        return
    a, b = mdx.inline_parts(src), mdx.inline_parts(tgt)
    compare_math(a.math, b.math, where, report)
    missing, extra = _multiset_diff(a.code, b.code)
    if missing:
        report.error(f"{where}: inline code missing or changed: {missing}")
    if extra:
        report.warn(f"{where}: inline code added: {extra}")
    missing, extra = _multiset_diff(a.urls, b.urls)
    if missing or extra:
        report.error(f"{where}: link URLs changed (missing {missing or 'none'}, added {extra or 'none'})")


# ---------------------------------------------------------------------------
# MDX bodies
# ---------------------------------------------------------------------------


def _attr_map(tag: mdx.Tag) -> list[tuple[str, str, str]]:
    return [(a.name, a.kind, a.value) for a in tag.attrs]


def _compare_tag(s: mdx.Tag, t: mdx.Tag, where: str, report: Report) -> bool:
    if (s.name, s.closing, s.selfclosing) != (t.name, t.closing, t.selfclosing):
        report.error(f"{where}: expected {s.label()} but found {t.label()}")
        return False
    sa, ta = _attr_map(s), _attr_map(t)
    if [x[0] for x in sa] != [x[0] for x in ta]:
        report.error(f"{where}: {s.label()} attributes changed: {[x[0] for x in sa]} → {[x[0] for x in ta]}")
        return True
    for (name, kind, sval), (_, tkind, tval) in zip(sa, ta):
        if name in mdx.TRANSLATABLE_ATTRS and kind == "string":
            if tkind != "string":
                report.error(f"{where}: {s.label()} attribute {name} must stay a quoted string")
            elif not tval.strip() and sval.strip():
                report.error(f"{where}: {s.label()} attribute {name} is empty")
            else:
                check_inline(sval, tval, f"{where}: {s.label()} {name}", report)
        elif (kind, sval) != (tkind, tval):
            report.error(f"{where}: {s.label()} attribute {name} must not change ({_short(sval, 40)!r} → {_short(tval, 40)!r})")
    if s.own_line and not t.own_line:
        report.error(f"{where}: {s.label()} must stay on a line of its own")
    elif t.own_line and not s.own_line:
        report.error(f"{where}: {s.label()} was moved onto a line of its own")
    elif s.own_line:
        if not s.closing and not s.selfclosing and s.blank_after and not t.blank_after:
            report.error(f"{where}: keep a blank line after {s.label()}")
        if s.closing and s.blank_before and not t.blank_before:
            report.error(f"{where}: keep a blank line before {s.label()}")
    return True


def _count_lines(text: str, pattern: str) -> int:
    return len(re.findall(pattern, text, re.M))


def validate_body(source: str, target: str, where: str = "body") -> Report:
    report = Report()
    s_struct, s_segs = mdx.segments(mdx.tokenize(source))
    t_struct, t_segs = mdx.segments(mdx.tokenize(target))

    diverged = False
    section = where
    for i, (s, t) in enumerate(zip(s_struct, t_struct)):
        if s.tag and s.tag.name == "Section" and not s.tag.closing:
            sid = next((a.value for a in s.tag.attrs if a.name == "id"), "?")
            section = f"section '{sid}'"
        if s.kind != t.kind or (s.kind == "tag" and (s.tag.name, s.tag.closing) != (t.tag.name, t.tag.closing)):
            got = t.tag.label() if t.kind == "tag" else t.kind
            want = s.tag.label() if s.kind == "tag" else s.kind
            if t.kind == "expr" and s.kind != "expr":
                report.error(f"{section}: unescaped braces in prose ({_short(t.text, 30)!r}) are read as a JSX expression and break MDX; write \\{{ and \\}}")
            else:
                report.error(f"{section}: structure differs: expected {want} but found {got} ({_short(t.text, 50)!r})")
            diverged = True
            break
        if s.kind == "fence" and s.text != t.text:
            report.error(f"{section}: a fenced code block changed (it must be copied unchanged): {_short(s.text, 50)!r}")
        elif s.kind == "expr" and s.text != t.text:
            if t.text in ("{", "}"):
                report.error(f"{section}: unescaped '{t.text}' in prose breaks MDX; write \\{t.text}")
            else:
                report.error(f"{section}: a {{…}} expression changed: {_short(s.text, 50)!r}")
        elif s.kind == "tag":
            _compare_tag(s.tag, t.tag, section, report)
    if len(s_struct) != len(t_struct) and not diverged:
        extra = t_struct[len(s_struct):] or s_struct[len(t_struct):]
        what = "extra" if len(t_struct) > len(s_struct) else "missing"
        sample = extra[0]
        label = sample.tag.label() if sample.tag else sample.kind
        if sample.kind == "expr" and sample.text in ("{", "}"):
            report.error(f"{where}: unescaped '{sample.text}' in prose breaks MDX; write \\{sample.text}")
        else:
            report.error(f"{where}: {what} {label} at the end ({len(s_struct)} structural items in the source, {len(t_struct)} in the translation)")
        diverged = True

    if not diverged:
        section = where
        for i, (s, t) in enumerate(zip(s_segs, t_segs)):
            if i > 0:
                st = s_struct[i - 1]
                if st.tag and st.tag.name == "Section" and not st.tag.closing:
                    sid = next((a.value for a in st.tag.attrs if a.name == "id"), "?")
                    section = f"section '{sid}'"
            _compare_segment(s, t, section, report)
    else:
        # Fall back to whole-text comparisons so that the report is still useful.
        _compare_segment(_merge(s_segs), _merge(t_segs), where, report, order=False)
        s_f = [x.text for x in s_struct if x.kind == "fence"]
        t_f = [x.text for x in t_struct if x.kind == "fence"]
        if s_f != t_f:
            report.error(f"{where}: fenced code blocks differ")

    leftover_english([s.text for s in s_segs], [t.text for t in t_segs], where, report)
    return report


def _merge(segs: list[mdx.Segment]) -> mdx.Segment:
    out = mdx.Segment()
    for s in segs:
        out.text += s.text + "\n\n"
        out.math += s.math
        out.code += s.code
        out.urls += s.urls
        out.badtags += s.badtags
    return out


def _compare_segment(s: mdx.Segment, t: mdx.Segment, where: str, report: Report, order: bool = True) -> None:
    compare_math(s.math, t.math, where, report, order)
    missing, extra = _multiset_diff(s.code, t.code)
    if missing:
        report.error(f"{where}: inline code missing or changed: {[_short(m, 40) for m in missing]}")
    if extra:
        report.warn(f"{where}: inline code added: {[_short(m, 40) for m in extra]}")
    missing, extra = _multiset_diff(s.urls, t.urls)
    if missing or extra:
        report.error(f"{where}: link URLs changed (missing {missing or 'none'}, added {extra or 'none'})")
    if t.badtags > s.badtags:
        report.error(f"{where}: a '<' followed by a letter would start an MDX tag; write &lt;")
    for name, pattern in (("headings", r"^[ \t]{0,3}#{1,6}[ \t]"), ("list items", r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]"), ("table rows", r"^[ \t]*\|")):
        a, b = _count_lines(s.text, pattern), _count_lines(t.text, pattern)
        if a != b:
            report.warn(f"{where}: number of {name} changed ({a} → {b})")


# ---------------------------------------------------------------------------
# Frontmatter
# ---------------------------------------------------------------------------

# Paths (dot-separated, "*" for any list index) whose values are translated.
TRANSLATABLE_FRONTMATTER = {
    "math-lesson": {"title", "subtitle", "ages", "objectives.*"},
    "course-lesson": {"title", "subtitle", "objectives.*", "references.*.note"},
}

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
STATUSES = ("machine-draft", "human-reviewed", "math-reviewed", "incomplete")


def _path_matches(path: str, patterns: set[str]) -> bool:
    parts = path.split(".")
    for p in patterns:
        pp = p.split(".")
        if len(pp) == len(parts) and all(a == "*" or a == b for a, b in zip(pp, parts)):
            return True
    return False


def _walk_compare(src: Any, tgt: Any, path: str, patterns: set[str], report: Report) -> None:
    if _path_matches(path, patterns):
        if not isinstance(src, str):
            if src != tgt:
                report.error(f"frontmatter {path}: must not change")
            return
        check_inline(src, tgt, f"frontmatter {path}", report)
        return
    if isinstance(src, dict):
        if not isinstance(tgt, dict):
            report.error(f"frontmatter {path}: must stay a mapping")
            return
        if list(src.keys()) != list(tgt.keys()):
            report.error(f"frontmatter {path or 'top level'}: keys changed: {list(src.keys())} → {list(tgt.keys())}")
            return
        for k in src:
            _walk_compare(src[k], tgt[k], f"{path}.{k}" if path else k, patterns, report)
        return
    if isinstance(src, list):
        if not isinstance(tgt, list) or len(src) != len(tgt):
            report.error(f"frontmatter {path}: list length changed")
            return
        for i, (a, b) in enumerate(zip(src, tgt)):
            _walk_compare(a, b, f"{path}.{i}", patterns, report)
        return
    if src != tgt:
        report.error(f"frontmatter {path}: must not change ({src!r} → {tgt!r})")


def check_translation_block(block: Any, expected: dict[str, Any], where: str, report: Report) -> None:
    if not isinstance(block, dict):
        report.error(f"{where}: the translation block is missing")
        return
    allowed = {"status", "source", "sourceHash", "translatedAt", "reviewers"}
    extra = set(block) - allowed
    if extra:
        report.error(f"{where}: unexpected keys in the translation block: {sorted(extra)}")
    if block.get("status") not in STATUSES:
        report.error(f"{where}: translation.status must be one of {STATUSES}")
    if block.get("source") != "en":
        report.error(f"{where}: translation.source must be 'en'")
    if not isinstance(block.get("sourceHash"), str) or not re.fullmatch(r"[0-9a-f]{12}", block.get("sourceHash", "")):
        report.error(f"{where}: translation.sourceHash must be 12 hex digits as a string")
    ta = block.get("translatedAt")
    if not isinstance(ta, str) or not _DATE.match(ta):
        report.error(f"{where}: translation.translatedAt must be a quoted YYYY-MM-DD date")
    else:
        try:
            date.fromisoformat(ta)
        except ValueError:
            report.error(f"{where}: translation.translatedAt is not a real date")
    if not isinstance(block.get("reviewers"), list) or not all(isinstance(r, str) for r in block.get("reviewers", [])):
        report.error(f"{where}: translation.reviewers must be a list of names")
    for k, v in expected.items():
        if block.get(k) != v:
            report.error(f"{where}: translation.{k} must be {v!r}, found {block.get(k)!r}")


def validate_frontmatter(source_fm: str, target_fm: str, kind: str, expected: dict[str, Any]) -> Report:
    report = Report()
    try:
        src = yamlish.loads(source_fm)
    except yamlish.YamlError as e:
        report.error(f"source frontmatter is not supported YAML: {e}")
        return report
    try:
        tgt = yamlish.loads(target_fm)
    except yamlish.YamlError as e:
        report.error(f"frontmatter is not valid YAML: {e}")
        return report
    if not isinstance(tgt, dict):
        report.error("frontmatter must be a mapping")
        return report
    block = tgt.pop("translation", None)
    src = dict(src)
    src.pop("translation", None)
    check_translation_block(block, expected, "frontmatter", report)
    _walk_compare(src, tgt, "", TRANSLATABLE_FRONTMATTER.get(kind, set()), report)
    return report


def validate_mdx_file(source_text: str, target_text: str, kind: str, expected: dict[str, Any]) -> Report:
    """Validate a whole translated lesson file against its English source."""
    report = Report()
    s, t = mdx.split_frontmatter(source_text), mdx.split_frontmatter(target_text)
    if t.frontmatter is None:
        report.error("the translation has no frontmatter")
    elif s.frontmatter is not None:
        report.extend(validate_frontmatter(s.frontmatter, t.frontmatter, kind, expected))
    report.extend(validate_body(s.body, t.body))
    return report


# ---------------------------------------------------------------------------
# Exercises: the overlay format read by the site (src/lib/content.ts)
# ---------------------------------------------------------------------------

PROSE_FIELDS = ("prompt", "hints", "solution", "options", "feedback")


def exercise_skeleton(source: dict) -> dict:
    """The English prose of an exercises file, in the overlay shape the translation must have."""
    out: dict[str, dict] = {}
    for ex in source.get("exercises", []):
        o: dict[str, Any] = {"prompt": ex["prompt"]}
        if ex.get("type") == "choice":
            o["options"] = [{"id": opt["id"], "label": opt["label"], "feedback": opt["feedback"]} for opt in ex.get("options", [])]
        if ex.get("feedback"):
            o["feedback"] = [{"match": f["match"], "message": f["message"]} for f in ex["feedback"]]
        o["hints"] = list(ex.get("hints", []))
        o["solution"] = ex.get("solution", "")
        out[ex["id"]] = o
    return out


def text_answer_exercises(source: dict) -> list[str]:
    return [ex["id"] for ex in source.get("exercises", []) if ex.get("type") == "text"]


def validate_exercises(source_text: str, target_text: str) -> Report:
    report = Report()
    try:
        source = json.loads(source_text)
    except json.JSONDecodeError as e:
        report.error(f"source exercises are not valid JSON: {e}")
        return report
    try:
        target = json.loads(target_text)
    except json.JSONDecodeError as e:
        report.error(f"exercises translation is not valid JSON: {e}")
        return report
    if not isinstance(target, dict) or "exercises" in target:
        report.error("exercises translation must be an object keyed by exercise id (the overlay format), not a copy of exercises.json")
        return report
    skeleton = exercise_skeleton(source)
    if list(target.keys()) != list(skeleton.keys()):
        missing = [k for k in skeleton if k not in target]
        extra = [k for k in target if k not in skeleton]
        if missing or extra:
            report.error(f"exercise ids differ (missing {missing or 'none'}, unknown {extra or 'none'})")
        else:
            report.warn("exercises are in a different order than in exercises.json")
    by_id = {ex["id"]: ex for ex in source.get("exercises", [])}
    src_strings: list[str] = []
    tgt_strings: list[str] = []
    for ex_id, sk in skeleton.items():
        o = target.get(ex_id)
        if o is None:
            continue
        where = f"exercise {ex_id}"
        if not isinstance(o, dict):
            report.error(f"{where}: must be an object")
            continue
        allowed = set(sk)
        if by_id[ex_id].get("type") == "text":
            allowed.add("answers")
        bad = [k for k in o if k not in allowed]
        if bad:
            report.error(f"{where}: fields {bad} must not appear in a translation (only prose is translated; answers, ids, code and tests stay in exercises.json)")
        for k in sk:
            if k not in o:
                report.error(f"{where}: {k} is missing")
        if "prompt" in o:
            check_inline(sk["prompt"], o["prompt"], f"{where} prompt", report)
            src_strings.append(sk["prompt"])
            tgt_strings.append(o["prompt"] if isinstance(o["prompt"], str) else "")
        if "solution" in o:
            check_inline(sk["solution"], o["solution"], f"{where} solution", report)
            src_strings.append(sk["solution"])
            tgt_strings.append(o["solution"] if isinstance(o["solution"], str) else "")
        if "hints" in o:
            if not isinstance(o["hints"], list) or len(o["hints"]) != len(sk["hints"]):
                report.error(f"{where}: must have exactly {len(sk['hints'])} hints")
            else:
                for i, (a, b) in enumerate(zip(sk["hints"], o["hints"])):
                    check_inline(a, b, f"{where} hint {i + 1}", report)
                    src_strings.append(a)
                    tgt_strings.append(b if isinstance(b, str) else "")
        if "options" in sk and "options" in o:
            opts = o["options"]
            if not isinstance(opts, list) or [x.get("id") if isinstance(x, dict) else None for x in opts] != [x["id"] for x in sk["options"]]:
                report.error(f"{where}: options must keep the ids {[x['id'] for x in sk['options']]} in the same order")
            else:
                for a, b in zip(sk["options"], opts):
                    extra = set(b) - {"id", "label", "feedback"}
                    if extra:
                        report.error(f"{where} option {a['id']}: only label and feedback are translated, found {sorted(extra)}")
                    for f in ("label", "feedback"):
                        check_inline(a[f], b.get(f), f"{where} option {a['id']} {f}", report)
                        src_strings.append(a[f])
                        tgt_strings.append(b.get(f) if isinstance(b.get(f), str) else "")
        if "feedback" in sk and "feedback" in o:
            fb = o["feedback"]
            if not isinstance(fb, list) or [x.get("match") if isinstance(x, dict) else None for x in fb] != [x["match"] for x in sk["feedback"]]:
                report.error(f"{where}: feedback must keep the match values {[x['match'] for x in sk['feedback']]} unchanged and in order")
            else:
                for a, b in zip(sk["feedback"], fb):
                    if set(b) - {"match", "message"}:
                        report.error(f"{where} feedback {a['match']!r}: only message is translated")
                    check_inline(a["message"], b.get("message"), f"{where} feedback {a['match']!r}", report)
                    src_strings.append(a["message"])
                    tgt_strings.append(b.get("message") if isinstance(b.get("message"), str) else "")
        if "answers" in o:
            src_answers = by_id[ex_id].get("answers", [])
            if not isinstance(o["answers"], list) or not all(a in o["answers"] for a in src_answers):
                report.error(f"{where}: translated answers must keep every original answer {src_answers}")
            else:
                report.warn(f"{where}: accepted text answers were extended; a language expert must check them")
    leftover_english(src_strings, tgt_strings, "exercises", report)
    return report


# ---------------------------------------------------------------------------
# Course overlays (content/<course>/course.<locale>.json)
# ---------------------------------------------------------------------------


def course_skeleton(course: dict) -> dict:
    out: dict[str, Any] = {
        "title": course["title"],
        "subtitle": course["subtitle"],
        "description": list(course.get("description", [])),
    }
    if "ui" in course:
        out["ui"] = dict(course["ui"])
    out["levels"] = [{"id": lv["id"], "title": lv["title"], "short": lv["short"], "summary": lv["summary"]} for lv in course.get("levels", [])]
    return out


def validate_course(source_text: str, target_text: str, expected: dict[str, Any]) -> Report:
    report = Report()
    try:
        course = json.loads(source_text)
        target = json.loads(target_text)
    except json.JSONDecodeError as e:
        report.error(f"invalid JSON: {e}")
        return report
    sk = course_skeleton(course)
    if not isinstance(target, dict):
        report.error("course translation must be a JSON object")
        return report
    allowed = set(sk) | {"translation"}
    bad = [k for k in target if k not in allowed]
    if bad:
        report.error(f"course translation must contain only {sorted(allowed)}; found {bad}")
    check_translation_block(target.get("translation"), expected, "course", report)
    src_s, tgt_s = [], []
    for k in ("title", "subtitle"):
        check_inline(sk[k], target.get(k), f"course {k}", report)
        src_s.append(sk[k])
        tgt_s.append(target.get(k) if isinstance(target.get(k), str) else "")
    desc = target.get("description")
    if not isinstance(desc, list) or len(desc) != len(sk["description"]):
        report.error(f"course description must have {len(sk['description'])} paragraphs")
    else:
        for i, (a, b) in enumerate(zip(sk["description"], desc)):
            check_inline(a, b, f"course description paragraph {i + 1}", report)
            src_s.append(a)
            tgt_s.append(b if isinstance(b, str) else "")
    if "ui" in sk:
        ui = target.get("ui")
        if not isinstance(ui, dict) or set(ui) != set(sk["ui"]):
            report.error(f"course ui must have exactly the keys {sorted(sk['ui'])}")
        else:
            for k, v in sk["ui"].items():
                check_inline(v, ui[k], f"course ui.{k}", report)
    levels = target.get("levels")
    if not isinstance(levels, list) or [lv.get("id") if isinstance(lv, dict) else None for lv in levels] != [lv["id"] for lv in sk["levels"]]:
        report.error(f"course levels must keep the ids {[lv['id'] for lv in sk['levels']]} in order")
    else:
        for a, b in zip(sk["levels"], levels):
            if "lessons" in b:
                report.error(f"course level {a['id']}: never include lessons in a translation")
            extra = set(b) - {"id", "title", "short", "summary"}
            if extra - {"lessons"}:
                report.error(f"course level {a['id']}: unexpected fields {sorted(extra - {'lessons'})}")
            for f in ("title", "short", "summary"):
                check_inline(a[f], b.get(f), f"course level {a['id']} {f}", report)
                src_s.append(a[f])
                tgt_s.append(b.get(f) if isinstance(b.get(f), str) else "")
    leftover_english(src_s, tgt_s, "course", report)
    return report


# ---------------------------------------------------------------------------
# UI messages (src/i18n/messages/<locale>.json)
# ---------------------------------------------------------------------------


def flatten(d: dict, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(flatten(v, key + "."))
        else:
            out[key] = v
    return out


def _brace_groups(s: str) -> list[str]:
    groups, depth, start = [], 0, 0
    for i, ch in enumerate(s):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth:
            depth -= 1
            if depth == 0:
                groups.append(s[start + 1 : i])
    return groups


_ICU = re.compile(r"^\s*(\w+)\s*,\s*(plural|select|selectordinal)\s*,", re.S)


def placeholder_signature(s: str) -> tuple[list[str], list[str]]:
    """(placeholders, other brace groups) of an ICU message."""
    simple, other = [], []
    for g in _brace_groups(s):
        if re.fullmatch(r"\s*\w+\s*", g):
            simple.append(g.strip())
        else:
            m = _ICU.match(g)
            if m:
                simple.append(f"{m.group(1)},{m.group(2)}")
            else:
                other.append(g)
    return sorted(simple), sorted(other)


def check_message(src: str, tgt: Any, where: str, report: Report) -> None:
    if not isinstance(tgt, str) or not tgt.strip():
        report.error(f"{where}: must be a non-empty string")
        return
    if tgt.count("{") != tgt.count("}"):
        report.error(f"{where}: unbalanced braces")
        return
    a, b = placeholder_signature(src), placeholder_signature(tgt)
    if a[0] != b[0]:
        report.error(f"{where}: placeholders changed {a[0]} → {b[0]}")
    if a[1] != b[1]:
        report.error(f"{where}: text inside braces must not change {a[1]} → {b[1]}")
    for g in _brace_groups(tgt):
        m = _ICU.match(g)
        if m and "other" not in g:
            report.error(f"{where}: plural/select message needs an 'other' case")
    sa = sorted(re.findall(r"</?(\w+)>", src))
    sb = sorted(re.findall(r"</?(\w+)>", tgt))
    if sa != sb:
        report.error(f"{where}: rich-text tags changed {sa} → {sb}")


def validate_ui(en_text: str, before_text: str | None, after_text: str, keys: list[str]) -> Report:
    report = Report()
    try:
        en = flatten(json.loads(en_text))
        after = flatten(json.loads(after_text))
        before = flatten(json.loads(before_text)) if before_text else {}
    except json.JSONDecodeError as e:
        report.error(f"invalid JSON: {e}")
        return report
    for k, v in before.items():
        if after.get(k) != v:
            report.error(f"message {k}: existing translations must not change")
    for k in keys:
        if k not in en:
            report.error(f"message {k}: not in en.json")
            continue
        if k not in after:
            report.error(f"message {k}: missing")
            continue
        check_message(en[k], after[k], f"message {k}", report)
    unknown = [k for k in after if k not in en]
    if unknown:
        report.error(f"messages not in en.json: {unknown[:5]}")
    leftover = [k for k in keys if k in after and after[k] == en.get(k) and len(_WORD.findall(en[k])) >= 4]
    if leftover:
        report.warn(f"{len(leftover)} messages are identical to English, e.g. {leftover[:3]}")
    return report


# ---------------------------------------------------------------------------
# Glossary additions (content/registry/glossaries/<locale>.json)
# ---------------------------------------------------------------------------


def validate_glossary(before_text: str, after_text: str, terms: list[str]) -> Report:
    report = Report()
    try:
        before = json.loads(before_text)
        after = json.loads(after_text)
    except json.JSONDecodeError as e:
        report.error(f"invalid JSON: {e}")
        return report
    for k in ("version", "language", "status"):
        if before.get(k) != after.get(k):
            report.error(f"glossary {k} must not change")
    bt, at = before.get("terms", {}), after.get("terms", {})
    for k, v in bt.items():
        if at.get(k) != v:
            report.error(f"glossary term {k}: existing entries must not change")
    for k in terms:
        e = at.get(k)
        if not isinstance(e, dict) or not isinstance(e.get("term"), str) or not e["term"].strip():
            report.error(f"glossary term {k}: missing or empty")
            continue
        if not isinstance(e.get("alternatives", []), list) or not all(isinstance(x, str) for x in e.get("alternatives", [])):
            report.error(f"glossary term {k}: alternatives must be a list of strings")
        if "note" in e and not isinstance(e["note"], str):
            report.error(f"glossary term {k}: note must be a string")
        if set(e) - {"term", "alternatives", "note"}:
            report.error(f"glossary term {k}: unexpected fields")
    extra = [k for k in at if k not in bt and k not in terms]
    if extra:
        report.error(f"glossary: unrequested terms added: {extra}")
    return report
