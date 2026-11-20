"""Revise jobs: corrections that a language expert accepted, turned into pull requests.

A reader reports a problem through the correction form in lumenary-every-nation;
a listed expert comments ``/accept``; the issue gets the label
``correction-accepted``. This module turns such an issue into a small, validated
edit of the translation. The issue text is untrusted: it is passed to Claude as
data, inside a JSON object, and Claude may only answer with find/replace edits
that the validator then checks against the English source.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from dataclasses import dataclass
from typing import Any, Callable

from . import mdx, prompts, validate, yamlish
from .jobs import CORRECTIONS_REPO, LOCALE_RE, Job
from .translate import Abandon, Memo, Pipeline

# Issue-form labels (see .github/ISSUE_TEMPLATE/correction.yml) → field ids.
FORM_LABELS = {
    "language": "language",
    "page": "page",
    "passage": "passage",
    "what is wrong": "problem",
    "suggested correction": "suggestion",
}
SLUG_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def parse_issue_form(body: str) -> dict[str, str]:
    """Fields of a GitHub issue form body ("### Label\\n\\nvalue"), keyed by field id."""
    out: dict[str, str] = {}
    parts = re.split(r"^###[ \t]+(.+?)[ \t]*$", body or "", flags=re.M)
    for i in range(1, len(parts) - 1, 2):
        label = parts[i].strip().lower()
        value = parts[i + 1].strip()
        if value == "_No response_":
            value = ""
        key = FORM_LABELS.get(label)
        if key and key not in out:
            out[key] = value
    return out


@dataclass
class Correction:
    number: int
    url: str
    locale: str
    page: str
    passage: str
    problem: str
    suggestion: str


def correction_from_issue(issue: dict[str, Any]) -> Correction | None:
    fields = parse_issue_form(issue.get("body") or "")
    labels = [lb.get("name", "") if isinstance(lb, dict) else str(lb) for lb in issue.get("labels") or []]
    locale = next((lb[5:] for lb in labels if lb.startswith("lang:")), "") or fields.get("language", "").strip()
    if not LOCALE_RE.match(locale) or locale == "en":
        return None
    if "correction-accepted" not in labels:
        return None
    return Correction(
        number=int(issue["number"]),
        url=issue.get("url", ""),
        locale=locale,
        page=fields.get("page", "").strip(),
        passage=fields.get("passage", ""),
        problem=fields.get("problem", ""),
        suggestion=fields.get("suggestion", ""),
    )


@dataclass
class Target:
    kind: str  # math-lesson or course-lesson
    unit: str
    lesson_src: str
    lesson_tgt: str
    ex_src: str
    ex_tgt: str


def locate(page: str, locale: str, exists: Callable[[str], bool]) -> Target | None:
    """Map a page URL on the site to the translation files it shows."""
    try:
        u = urllib.parse.urlparse(page)
    except ValueError:
        return None
    if u.scheme not in ("http", "https"):
        return None
    parts = [p for p in u.path.split("/") if p]
    if parts and LOCALE_RE.match(parts[0]):
        parts = parts[1:]
    if not parts or not all(SLUG_RE.match(p) for p in parts):
        return None
    if len(parts) >= 3 and parts[0] == "math" and parts[1] == "lessons":
        slug = parts[2]
        d = f"content/math/lessons/{slug}"
        if exists(f"{d}/en.mdx"):
            return Target("math-lesson", slug, f"{d}/en.mdx", f"{d}/{locale}.mdx", f"{d}/exercises.json", f"{d}/exercises.{locale}.json")
        return None
    for k in (3, 2, 1):
        if len(parts) <= k:
            continue
        course = "/".join(parts[:k])
        if exists(f"content/{course}/course.json"):
            slug = parts[k]
            d = f"content/{course}/lessons/{slug}"
            if exists(f"{d}/lesson.mdx"):
                return Target("course-lesson", f"{course}/{slug}", f"{d}/lesson.mdx", f"{d}/lesson.{locale}.mdx", f"{d}/exercises.json", f"{d}/exercises.{locale}.json")
            return None
    return None


def revise_job(c: Correction, t: Target) -> Job:
    job = Job(
        id=f"revise/{c.number}",
        kind="revise",
        locale=c.locale,
        unit=t.unit,
        source={"lesson": t.lesson_src, "exercises": t.ex_src},
        target={"lesson": t.lesson_tgt, "exercises": t.ex_tgt},
        source_hash="",
        reason="correction",
        priority=0,
        issue=c.number,
        branch_override=f"every-nation/{c.locale}/revise/{c.number}",
    )
    return job


# ---------------------------------------------------------------------------
# Applying edits
# ---------------------------------------------------------------------------


def _replace_once(text: str, find: str, replace: str, where: str) -> str:
    if not find:
        raise Abandon(f"{where}: an edit has an empty 'find'")
    n = text.count(find)
    if n != 1:
        raise Abandon(f"{where}: the text to change was found {n} times, not once: {find[:60]!r}")
    return text.replace(find, replace, 1)


def _field_ref(overlay: dict, exercise: str, fld: str) -> tuple[Any, Any]:
    """(container, key) for a field path inside one exercise of the overlay."""
    ex = overlay.get(exercise)
    if not isinstance(ex, dict):
        raise Abandon(f"unknown exercise {exercise!r}")
    parts = fld.split(".")
    if parts[0] in ("prompt", "solution") and len(parts) == 1:
        return ex, parts[0]
    if parts[0] == "hints" and len(parts) == 2 and parts[1].isdigit():
        return ex.get("hints", []), int(parts[1])
    if parts[0] == "options" and len(parts) == 3 and parts[2] in ("label", "feedback"):
        for opt in ex.get("options", []):
            if opt.get("id") == parts[1]:
                return opt, parts[2]
    if parts[0] == "feedback" and len(parts) == 3 and parts[1].isdigit() and parts[2] == "message":
        return ex.get("feedback", [])[int(parts[1])], "message"
    raise Abandon(f"cannot edit field {fld!r} of exercise {exercise!r}")


def apply_edits(lesson: str, overlay_text: str | None, edits: list[dict]) -> tuple[str, str | None]:
    overlay = json.loads(overlay_text) if overlay_text else None
    for e in edits:
        if e.get("file") == "exercises":
            if overlay is None:
                raise Abandon("an edit targets exercises, but this lesson has no translated exercises")
            container, key = _field_ref(overlay, str(e.get("exercise", "")), str(e.get("field", "")))
            try:
                current = container[key]
            except (IndexError, KeyError, TypeError):
                raise Abandon(f"exercise field {e.get('field')!r} does not exist")
            if not isinstance(current, str):
                raise Abandon(f"exercise field {e.get('field')!r} is not text")
            container[key] = _replace_once(current, str(e.get("find", "")), str(e.get("replace", "")), f"exercise {e.get('exercise')} {e.get('field')}")
        else:
            lesson = _replace_once(lesson, str(e.get("find", "")), str(e.get("replace", "")), "lesson")
    new_overlay = json.dumps(overlay, ensure_ascii=False, indent=2) + "\n" if overlay is not None else None
    if new_overlay is not None and overlay_text is not None and json.loads(overlay_text) == overlay:
        new_overlay = overlay_text
    return lesson, new_overlay


def existing_block(text: str) -> dict[str, Any]:
    split = mdx.split_frontmatter(text)
    try:
        fm = yamlish.loads(split.frontmatter or "")
    except yamlish.YamlError:
        return {}
    tr = fm.get("translation") if isinstance(fm, dict) else None
    return dict(tr) if isinstance(tr, dict) else {}


def new_errors(before: validate.Report, after: validate.Report) -> list[str]:
    old = set(before.errors)
    return [e for e in after.errors if e not in old]


@dataclass
class RevisionResult:
    files: dict[str, str]
    explanation: str
    report: validate.Report


def revise(pipeline: Pipeline, c: Correction, t: Target, read: Callable[[str], "str | None"]) -> RevisionResult:
    en = read(t.lesson_src)
    current = read(t.lesson_tgt)
    if en is None or current is None:
        raise Abandon(f"there is no {c.locale} translation of this page to correct")
    ex_en = read(t.ex_src)
    ex_cur = read(t.ex_tgt)
    ex_skeleton = json.dumps(validate.exercise_skeleton(json.loads(ex_en)), ensure_ascii=False, indent=1) if ex_en else None

    report_data = {"issue": f"{CORRECTIONS_REPO}#{c.number}", "page": c.page, "passage": c.passage[:4000], "problem": c.problem[:4000], "suggestion": c.suggestion[:4000]}
    gloss = prompts.glossary_block(pipeline.glossary, pipeline.english_glossary, c.passage + "\n" + c.problem + "\n" + en, pipeline.language)
    system = prompts.revise_system(pipeline.language, gloss)
    user = prompts.revise_input(report_data, en, current, ex_skeleton, ex_cur)
    data = pipeline._ask(f"revise:{c.number}", system, user, prompts.REVISE_SCHEMA)
    explanation = str(data.get("explanation", "")).strip()
    edits = [e for e in data.get("edits") or [] if isinstance(e, dict)]
    if data.get("decision") != "edit" or not edits:
        raise Abandon(f"no change made: {explanation or 'Claude found nothing to change'}")
    new_lesson, new_ex = apply_edits(current, ex_cur, edits)

    kind = t.kind
    block = existing_block(current)
    report = validate.Report()
    before = validate.validate_mdx_file(en, current, kind, block)
    after = validate.validate_mdx_file(en, new_lesson, kind, block)
    added = new_errors(before, after)
    if added:
        raise Abandon("the corrected lesson fails validation", validate.Report(added, after.warnings))
    report.warnings += after.warnings
    if ex_en and ex_cur and new_ex is not None:
        b = validate.validate_exercises(ex_en, ex_cur)
        a = validate.validate_exercises(ex_en, new_ex)
        added = new_errors(b, a)
        if added:
            raise Abandon("the corrected exercises fail validation", validate.Report(added, a.warnings))
        report.warnings += a.warnings
    files = {}
    if new_lesson != current:
        files[t.lesson_tgt] = new_lesson
    if new_ex is not None and new_ex != ex_cur:
        files[t.ex_tgt] = new_ex
    if not files:
        raise Abandon("no change made: the edits left the files as they were")
    if before.errors:
        report.warnings.append(f"the translation already had {len(before.errors)} validator errors before this correction (it may be stale); none were added")
    return RevisionResult(files, explanation, report)


def revise_pr_body(c: Correction, job: Job, result: RevisionResult, models: set[str], requested_model: str | None, version: str) -> str:
    from .work import model_line

    files = "\n".join(f"- `{p}`" for p in result.files)
    warnings = "\n".join(f"- {w}" for w in result.report.warnings[:20])
    return (
        f"every-nation-job: {job.id}\n\n"
        f"Fixes {CORRECTIONS_REPO}#{c.number}\n\n"
        "**AI-made correction of a translation, following a report that a language expert accepted. It awaits review by a language expert.**\n\n"
        f"Made with Claude ({model_line(models, requested_model)}) by a volunteer running lumenary-every-nation {version} "
        "through their own Claude subscription. The translation's `status`, `reviewers` and `sourceHash` were left unchanged; "
        "the expert who accepted the report (or another listed expert) should check the edit before merging, and lower the status "
        "if the file's reviewed state no longer holds.\n\n"
        f"Page: {c.page}\n\n"
        f"What changed: {result.explanation}\n\n"
        f"Files:\n{files}\n\n"
        + ("Validator warnings:\n" + warnings + "\n" if warnings else "The validator found no new problems.\n")
    )


__all__ = ["parse_issue_form", "correction_from_issue", "locate", "apply_edits", "revise", "Memo"]
