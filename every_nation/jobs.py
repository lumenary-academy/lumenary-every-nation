"""The job board (jobs.json), job selection and claims.

The main repository publishes jobs.json on its `translation-jobs` branch; every
job is a translation that is missing or stale. A job is *claimed* when an open
pull request in the main repository has the line ``every-nation-job: <id>`` in
its body.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Iterable

from . import __version__

UPSTREAM = "lumenary-academy/lumenary-scientia"
UPSTREAM_URL = "https://github.com/lumenary-academy/lumenary-scientia.git"
CORRECTIONS_REPO = "lumenary-academy/lumenary-every-nation"
JOBS_URL = "https://raw.githubusercontent.com/lumenary-academy/lumenary-scientia/translation-jobs/jobs.json"
SITE = "https://scientia.lumenary.academy"


def upstream_url() -> str:
    """Where the main repository is fetched from (overridable for testing against a copy)."""
    return os.environ.get("EVERY_NATION_UPSTREAM_URL") or UPSTREAM_URL

SUPPORTED_KINDS = ("math-lesson", "course-lesson", "course", "ui", "glossary")
LOCALE_RE = re.compile(r"^[a-z]{2,3}(-[A-Z][a-z]{3})?(-([A-Z]{2}|[0-9]{3}))?$")
CLAIM_RE = re.compile(r"^every-nation-job:[ \t]*(\S+)[ \t]*$", re.M)
ALLOWED_ROOTS = ("content/", "src/i18n/messages/")


class JobsError(ValueError):
    pass


@dataclass
class Job:
    id: str
    kind: str
    locale: str
    unit: str
    source: dict[str, str]
    target: dict[str, str]
    source_hash: str
    reason: str
    priority: int
    words: int = 0
    # the language's rank (the main repository's content/registry/language-priority.json: speakers, most
    # first, then continents and countries where it is official as tie-breakers); 1 = first
    language_rank: int = 9999
    glossary: str | None = None
    keys: list[str] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    # revise jobs only
    issue: int | None = None
    branch_override: str | None = None

    @property
    def branch(self) -> str:
        return self.branch_override or branch_name(self.locale, self.kind, self.unit)

    @property
    def title(self) -> str:
        return f"[every-nation] {self.locale}: {self.kind} {self.unit}"

    def paths(self) -> list[str]:
        return list(self.source.values()) + list(self.target.values()) + ([self.glossary] if self.glossary else [])


@dataclass
class Board:
    version: int
    generated_at: str
    commit: str
    locales: list[str]
    jobs: list[Job]
    skipped: list[str]


def branch_name(locale: str, kind: str, unit: str) -> str:
    safe_unit = re.sub(r"[^A-Za-z0-9._-]+", "-", unit.replace("/", "-")).strip("-.") or "unit"
    return f"every-nation/{locale}/{kind}/{safe_unit}"


def _safe_path(p: Any) -> str:
    if not isinstance(p, str) or not p:
        raise JobsError(f"bad path {p!r}")
    norm = posixpath.normpath(p)
    if norm != p or p.startswith("/") or ".." in p.split("/") or "\\" in p:
        raise JobsError(f"unsafe path {p!r}")
    if not p.startswith(ALLOWED_ROOTS):
        raise JobsError(f"path outside content/ and src/i18n/messages/: {p!r}")
    return p


def parse_job(d: dict) -> Job:
    if not isinstance(d, dict):
        raise JobsError("job is not an object")
    kind = d.get("kind")
    if kind not in SUPPORTED_KINDS:
        raise JobsError(f"unsupported kind {kind!r}")
    locale = d.get("locale")
    if not isinstance(locale, str) or not LOCALE_RE.match(locale) or locale == "en":
        raise JobsError(f"bad locale {locale!r}")
    for k in ("id", "unit", "sourceHash", "reason"):
        if not isinstance(d.get(k), str) or not d[k]:
            raise JobsError(f"missing {k}")
    if not re.fullmatch(r"[0-9a-f]{12}", d["sourceHash"]):
        raise JobsError(f"bad sourceHash {d['sourceHash']!r}")
    if d["reason"] not in ("missing", "stale"):
        raise JobsError(f"bad reason {d['reason']!r}")
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", d["id"]) or not re.fullmatch(r"[A-Za-z0-9._/-]+", d["unit"]) or ".." in d["unit"]:
        raise JobsError("bad id or unit")
    source = d.get("source") or {}
    target = d.get("target") or {}
    if not isinstance(source, dict) or not isinstance(target, dict) or not source or not target:
        raise JobsError("missing source or target")
    source = {k: _safe_path(v) for k, v in source.items()}
    target = {k: _safe_path(v) for k, v in target.items()}
    for v in target.values():
        base = posixpath.basename(v)
        if base not in (f"{locale}.mdx", f"{locale}.json") and f".{locale}." not in base:
            raise JobsError(f"target {v!r} does not name the locale {locale}")
        if v in source.values():
            raise JobsError("target would overwrite the English source")
    glossary = d.get("glossary")
    if glossary is not None:
        glossary = _safe_path(glossary)
    priority = d.get("priority", 1000)
    if not isinstance(priority, int):
        raise JobsError("priority must be an integer")
    language_rank = d.get("languageRank", 9999)
    if not isinstance(language_rank, int) or isinstance(language_rank, bool):
        raise JobsError("languageRank must be an integer")
    keys = d.get("keys") or []
    terms = d.get("terms") or []
    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
        raise JobsError("keys must be a list of strings")
    if not isinstance(terms, list) or not all(isinstance(k, str) for k in terms):
        raise JobsError("terms must be a list of strings")
    expected = {
        "math-lesson": ({"lesson"}, {"lesson"}),
        "course-lesson": ({"lesson"}, {"lesson"}),
        "course": ({"course"}, {"course"}),
        "ui": ({"messages"}, {"messages"}),
        "glossary": ({"glossary"}, {"glossary"}),
    }[kind]
    if not expected[0] <= set(source) or not expected[1] <= set(target):
        raise JobsError(f"{kind} jobs need source {sorted(expected[0])} and target {sorted(expected[1])}")
    if kind in ("math-lesson", "course-lesson") and ("exercises" in source) != ("exercises" in target):
        raise JobsError("exercises must appear in both source and target")
    if kind == "ui" and not keys:
        raise JobsError("ui jobs need keys")
    return Job(
        id=d["id"],
        kind=kind,
        locale=locale,
        unit=d["unit"],
        source=source,
        target=target,
        source_hash=d["sourceHash"],
        reason=d["reason"],
        priority=priority,
        words=int(d.get("words") or 0),
        language_rank=language_rank,
        glossary=glossary,
        keys=keys,
        terms=terms,
        raw=d,
    )


def _normalise_paths(d: dict) -> dict:
    """Accept the documented shapes: ui/course/glossary jobs may name their file as source.file etc."""
    d = dict(d)
    kind = d.get("kind")
    aliases = {"course": "course", "ui": "messages", "glossary": "glossary"}
    if kind in aliases:
        for side in ("source", "target"):
            v = d.get(side)
            if isinstance(v, str):
                d[side] = {aliases[kind]: v}
            elif isinstance(v, dict) and aliases[kind] not in v and len(v) == 1:
                d[side] = {aliases[kind]: next(iter(v.values()))}
    return d


def parse_board(text: str) -> Board:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise JobsError(f"jobs.json is not valid JSON: {e}") from e
    if not isinstance(data, dict):
        raise JobsError("jobs.json must be an object")
    if data.get("version") != 1:
        raise JobsError(f"jobs.json has version {data.get('version')!r}; this every-nation understands version 1. Update every-nation.")
    jobs, skipped = [], []
    seen = set()
    for raw in data.get("jobs") or []:
        if not isinstance(raw, dict):
            skipped.append("a job that is not an object")
            continue
        if raw.get("kind") not in SUPPORTED_KINDS:
            skipped.append(f"{raw.get('id')}: unsupported kind {raw.get('kind')!r}")
            continue
        try:
            job = parse_job(_normalise_paths(raw))
        except JobsError as e:
            skipped.append(f"{raw.get('id')}: {e}")
            continue
        if job.id in seen:
            skipped.append(f"{job.id}: duplicate id")
            continue
        seen.add(job.id)
        jobs.append(job)
    return Board(1, str(data.get("generatedAt", "")), str(data.get("commit", "")), list(data.get("locales") or []), jobs, skipped)


def fetch_board(url: str = JOBS_URL, timeout: int = 30) -> Board:
    req = urllib.request.Request(url, headers={"User-Agent": f"lumenary-every-nation/{__version__}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8")
    except OSError as e:
        raise JobsError(f"could not download the job list from {url}: {e}") from e
    return parse_board(text)


def load_board(path_or_url: str | None) -> Board:
    if path_or_url and not re.match(r"^https?://", path_or_url):
        with open(path_or_url, encoding="utf-8") as f:
            return parse_board(f.read())
    return fetch_board(path_or_url or JOBS_URL)


def order(j: Job) -> tuple[int, int, str]:
    """Highest priority first; within a priority, the highest-ranked language first."""
    return (j.priority, j.language_rank, j.id)


def filter_jobs(jobs: Iterable[Job], langs: list[str] | None = None, kinds: list[str] | None = None) -> list[Job]:
    out = [j for j in jobs if (not langs or j.locale in langs) and (not kinds or j.kind in kinds)]
    return sorted(out, key=order)


# ---------------------------------------------------------------------------
# Claims
# ---------------------------------------------------------------------------


@dataclass
class Claim:
    job_id: str
    number: int
    url: str
    author: str
    head: str
    draft: bool


def parse_claims(prs: Iterable[dict]) -> dict[str, list[Claim]]:
    """Map job id → open pull requests that claim it (from `gh pr list --json ...`)."""
    claims: dict[str, list[Claim]] = {}
    for pr in prs:
        body = (pr.get("body") or "").replace("\r\n", "\n")
        for m in CLAIM_RE.finditer(body):
            author = pr.get("author") or {}
            claims.setdefault(m.group(1), []).append(
                Claim(
                    job_id=m.group(1),
                    number=int(pr.get("number", 0)),
                    url=pr.get("url", ""),
                    author=(author.get("login") if isinstance(author, dict) else str(author)) or "",
                    head=pr.get("headRefName", ""),
                    draft=bool(pr.get("isDraft")),
                )
            )
    return claims


def own_claim(claims: dict[str, list[Claim]], job: Job, me: str) -> Claim | None:
    for c in claims.get(job.id, []):
        if c.author.lower() == me.lower() and c.head == job.branch:
            return c
    return None


def select_jobs(
    jobs: list[Job],
    claims: dict[str, list[Claim]],
    me: str | None,
    skip_ids: set[str] = frozenset(),
    limit: int | None = None,
) -> list[Job]:
    """Jobs nobody else has claimed, highest priority first; our own open claims count as ours."""
    out = []
    for j in sorted(jobs, key=order):
        if j.id in skip_ids:
            continue
        cs = claims.get(j.id, [])
        if cs and not (me and own_claim(claims, j, me)):
            continue
        out.append(j)
        if limit is not None and len(out) >= limit:
            break
    return out


def claim_body(job: Job) -> str:
    return (
        f"every-nation-job: {job.id}\n\n"
        "This draft pull request claims the job above so that other volunteers skip it. "
        "A volunteer is translating it with lumenary-every-nation, using Claude through their own "
        "Claude subscription. When the AI draft is ready this pull request will be filled and marked "
        "ready for review by a language expert; if the volunteer gives up, it will be closed.\n\n"
        "Maintainers: a draft that has not changed for a long time can be closed to release the job.\n"
    )
