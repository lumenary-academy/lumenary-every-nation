"""GitHub and git, through the volunteer's own `gh` and `git`.

Every pull request is opened from the volunteer's fork, with their GitHub
account. Bodies are passed on standard input, never through a shell.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from typing import Any, Callable

from .jobs import UPSTREAM, upstream_url

Runner = Callable[..., subprocess.CompletedProcess]


class CommandError(RuntimeError):
    pass


def _run(runner: Runner, args: list[str], cwd: str | None = None, input: str | None = None, check: bool = True, timeout: int = 600) -> subprocess.CompletedProcess:
    try:
        proc = runner(args, cwd=cwd, input=input, capture_output=True, text=True, timeout=timeout, env={**os.environ, "GH_PROMPT_DISABLED": "1", "GIT_TERMINAL_PROMPT": "0"})
    except FileNotFoundError as e:
        raise CommandError(f"{args[0]} is not installed or not on PATH") from e
    except subprocess.TimeoutExpired as e:
        raise CommandError(f"{' '.join(args[:3])} … did not finish in {timeout} seconds") from e
    if check and proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or "").strip()
        raise CommandError(f"{' '.join(args[:4])} … failed: {msg[:500]}")
    return proc


@dataclass
class PullRequest:
    number: int
    url: str


class GitHub:
    def __init__(self, runner: Runner = subprocess.run, gh: str = "gh"):
        self.runner = runner
        self.gh = gh
        self._login: str | None = None

    def run(self, args: list[str], input: str | None = None, check: bool = True) -> str:
        return _run(self.runner, [self.gh, *args], input=input, check=check).stdout

    def logged_in(self) -> bool:
        try:
            return _run(self.runner, [self.gh, "auth", "status"], check=False).returncode == 0
        except CommandError:
            return False

    def login(self) -> str:
        if self._login is None:
            self._login = self.run(["api", "user", "--jq", ".login"]).strip()
            if not self._login:
                raise CommandError("could not find your GitHub login (is gh logged in?)")
        return self._login

    def open_prs(self, repo: str = UPSTREAM) -> list[dict[str, Any]]:
        out = self.run(["pr", "list", "--repo", repo, "--state", "open", "--limit", "1000", "--json", "number,url,body,headRefName,isDraft,author"])
        data = json.loads(out or "[]")
        return data if isinstance(data, list) else []

    def ensure_fork(self, upstream: str = UPSTREAM) -> str:
        """The volunteer's fork of the main repository, created if needed. Returns owner/name."""
        me = self.login()
        name = upstream.split("/")[1]
        proc = _run(self.runner, [self.gh, "api", f"repos/{me}/{name}", "--jq", ".parent.full_name // \"\""], check=False)
        if proc.returncode == 0:
            parent = proc.stdout.strip()
            if parent.lower() != upstream.lower():
                raise CommandError(f"you have a repository {me}/{name} that is not a fork of {upstream}; rename it or fork manually")
            return f"{me}/{name}"
        self.run(["repo", "fork", upstream, "--clone=false", "--default-branch-only"])
        return f"{me}/{name}"

    def create_draft_pr(self, head_branch: str, title: str, body: str, repo: str = UPSTREAM, base: str = "main") -> PullRequest:
        me = self.login()
        out = self.run(["pr", "create", "--repo", repo, "--head", f"{me}:{head_branch}", "--base", base, "--draft", "--title", title, "--body-file", "-"], input=body)
        m = re.search(r"https://github\.com/[^\s]+/pull/(\d+)", out)
        if not m:
            raise CommandError(f"could not read the pull request URL from gh: {out.strip()[:200]}")
        return PullRequest(int(m.group(1)), m.group(0))

    def edit_pr(self, number: int, title: str, body: str, repo: str = UPSTREAM) -> None:
        self.run(["pr", "edit", str(number), "--repo", repo, "--title", title, "--body-file", "-"], input=body)

    def mark_ready(self, number: int, repo: str = UPSTREAM) -> None:
        self.run(["pr", "ready", str(number), "--repo", repo])

    def close_pr(self, number: int, comment: str, repo: str = UPSTREAM) -> None:
        self.run(["pr", "comment", str(number), "--repo", repo, "--body-file", "-"], input=comment, check=False)
        self.run(["pr", "close", str(number), "--repo", repo], check=False)

    def pr_state(self, number: int, repo: str = UPSTREAM) -> str:
        out = self.run(["pr", "view", str(number), "--repo", repo, "--json", "state", "--jq", ".state"], check=False)
        return out.strip()

    def accepted_corrections(self, repo: str) -> list[dict[str, Any]]:
        out = self.run(["issue", "list", "--repo", repo, "--state", "open", "--label", "correction-accepted", "--limit", "200", "--json", "number,title,body,labels,url"])
        data = json.loads(out or "[]")
        return data if isinstance(data, list) else []


class Checkout:
    """The cached clone of the volunteer's fork (or, for --dry-run, of the main repository)."""

    def __init__(self, path: str, runner: Runner = subprocess.run):
        self.path = path
        self.runner = runner

    def git(self, *args: str, check: bool = True, input: str | None = None) -> str:
        return _run(self.runner, ["git", *args], cwd=self.path, input=input, check=check).stdout

    def exists(self) -> bool:
        return os.path.isdir(os.path.join(self.path, ".git"))

    def clone_fork(self, gh: GitHub, fork: str) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        _run(self.runner, [gh.gh, "repo", "clone", fork, self.path, "--", "--filter=blob:none"], timeout=3600)
        self.ensure_upstream()

    def clone_readonly(self, url: str | None = None) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        _run(self.runner, ["git", "clone", "--quiet", "--filter=blob:none", url or upstream_url(), self.path], timeout=3600)
        self.ensure_upstream()

    def ensure_upstream(self, url: str | None = None) -> None:
        remotes = self.git("remote").split()
        if "upstream" not in remotes:
            self.git("remote", "add", "upstream", url or upstream_url())

    def sync(self) -> str:
        """Fetch upstream main. Returns its commit."""
        self.git("fetch", "--quiet", "upstream", "main")
        return self.git("rev-parse", "upstream/main").strip()

    def clean(self) -> None:
        self.git("reset", "--quiet", "--hard")
        self.git("clean", "-fdq")

    def start_branch(self, branch: str, base: str = "upstream/main") -> None:
        self.clean()
        self.git("checkout", "--quiet", "-B", branch, base)

    def checkout_detached(self, base: str = "upstream/main") -> None:
        self.clean()
        self.git("checkout", "--quiet", "--detach", base)

    def commit_empty(self, message: str) -> None:
        self.git("commit", "--quiet", "--allow-empty", "-F", "-", input=message)

    def commit_files(self, paths: list[str], message: str, base: str = "upstream/main") -> None:
        """Replace the branch's commits with one commit holding `paths`."""
        self.git("reset", "--quiet", "--soft", base)
        self.git("reset", "--quiet")
        self.git("add", "--", *paths)
        self.git("commit", "--quiet", "-F", "-", input=message)

    def push(self, branch: str, force: bool = False) -> None:
        """Push to the volunteer's own fork. Branches named every-nation/… belong to this tool."""
        args = ["push", "--quiet", "origin", f"HEAD:refs/heads/{branch}"]
        if force:
            args.insert(1, "--force")
        self.git(*args)

    def delete_remote_branch(self, branch: str) -> None:
        self.git("push", "--quiet", "origin", "--delete", branch, check=False)

    def abspath(self, rel: str) -> str:
        full = os.path.realpath(os.path.join(self.path, rel))
        root = os.path.realpath(self.path)
        if not full.startswith(root + os.sep):
            raise CommandError(f"path escapes the repository: {rel}")
        return full

    def read(self, rel: str) -> str | None:
        p = self.abspath(rel)
        if not os.path.exists(p):
            return None
        with open(p, encoding="utf-8") as f:
            return f.read()

    def write(self, rel: str, text: str) -> None:
        p = self.abspath(rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def is_dir(self, rel: str) -> bool:
        return os.path.isdir(self.abspath(rel))
