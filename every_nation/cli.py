"""The `every-nation` command."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from typing import Callable

from . import __version__, jobs as jobs_mod, mdx
from .claude import (
    API_WARNING,
    Claude,
    ClaudeAuthError,
    ClaudeError,
    NotSubscriptionLogin,
    UsageLimitReached,
    auth_status,
    refusal_message,
    sanitize_env,
)
from .github import Checkout, CommandError, GitHub
from .jobs import CORRECTIONS_REPO, UPSTREAM, Job, JobsError
from .revise import Correction, correction_from_issue, locate, revise, revise_job, revise_pr_body
from .state import State, cache_dir, state_dir
from .translate import Abandon, Memo
from .work import AlreadyDone, BoardBehind, check_up_to_date, commit_message, do_job, language_for, make_pipeline, pr_body, write_outputs

HONESTY = (
    "every-nation makes AI drafts of translations with Claude, through your own Claude subscription. "
    "Every draft is opened as a pull request marked machine-draft; none of it should be relied on "
    "until a language expert has reviewed it."
)


def say(msg: str = "") -> None:
    print(msg, flush=True)


def local_time(dt: datetime) -> str:
    return dt.astimezone().strftime("%a %d %b %H:%M %Z").strip()


def claude_binary(args: argparse.Namespace) -> str:
    return getattr(args, "claude", None) or os.environ.get("EVERY_NATION_CLAUDE") or "claude"


# ---------------------------------------------------------------------------
# Preflight
# ---------------------------------------------------------------------------


def check_claude(args: argparse.Namespace, runner=subprocess.run) -> bool:
    """Warn about credential variables and refuse unless the subscription login will be used."""
    sanitized = sanitize_env()
    for w in sanitized.warnings():
        say(f"warning: {w}")
    status = auth_status(claude_binary(args), sanitized.env, runner)
    if not status.ok:
        say(refusal_message(status))
        return False
    return True


def safe_name(job_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", job_id)


def memo_for(job: Job) -> Memo:
    return Memo(os.path.join(cache_dir(), "work", f"{safe_name(job.id)}-{job.source_hash or 'revise'}.json"))


def limit_message(e: UsageLimitReached) -> str:
    when = f" It resets at {local_time(e.resets_at)}." if e.resets_at else " The message did not say when it resets; try again later."
    return f"Claude usage limit reached: {e.message}.{when} Stopping cleanly; run `every-nation run` again after the reset to finish."


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------


def cmd_doctor(args: argparse.Namespace) -> int:
    ok = True

    def line(good: bool | None, text: str) -> None:
        mark = {True: "ok  ", False: "FAIL", None: "warn"}[good]
        say(f"[{mark}] {text}")

    say(f"lumenary-every-nation {__version__}")
    say(HONESTY)
    say()
    say(f"Note: {API_WARNING}")
    say()
    line(sys.version_info >= (3, 10), f"Python {sys.version.split()[0]}")
    for tool, hint in (("git", "install git"), ("gh", "install the GitHub CLI: https://cli.github.com"), (claude_binary(args), "install Claude Code: https://docs.claude.com/en/docs/claude-code")):
        path = shutil.which(tool)
        line(bool(path), f"{tool}: {path or 'not found — ' + hint}")
        ok &= bool(path)
    gh = GitHub()
    if shutil.which("gh"):
        if gh.logged_in():
            try:
                line(True, f"gh is logged in as {gh.login()}")
            except CommandError as e:
                line(False, f"gh: {e}")
                ok = False
        else:
            line(False, "gh is not logged in: run `gh auth login`")
            ok = False
    sanitized = sanitize_env()
    if sanitized.removed:
        for w in sanitized.warnings():
            line(None, w)
    else:
        line(True, "no API keys or other credential variables are set")
    if shutil.which(claude_binary(args)):
        try:
            ver = subprocess.run([claude_binary(args), "--version"], capture_output=True, text=True, timeout=60, env=sanitized.env).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            ver = "unknown version"
        line(True, f"Claude Code {ver}")
        status = auth_status(claude_binary(args), sanitized.env)
        if status.ok:
            sub = f" ({status.subscription} plan)" if status.subscription else ""
            line(True, f"Claude Code uses your claude.ai subscription login{sub}")
        else:
            line(False, refusal_message(status).replace("\n\n", "\n       "))
            ok = False
    if not args.offline:
        try:
            board = jobs_mod.load_board(args.jobs)
            line(True, f"job list: {len(board.jobs)} jobs (generated {board.generated_at or 'at an unknown time'})")
        except JobsError as e:
            line(None, f"job list: {e}")
    line(True, f"state: {state_dir()}; cache: {cache_dir()}")
    say()
    say("Ready." if ok else "Not ready: fix the problems marked FAIL, then run `every-nation doctor` again.")
    return 0 if ok else 1


# ---------------------------------------------------------------------------
# jobs
# ---------------------------------------------------------------------------


def cmd_jobs(args: argparse.Namespace) -> int:
    try:
        board = jobs_mod.load_board(args.jobs)
    except JobsError as e:
        say(f"error: {e}")
        return 1
    selected = jobs_mod.filter_jobs(board.jobs, args.lang, args.kind)
    claims: dict = {}
    gh = GitHub()
    have_claims = False
    if shutil.which("gh") and gh.logged_in():
        try:
            claims = jobs_mod.parse_claims(gh.open_prs())
            have_claims = True
        except CommandError as e:
            say(f"(could not list claims: {e})")
    say(f"{len(selected)} jobs" + (f" for {', '.join(args.lang)}" if args.lang else "") + f" (job list generated {board.generated_at or '?'} from {board.commit[:12] or '?'})")
    if board.skipped:
        say(f"{len(board.skipped)} jobs skipped as unsupported or malformed")
    if not have_claims:
        say("(log in with `gh auth login` to see which jobs are claimed)")
    say(f"{'PRI':>5}  {'KIND':<14} {'LOCALE':<8} {'REASON':<8} {'WORDS':>6}  UNIT{'':<26} CLAIMED BY")
    unclaimed = 0
    for j in selected[: args.limit]:
        cs = claims.get(j.id, [])
        who = ", ".join(f"#{c.number} {c.author}" for c in cs) if cs else ""
        unclaimed += not cs
        say(f"{j.priority:>5}  {j.kind:<14} {j.locale:<8} {j.reason:<8} {j.words:>6}  {j.unit:<30} {who}")
    if len(selected) > args.limit:
        say(f"… {len(selected) - args.limit} more (use --limit)")
    return 0


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


def cmd_status(args: argparse.Namespace) -> int:
    st = State()
    say(f"State: {st.path}")
    say(f"Finished: {len(st.finished)} AI drafts submitted from this computer (each needs review by a language expert).")
    for f in st.finished[-10:]:
        say(f"  {f.get('at', '')}  {f['job']}  {f.get('url', '')}")
    if st.unfinished:
        say(f"Unfinished: {len(st.unfinished)} (run `every-nation run` to resume; their draft pull requests keep them claimed)")
        for job_id, u in st.unfinished.items():
            say(f"  {job_id}  {u.get('url', '')}  {u.get('reason', '')}")
    if st.abandoned:
        say(f"Abandoned: {len(st.abandoned)} (the translation could not be validated and was not submitted)")
        for a in st.abandoned[-5:]:
            say(f"  {a.get('at', '')}  {a['job']}: {a.get('reason', '')[:120]}")
    until = st.limit_until()
    if until:
        say(f"Usage limit: reached; resets at {local_time(until)}.")
    elif st.data.get("limit"):
        say(f"Last usage limit message: {st.data['limit'].get('message')}")
    return 0


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------


class Session:
    """What a run needs: Claude, GitHub, the checkout and the state."""

    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.state = State()
        self.claude = Claude(binary=claude_binary(args), model=args.model)
        self.gh = GitHub()
        self.checkout: Checkout | None = None
        self.commit = ""

    def prepare_fork(self) -> None:
        fork = self.gh.ensure_fork(UPSTREAM)
        path = os.path.join(cache_dir(), "fork")
        self.checkout = Checkout(path)
        if not self.checkout.exists():
            say(f"Cloning your fork {fork} into {path} (first run only)…")
            self.checkout.clone_fork(self.gh, fork)
        self.checkout.ensure_upstream()

    def prepare_readonly(self) -> None:
        if self.args.repo_dir:
            self.checkout = Checkout(os.path.abspath(self.args.repo_dir))
            if not os.path.isdir(self.checkout.path):
                raise CommandError(f"{self.checkout.path} is not a directory")
            return
        path = os.path.join(cache_dir(), "upstream")
        self.checkout = Checkout(path)
        if not self.checkout.exists():
            say(f"Cloning {UPSTREAM} into {path} (first run only)…")
            self.checkout.clone_readonly()
        self.commit = self.checkout.sync()
        self.checkout.checkout_detached()


def _board_jobs(args: argparse.Namespace) -> list[Job] | None:
    try:
        board = jobs_mod.load_board(args.jobs)
    except JobsError as e:
        say(f"error: {e}")
        return None
    if board.skipped:
        say(f"({len(board.skipped)} jobs in the list are of a kind this version does not support, or malformed; skipped)")
    return jobs_mod.filter_jobs(board.jobs, args.lang, args.kind)


def cmd_run(args: argparse.Namespace) -> int:
    say(HONESTY)
    st = State()
    until = st.limit_until()
    if until and not args.ignore_limit:
        say(f"Your Claude usage limit was reached earlier; it resets at {local_time(until)}. Run again after that.")
        return 0
    if not check_claude(args):
        return 2
    candidates = _board_jobs(args)
    if candidates is None:
        return 1
    if not candidates:
        say("No jobs match. Nothing to do.")
        return 0
    if args.dry_run:
        return _dry_run(args, candidates)
    if not shutil.which("gh") or not GitHub().logged_in():
        say("error: the GitHub CLI `gh` must be installed and logged in (`gh auth login`); pull requests are opened from your own account.")
        return 2
    return _real_run(args, candidates)


def _dry_run(args: argparse.Namespace, candidates: list[Job]) -> int:
    s = Session(args)
    try:
        s.prepare_readonly()
    except CommandError as e:
        say(f"error: {e}")
        return 1
    out_dir = os.path.abspath(args.out)
    say(f"Dry run: translating into {out_dir}; nothing is claimed and no pull request is opened. This still uses your Claude subscription.")
    done = 0
    try:
        for job in candidates:
            if done >= args.max_jobs:
                break
            say(f"\n{job.id} ({job.reason}, {job.words} words)")
            try:
                check_up_to_date(job, s.checkout.read)
            except (AlreadyDone, BoardBehind) as e:
                say(f"  skipped: {e}")
                continue
            except Abandon as e:
                say(f"  skipped: {e.reason}")
                continue
            pipeline = make_pipeline(job, s.checkout.read, s.claude, memo_for(job), lambda m: say(m))
            try:
                outcome = do_job(job, s.checkout.read, pipeline)
            except Abandon as e:
                say(f"  abandoned: {e.reason}")
                if e.report:
                    say(e.report.summary())
                continue
            for p in write_outputs(out_dir, outcome.files):
                say(f"  wrote {p}")
            say("  validation:")
            say(outcome.report.summary())
            if outcome.notes.missing_terms:
                say("  terms not in the glossary: " + "; ".join(f"{m['english']} → {m['provisional']}" for m in outcome.notes.missing_terms[:10]))
            done += 1
    except UsageLimitReached as e:
        s.state.set_limit(e.message, e.resets_at)
        say(limit_message(e))
    except (ClaudeAuthError, ClaudeError) as e:
        say(f"error from Claude Code: {e}")
        return 1
    finally:
        s.claude.close()
    say(f"\nDry run finished: {done} job(s) translated and validated locally, {s.claude.calls} Claude Code calls.")
    return 0


def _resume_order(candidates: list[Job], st: State) -> list[Job]:
    mine = [j for j in candidates if j.id in st.unfinished]
    return mine + [j for j in candidates if j.id not in st.unfinished]


def _abandon_claim(s: Session, job: Job, pr_number: int | None, reason: str, details: str = "") -> None:
    if pr_number:
        s.gh.close_pr(
            pr_number,
            f"Closing this draft: lumenary-every-nation could not produce a translation that passes validation, so nothing was submitted.\n\nReason: {reason}\n\n{details}".strip() + "\n\nThe job is free for another attempt.",
        )
        if s.checkout:
            s.checkout.delete_remote_branch(job.branch)


def _real_run(args: argparse.Namespace, candidates: list[Job]) -> int:
    s = Session(args)
    st = s.state
    try:
        s.prepare_fork()
        me = s.gh.login()
    except CommandError as e:
        say(f"error: {e}")
        return 1
    hashes = {j.id: j.source_hash for j in candidates}
    skip = st.abandoned_ids(hashes)
    done = 0
    try:
        for job in _resume_order(candidates, st):
            if done >= args.max_jobs:
                break
            if job.id in skip:
                continue
            claims = jobs_mod.parse_claims(s.gh.open_prs())
            mine = jobs_mod.own_claim(claims, job, me)
            if claims.get(job.id) and not mine:
                continue
            say(f"\n{job.id} ({job.reason}, {job.words} words)")
            s.commit = s.checkout.sync()
            s.checkout.checkout_detached()
            try:
                check_up_to_date(job, s.checkout.read)
            except (AlreadyDone, BoardBehind) as e:
                say(f"  skipped: {e}")
                if mine:
                    s.gh.close_pr(mine.number, f"Closing: {e}. Nothing to submit.")
                    st.unfinished.pop(job.id, None)
                    st.save()
                continue
            except Abandon as e:
                say(f"  skipped: {e.reason}")
                st.mark_abandoned(job.id, e.reason, sourceHash=job.source_hash)
                continue

            # Claim the job with a draft pull request, unless we already hold it.
            if mine:
                pr_number, pr_url = mine.number, mine.url
                say(f"  resuming your draft {pr_url}")
                s.checkout.start_branch(job.branch)
            else:
                claims = jobs_mod.parse_claims(s.gh.open_prs())
                if claims.get(job.id):
                    say("  someone else claimed it a moment ago; skipping")
                    continue
                s.checkout.start_branch(job.branch)
                s.checkout.commit_empty(f"every-nation: claim {job.id}\n")
                s.checkout.push(job.branch, force=True)
                pr = s.gh.create_draft_pr(job.branch, job.title, jobs_mod.claim_body(job))
                pr_number, pr_url = pr.number, pr.url
                say(f"  claimed with draft {pr_url}")
            st.mark_unfinished(job.id, pr=pr_number, url=pr_url, branch=job.branch, sourceHash=job.source_hash, reason="in progress")

            memo = memo_for(job)
            calls_before = s.claude.calls
            s.claude.models_used = set()
            pipeline = make_pipeline(job, s.checkout.read, s.claude, memo, lambda m: say(m))
            try:
                outcome = do_job(job, s.checkout.read, pipeline)
            except Abandon as e:
                details = e.report.summary() if e.report else ""
                say(f"  abandoned: {e.reason}")
                if details:
                    say(details)
                _abandon_claim(s, job, pr_number, e.reason, "```\n" + details[:3000] + "\n```" if details else "")
                st.mark_abandoned(job.id, e.reason, sourceHash=job.source_hash)
                memo.clear()
                continue

            s.checkout.start_branch(job.branch)
            for rel, text in outcome.files.items():
                s.checkout.write(rel, text)
            s.checkout.commit_files(list(outcome.files), commit_message(job, s.claude.models_used, args.model))
            s.checkout.push(job.branch, force=True)
            language = language_for(s.checkout.read, job.locale)
            s.gh.edit_pr(pr_number, job.title, pr_body(job, outcome, language, s.claude.models_used, args.model, s.claude.calls - calls_before, s.commit))
            s.gh.mark_ready(pr_number)
            st.mark_finished(job.id, pr=pr_number, url=pr_url, sourceHash=job.source_hash, models=sorted(s.claude.models_used))
            memo.clear()
            done += 1
            say(f"  submitted for expert review: {pr_url}")
    except UsageLimitReached as e:
        st.set_limit(e.message, e.resets_at)
        for job_id in list(st.unfinished):
            st.unfinished[job_id]["reason"] = "usage limit reached"
        st.save()
        say("\n" + limit_message(e))
    except KeyboardInterrupt:
        say("\nInterrupted. Any draft pull request stays open as your claim; run `every-nation run` again to resume it, or close it on GitHub to release the job.")
        return 130
    except (ClaudeAuthError, ClaudeError) as e:
        say(f"\nerror from Claude Code: {e}\nAny draft pull request stays open as your claim; run again later to resume.")
        return 1
    except CommandError as e:
        say(f"\nerror: {e}")
        return 1
    finally:
        s.claude.close()
    say(f"\nDone: {done} AI draft(s) submitted as pull requests, using {s.claude.calls} Claude Code calls. They need review by a language expert before anyone relies on them.")
    return 0


# ---------------------------------------------------------------------------
# revise
# ---------------------------------------------------------------------------


def cmd_revise(args: argparse.Namespace) -> int:
    say(HONESTY)
    st = State()
    until = st.limit_until()
    if until and not args.ignore_limit:
        say(f"Your Claude usage limit was reached earlier; it resets at {local_time(until)}. Run again after that.")
        return 0
    if not check_claude(args):
        return 2
    if not shutil.which("gh") or not GitHub().logged_in():
        say("error: the GitHub CLI `gh` must be installed and logged in (`gh auth login`).")
        return 2
    s = Session(args)
    try:
        s.prepare_fork()
        me = s.gh.login()
        issues = s.gh.accepted_corrections(CORRECTIONS_REPO)
    except CommandError as e:
        say(f"error: {e}")
        return 1
    corrections = [c for c in (correction_from_issue(i) for i in issues) if c and (not args.lang or c.locale in args.lang)]
    say(f"{len(corrections)} accepted correction(s)" + (f" for {', '.join(args.lang)}" if args.lang else ""))
    done = 0
    try:
        for c in sorted(corrections, key=lambda c: c.number):
            if done >= args.max_jobs:
                break
            job_id = f"revise/{c.number}"
            if job_id in st.abandoned_ids():
                continue
            claims = jobs_mod.parse_claims(s.gh.open_prs())
            s.commit = s.checkout.sync()
            s.checkout.checkout_detached()
            target = locate(c.page, c.locale, lambda rel: os.path.exists(s.checkout.abspath(rel)))
            if target is None:
                say(f"\n#{c.number}: cannot tell which lesson {c.page!r} is; an expert can fix it by hand.")
                st.mark_abandoned(job_id, "page not recognised")
                continue
            job = revise_job(c, target)
            mine = jobs_mod.own_claim(claims, job, me)
            if claims.get(job.id) and not mine:
                continue
            say(f"\n{job.id}: {c.page}")
            if mine:
                pr_number, pr_url = mine.number, mine.url
            else:
                s.checkout.start_branch(job.branch)
                s.checkout.commit_empty(f"every-nation: claim {job.id}\n")
                s.checkout.push(job.branch, force=True)
                pr = s.gh.create_draft_pr(job.branch, job.title, jobs_mod.claim_body(job) + f"\nRefs {CORRECTIONS_REPO}#{c.number}\n")
                pr_number, pr_url = pr.number, pr.url
                say(f"  claimed with draft {pr_url}")
            st.mark_unfinished(job.id, pr=pr_number, url=pr_url, branch=job.branch, reason="in progress")
            s.checkout.checkout_detached()
            s.claude.models_used = set()
            pipeline = make_pipeline(job, s.checkout.read, s.claude, memo_for(job), lambda m: say(m))
            try:
                result = revise(pipeline, c, target, s.checkout.read)
            except Abandon as e:
                say(f"  not submitted: {e.reason}")
                _abandon_claim(s, job, pr_number, e.reason, e.report.summary() if e.report else "")
                st.mark_abandoned(job.id, e.reason)
                continue
            s.checkout.start_branch(job.branch)
            for rel, text in result.files.items():
                s.checkout.write(rel, text)
            s.checkout.commit_files(list(result.files), commit_message(job, s.claude.models_used, args.model) + f"\nFixes {CORRECTIONS_REPO}#{c.number}\n")
            s.checkout.push(job.branch, force=True)
            s.gh.edit_pr(pr_number, job.title, revise_pr_body(c, job, result, s.claude.models_used, args.model, __version__))
            s.gh.mark_ready(pr_number)
            st.mark_finished(job.id, pr=pr_number, url=pr_url)
            done += 1
            say(f"  submitted for expert review: {pr_url}")
    except UsageLimitReached as e:
        st.set_limit(e.message, e.resets_at)
        say("\n" + limit_message(e))
    except (ClaudeAuthError, ClaudeError, CommandError) as e:
        say(f"\nerror: {e}")
        return 1
    except KeyboardInterrupt:
        say("\nInterrupted. Any draft pull request stays open as your claim.")
        return 130
    finally:
        s.claude.close()
    say(f"\nDone: {done} correction(s) submitted as pull requests for expert review.")
    return 0


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="every-nation",
        description="Donate your own Claude subscription's capacity to translate Lumenary Scientia. " + HONESTY,
    )
    p.add_argument("--version", action="version", version=f"every-nation {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--jobs", metavar="URL_OR_FILE", default=os.environ.get("EVERY_NATION_JOBS"), help="job list (default: the main repository's translation-jobs branch)")

    d = sub.add_parser("doctor", help="check that git, gh and Claude Code are ready, and that Claude Code uses your subscription")
    common(d)
    d.add_argument("--offline", action="store_true", help="do not download the job list")
    d.add_argument("--claude", metavar="PATH", help=argparse.SUPPRESS)
    d.set_defaults(func=cmd_doctor)

    j = sub.add_parser("jobs", help="list open translation jobs")
    common(j)
    j.add_argument("--lang", action="append", metavar="TAG", help="only this language (repeatable), e.g. --lang es")
    j.add_argument("--kind", action="append", choices=jobs_mod.SUPPORTED_KINDS, help="only this kind of job (repeatable)")
    j.add_argument("--limit", type=int, default=30)
    j.set_defaults(func=cmd_jobs)

    r = sub.add_parser("run", help="translate jobs and open pull requests from your fork")
    common(r)
    r.add_argument("--lang", action="append", metavar="TAG", help="only this language (repeatable)")
    r.add_argument("--kind", action="append", choices=jobs_mod.SUPPORTED_KINDS, help="only this kind of job (repeatable)")
    r.add_argument("--max-jobs", type=int, default=1, metavar="N", help="stop after N jobs (default 1)")
    r.add_argument("--model", help="Claude model alias or name to pass to Claude Code (default: your Claude Code default)")
    r.add_argument("--dry-run", action="store_true", help="translate into a local folder and validate; claim nothing and open no pull request")
    r.add_argument("--out", default="every-nation-dry-run", help="dry run: output folder (default ./every-nation-dry-run)")
    r.add_argument("--repo-dir", help="dry run: read the English from this checkout of the main repository instead of a cached clone")
    r.add_argument("--ignore-limit", action="store_true", help="try even if a usage limit was recorded as not yet reset")
    r.add_argument("--claude", metavar="PATH", help=argparse.SUPPRESS)
    r.set_defaults(func=cmd_run)

    v = sub.add_parser("revise", help="apply corrections accepted by language experts and open pull requests")
    v.add_argument("--lang", action="append", metavar="TAG", help="only this language (repeatable)")
    v.add_argument("--max-jobs", type=int, default=1, metavar="N")
    v.add_argument("--model")
    v.add_argument("--ignore-limit", action="store_true")
    v.add_argument("--claude", metavar="PATH", help=argparse.SUPPRESS)
    v.set_defaults(func=cmd_revise)

    s = sub.add_parser("status", help="show what this computer has done: finished, unfinished, usage limits")
    s.set_defaults(func=cmd_status)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except NotSubscriptionLogin as e:
        say(str(e))
        return 2
    except KeyboardInterrupt:
        say("\nInterrupted.")
        return 130
