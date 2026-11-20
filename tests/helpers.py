"""Shared helpers for the tests: the fixture repository, a job list for it, and fake binaries."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIXTURE_REPO = os.path.join(HERE, "fixtures", "mini-repo")
FAKES = os.path.join(HERE, "fakes")

sys.path.insert(0, ROOT)

from every_nation import mdx  # noqa: E402


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def fixture(rel: str) -> str:
    return read(os.path.join(FIXTURE_REPO, rel))


def jobs_for(repo: str, locale: str = "es") -> dict:
    """A jobs.json for the fixture repository, as the main repository would publish it."""
    lesson = read(os.path.join(repo, "content/math/lessons/demo/en.mdx"))
    course_lesson = read(os.path.join(repo, "content/cs/lessons/hello/lesson.mdx"))
    course = read(os.path.join(repo, "content/cs/course.json"))
    return {
        "version": 1,
        "generatedAt": "2026-11-20T10:00:00Z",
        "commit": "0" * 40,
        "locales": [locale],
        "jobs": [
            {
                "id": f"math-lesson/demo/{locale}",
                "kind": "math-lesson",
                "locale": locale,
                "unit": "demo",
                "source": {"lesson": "content/math/lessons/demo/en.mdx", "exercises": "content/math/lessons/demo/exercises.json"},
                "target": {"lesson": f"content/math/lessons/demo/{locale}.mdx", "exercises": f"content/math/lessons/demo/exercises.{locale}.json"},
                "sourceHash": mdx.body_hash(lesson),
                "reason": "missing",
                "priority": 10,
                "words": 200,
                "glossary": f"content/registry/glossaries/{locale}.json",
            },
            {
                "id": f"course-lesson/cs/hello/{locale}",
                "kind": "course-lesson",
                "locale": locale,
                "unit": "cs/hello",
                "source": {"lesson": "content/cs/lessons/hello/lesson.mdx", "exercises": "content/cs/lessons/hello/exercises.json"},
                "target": {"lesson": f"content/cs/lessons/hello/lesson.{locale}.mdx", "exercises": f"content/cs/lessons/hello/exercises.{locale}.json"},
                "sourceHash": mdx.body_hash(course_lesson),
                "reason": "missing",
                "priority": 20,
                "words": 80,
                "glossary": f"content/registry/glossaries/{locale}.json",
            },
            {
                "id": f"course/cs/{locale}",
                "kind": "course",
                "locale": locale,
                "unit": "cs",
                "source": {"course": "content/cs/course.json"},
                "target": {"course": f"content/cs/course.{locale}.json"},
                "sourceHash": mdx.short_hash(course),
                "reason": "missing",
                "priority": 30,
                "words": 60,
            },
            {
                "id": f"ui/{locale}",
                "kind": "ui",
                "locale": locale,
                "unit": "messages",
                "source": {"messages": "src/i18n/messages/en.json"},
                "target": {"messages": f"src/i18n/messages/{locale}.json"},
                "sourceHash": "abcdefabcdef",
                "reason": "missing",
                "priority": 40,
                "words": 20,
                "keys": ["nav.lessons", "lesson.fallback"],
            },
            {
                "id": f"glossary/{locale}",
                "kind": "glossary",
                "locale": locale,
                "unit": "glossary",
                "source": {"glossary": "content/registry/glossaries/en.json"},
                "target": {"glossary": f"content/registry/glossaries/{locale}.json"},
                "sourceHash": "abcdefabcdef",
                "reason": "missing",
                "priority": 50,
                "words": 5,
                "terms": ["function"],
            },
            {"id": "future/thing/es", "kind": "video-subtitles", "locale": "es", "unit": "x", "sourceHash": "abcdefabcdef", "reason": "missing"},
        ],
    }


def git(cwd: str, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def make_git_repo(tmp: str) -> tuple[str, str, str]:
    """A working copy of the fixture, plus bare 'upstream' and 'fork' repositories cloned from it."""
    work = os.path.join(tmp, "work")
    shutil.copytree(FIXTURE_REPO, work)
    git(work, "init", "--quiet", "-b", "main")
    git(work, "-c", "user.name=Test", "-c", "user.email=test@example.org", "add", ".")
    git(work, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "--quiet", "-m", "fixture")
    upstream = os.path.join(tmp, "upstream.git")
    fork = os.path.join(tmp, "fork.git")
    subprocess.run(["git", "clone", "--quiet", "--bare", work, upstream], check=True)
    subprocess.run(["git", "clone", "--quiet", "--bare", work, fork], check=True)
    return work, upstream, fork


def fake_env(tmp: str, **extra: str) -> dict[str, str]:
    """Environment for running the CLI with the fake `claude` and `gh` first on PATH."""
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("ANTHROPIC_") or k.startswith("CLAUDE_CODE_USE_") or k == "CLAUDE_CODE_OAUTH_TOKEN":
            del env[k]
    env["PATH"] = FAKES + os.pathsep + env.get("PATH", "")
    env["EVERY_NATION_STATE_DIR"] = os.path.join(tmp, "state")
    env["EVERY_NATION_CACHE_DIR"] = os.path.join(tmp, "cache")
    env["FAKE_CLAUDE_LOG"] = os.path.join(tmp, "claude-calls.jsonl")
    env["GIT_AUTHOR_NAME"] = env["GIT_COMMITTER_NAME"] = "Volunteer"
    env["GIT_AUTHOR_EMAIL"] = env["GIT_COMMITTER_EMAIL"] = "volunteer@example.org"
    env["PYTHONPATH"] = ROOT
    env.update(extra)
    return env


def run_cli(args: list[str], env: dict[str, str], cwd: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "every_nation", *args], env=env, cwd=cwd or ROOT, capture_output=True, text=True, timeout=300)


def claude_calls(tmp: str) -> list[dict]:
    p = os.path.join(tmp, "claude-calls.jsonl")
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]
