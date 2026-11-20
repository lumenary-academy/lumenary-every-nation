"""Doing one job: read the English source from the checkout, translate, validate, describe."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import date
from typing import Callable

from . import __version__, mdx, validate, yamlish
from .jobs import CORRECTIONS_REPO, Job
from .prompts import Language
from .translate import Abandon, Notes, Pipeline

ENGLISH_GLOSSARY = "content/registry/glossaries/en.json"
LANGUAGES = "content/registry/languages.json"
REPO_URL = f"https://github.com/{CORRECTIONS_REPO}"

Reader = Callable[[str], "str | None"]


class AlreadyDone(Exception):
    pass


class BoardBehind(Exception):
    pass


@dataclass
class Outcome:
    files: dict[str, str]
    report: validate.Report
    notes: Notes
    english_files: list[str] = field(default_factory=list)


def read_json(read: Reader, rel: str | None) -> dict | None:
    if not rel:
        return None
    text = read(rel)
    if text is None:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def language_for(read: Reader, locale: str) -> Language:
    reg = read_json(read, LANGUAGES) or {}
    for entry in reg.get("languages", []):
        if isinstance(entry, dict) and entry.get("tag") == locale:
            return Language(locale, entry.get("name") or locale, entry.get("nativeName") or "", entry.get("direction") or "ltr")
    return Language(locale, locale)


def recorded_hash(text: str | None) -> str | None:
    if not text:
        return None
    split = mdx.split_frontmatter(text)
    if split.frontmatter is None:
        return None
    try:
        fm = yamlish.loads(split.frontmatter)
    except yamlish.YamlError:
        return None
    tr = fm.get("translation") if isinstance(fm, dict) else None
    return tr.get("sourceHash") if isinstance(tr, dict) else None


def expected_block(job: Job, today: str | None = None) -> dict:
    return {"status": "machine-draft", "sourceHash": job.source_hash, "translatedAt": today or date.today().isoformat(), "reviewers": []}


def check_up_to_date(job: Job, read: Reader) -> None:
    """Skip jobs that are already done, and jobs whose English changed after the board was made."""
    if job.kind in ("math-lesson", "course-lesson"):
        src = read(job.source["lesson"])
        if src is None:
            raise Abandon(f"the English source {job.source['lesson']} does not exist on main")
        if mdx.body_hash(src) != job.source_hash:
            raise BoardBehind("the English lesson changed after the job list was generated")
        if recorded_hash(read(job.target["lesson"])) == job.source_hash:
            raise AlreadyDone("the translation on main is already up to date")
    elif job.kind == "course":
        src = read(job.source["course"])
        if src is None:
            raise Abandon(f"the English source {job.source['course']} does not exist on main")
        if mdx.short_hash(src) != job.source_hash:
            raise BoardBehind("course.json changed after the job list was generated")
        tgt = read_json(read, job.target["course"]) or {}
        if (tgt.get("translation") or {}).get("sourceHash") == job.source_hash:
            raise AlreadyDone("the course translation on main is already up to date")
    elif job.kind == "ui":
        tgt = read_json(read, job.target["messages"]) or {}
        flat = validate.flatten(tgt)
        if all(k in flat for k in job.keys):
            raise AlreadyDone("all the job's interface messages already exist on main")
    elif job.kind == "glossary":
        tgt = read_json(read, job.target["glossary"]) or {}
        if job.terms and all(t in (tgt.get("terms") or {}) for t in job.terms):
            raise AlreadyDone("all the job's glossary terms already exist on main")


def make_pipeline(job: Job, read: Reader, claude, memo, log, review: bool = True) -> Pipeline:
    glossary_path = job.glossary or f"content/registry/glossaries/{job.locale}.json"
    return Pipeline(
        claude,
        language_for(read, job.locale),
        read_json(read, glossary_path),
        read_json(read, ENGLISH_GLOSSARY),
        memo,
        log,
        review=review,
    )


def do_job(job: Job, read: Reader, pipeline: Pipeline, today: str | None = None) -> Outcome:
    expected = expected_block(job, today)
    files: dict[str, str] = {}
    report = validate.Report()
    if job.kind in ("math-lesson", "course-lesson"):
        src = read(job.source["lesson"])
        if src is None:
            raise Abandon(f"missing English source {job.source['lesson']}")
        previous = read(job.target["lesson"]) if job.reason == "stale" else None
        text, r = pipeline.translate_lesson(src, job.kind, expected, previous)
        files[job.target["lesson"]] = text
        report.extend(r)
        if "exercises" in job.source:
            ex_src = read(job.source["exercises"])
            if ex_src is not None:
                ex_text, r = pipeline.translate_exercises(ex_src)
                files[job.target["exercises"]] = ex_text
                report.extend(r)
            else:
                pipeline.notes.flags.append(f"{job.source['exercises']} does not exist; no exercises were translated.")
    elif job.kind == "course":
        src = read(job.source["course"])
        if src is None:
            raise Abandon(f"missing English source {job.source['course']}")
        text, r = pipeline.translate_course(src, expected)
        files[job.target["course"]] = text
        report.extend(r)
    elif job.kind == "ui":
        en = read(job.source["messages"])
        if en is None:
            raise Abandon(f"missing {job.source['messages']}")
        text, r = pipeline.translate_ui(en, read(job.target["messages"]), job.keys)
        files[job.target["messages"]] = text
        report.extend(r)
    elif job.kind == "glossary":
        english = read(job.source["glossary"])
        if english is None:
            raise Abandon(f"missing {job.source['glossary']}")
        before = read(job.target["glossary"])
        if before is None:
            before = json.dumps(
                {
                    "version": 1,
                    "language": job.locale,
                    "status": "machine-draft",
                    "notes": "Machine-drafted (AI-assisted) term list; not reviewed. Needs review by a mathematician fluent in the language.",
                    "terms": {},
                },
                ensure_ascii=False,
            )
        terms = job.terms or [t for t in json.loads(english).get("terms", {}) if t not in json.loads(before).get("terms", {})]
        text, r = pipeline.translate_glossary(english, before, terms)
        files[job.target["glossary"]] = text
        report.extend(r)
    else:
        raise Abandon(f"unsupported kind {job.kind}")
    report.warnings = list(dict.fromkeys(report.warnings))
    return Outcome(files, report, pipeline.notes, list(job.source.values()))


# ---------------------------------------------------------------------------
# Pull request text
# ---------------------------------------------------------------------------


def _bullets(items: list[str], limit: int = 25) -> str:
    lines = [f"- {i}" for i in items[:limit]]
    if len(items) > limit:
        lines.append(f"- … and {len(items) - limit} more")
    return "\n".join(lines)


def model_line(models: set[str], requested: str | None) -> str:
    if models:
        return ", ".join(sorted(models))
    if requested:
        return requested
    return "the default model of the volunteer's Claude Code"


def pr_body(job: Job, outcome: Outcome, language: Language, models: set[str], requested_model: str | None, calls: int, commit: str) -> str:
    n = outcome.notes
    files = "\n".join(f"- `{p}`" for p in outcome.files)
    sources = ", ".join(f"`{p}`" for p in outcome.english_files)
    parts = [
        f"every-nation-job: {job.id}",
        "",
        "**This is an AI draft translation. It awaits review by a language expert.**",
        "",
        f"It was produced with Claude ({model_line(models, requested_model)}) by a volunteer running "
        f"[lumenary-every-nation]({REPO_URL}) {__version__} through their own Claude subscription. "
        f"The files are marked `machine-draft` with no reviewers; only a language expert may raise the "
        "status, following `docs/i18n/translation-workflow.md`. Agreement between the AI passes below is not review.",
        "",
        f"- Language: {language.name} (`{job.locale}`)",
        f"- Job: `{job.id}` ({job.reason}; priority {job.priority})",
        f"- English source: {sources} at `{commit[:12]}`, sourceHash `{job.source_hash}`",
        f"- Claude Code calls: {calls} (translation, an independent review pass, and a fix pass where needed)",
        "",
        "Files:",
        files,
    ]
    if n.missing_terms:
        parts += [
            "",
            "### Terms not in the glossary",
            "",
            "The draft gives a provisional translation with the English term in square brackets. Please confirm or correct each one, and consider adding it to the glossary.",
            "",
            _bullets([f"{m['english']} → {m['provisional']}" for m in n.missing_terms]),
        ]
    if n.flags:
        parts += ["", "### Needs attention", "", _bullets(n.flags)]
    parts += ["", "### Automatic checks", ""]
    parts.append(
        "The validator passed: frontmatter, component tags and attributes, maths, code, links and the exercise data match the English."
        if outcome.report.ok
        else "The validator reported errors (this should not happen; please do not merge)."
    )
    if outcome.report.warnings:
        parts += ["", "Warnings for the reviewer:", "", _bullets(outcome.report.warnings)]
    if n.review_problems:
        major = [p for p in n.review_problems if p.get("severity") == "major"]
        parts += [
            "",
            "### Independent review pass",
            "",
            f"A separate Claude pass compared the draft with the English and reported {len(n.review_problems)} notes "
            f"({len(major)} major); a fix pass addressed them{'' if not n.unresolved_problems else ', except those listed below'}. "
            "Please check these places in particular:",
            "",
            _bullets([f"{p.get('where', '')}: {p.get('kind', '')} — {p.get('explanation', '')}".strip() for p in (n.unresolved_problems or major or n.review_problems)], 15),
        ]
    if n.translator_notes:
        parts += ["", "<details><summary>Notes from the translation passes</summary>", "", _bullets(n.translator_notes, 15), "", "</details>"]
    parts += [
        "",
        "### For the language expert",
        "",
        "Check definitions, theorem statements, proofs, exercises, hints and feedback against the English (section 5 of the translation workflow). "
        "Push fixes to this branch or suggest changes; when you have reviewed it, add yourself to `reviewers` and raise `status` as the workflow describes. "
        f"Problems found later can be reported through the [correction form]({REPO_URL}/issues/new?template=correction.yml&language={job.locale}).",
    ]
    body = "\n".join(parts) + "\n"
    return body[:60000]


def commit_message(job: Job, models: set[str], requested_model: str | None) -> str:
    return (
        f"{job.title}\n\n"
        f"AI draft (machine-draft) made with Claude ({model_line(models, requested_model)}) through the "
        f"volunteer's own Claude subscription, using lumenary-every-nation {__version__}. Awaiting review by a language expert.\n\n"
        f"every-nation-job: {job.id}\n"
    )


def write_outputs(out_dir: str, files: dict[str, str]) -> list[str]:
    written = []
    for rel, text in files.items():
        p = os.path.join(out_dir, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        written.append(p)
    return written
