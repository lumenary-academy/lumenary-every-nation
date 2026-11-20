"""Running Claude Code in print mode, as the volunteer, with their subscription login.

This module is the only place that starts ``claude``. It:

- removes every environment variable that would make Claude Code use something
  other than the volunteer's own claude.ai subscription login (API keys, auth
  tokens, cloud providers, OAuth tokens, profiles, gateways);
- refuses to run unless ``claude auth status`` reports ``"authMethod": "claude.ai"``;
- runs ``claude -p`` with no tools at all, no MCP servers, no session saved,
  in an empty working directory, and JSON output;
- recognises usage limits ("You've hit your session limit · resets 3:45pm")
  and stops cleanly.

It never reads, stores or forwards any credential.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

API_WARNING = (
    "Do not use an Anthropic API key for this. The API bills per token, and translating a whole "
    "curriculum can cost far more than people expect. lumenary-every-nation is designed only for "
    "the Claude subscription (Pro or Max) you already pay for, used through Claude Code's own "
    "claude.ai login on your own computer."
)

# Variables that select a credential other than the subscription login, in Claude Code's
# order of precedence (cloud providers, auth token, API key, OAuth token, profiles).
CREDENTIAL_VARS = (
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_API_KEY",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "ANTHROPIC_PROFILE",
    "ANTHROPIC_FEDERATION_RULE_ID",
    "ANTHROPIC_ORGANIZATION_ID",
)
API_VARS = frozenset({"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"})
# Also removed: anything else that could route requests elsewhere (base URLs, gateways,
# custom headers) or pick another provider.
STRIP_PREFIXES = ("ANTHROPIC_", "CLAUDE_CODE_USE_")
STRIP_EXTRA = ("AWS_BEARER_TOKEN_BEDROCK", "CLAUDE_CODE_OAUTH_REFRESH_TOKEN")


@dataclass
class SanitizedEnv:
    env: dict[str, str]
    removed: list[str]

    @property
    def removed_credentials(self) -> list[str]:
        return [v for v in self.removed if v in CREDENTIAL_VARS or v in STRIP_EXTRA]

    @property
    def removed_api(self) -> list[str]:
        return [v for v in self.removed if v in API_VARS]

    def warnings(self) -> list[str]:
        out = []
        if self.removed_api:
            out.append(
                f"{', '.join(self.removed_api)} is set in your environment. {API_WARNING} "
                "every-nation removes it from the environment of the Claude Code it starts, so that "
                "only your subscription login can be used."
            )
        other = [v for v in self.removed_credentials if v not in API_VARS]
        if other:
            out.append(
                f"{', '.join(other)} is set. It would make Claude Code use another credential or "
                "provider; every-nation removes it for its own Claude Code runs."
            )
        rest = [v for v in self.removed if v not in self.removed_credentials]
        if rest:
            out.append(f"Also removed for every-nation's Claude Code runs: {', '.join(rest)}.")
        return out


def sanitize_env(env: dict[str, str] | None = None) -> SanitizedEnv:
    """A copy of `env` without any variable that could select a non-subscription credential."""
    src = dict(os.environ if env is None else env)
    removed = []
    for name in sorted(src):
        if name in CREDENTIAL_VARS or name in STRIP_EXTRA or name.startswith(STRIP_PREFIXES):
            removed.append(name)
    for name in removed:
        del src[name]
    return SanitizedEnv(src, removed)


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------


class NotSubscriptionLogin(RuntimeError):
    """Claude Code is not logged in with a claude.ai subscription."""


@dataclass
class AuthStatus:
    logged_in: bool
    method: str | None
    subscription: str | None
    raw_error: str = ""

    @property
    def ok(self) -> bool:
        return self.logged_in and self.method == "claude.ai"


Runner = Callable[..., subprocess.CompletedProcess]


def auth_status(claude_bin: str, env: dict[str, str], runner: Runner = subprocess.run) -> AuthStatus:
    """Ask Claude Code how it would authenticate, with the sanitised environment."""
    try:
        proc = runner(
            [claude_bin, "auth", "status"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        return AuthStatus(False, None, None, "claude is not installed or not on PATH")
    except subprocess.TimeoutExpired:
        return AuthStatus(False, None, None, "claude auth status did not answer within 60 seconds")
    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    logged_in = proc.returncode == 0 and bool(data.get("loggedIn", proc.returncode == 0))
    return AuthStatus(
        logged_in,
        data.get("authMethod"),
        data.get("subscriptionType"),
        "" if proc.returncode == 0 else (proc.stderr or proc.stdout or "").strip()[:300],
    )


def refusal_message(status: AuthStatus) -> str:
    if not status.logged_in:
        how = "Claude Code is not logged in"
        if status.raw_error:
            how += f" ({status.raw_error})"
    else:
        how = f"Claude Code would authenticate with {status.method or 'an unknown method'!r}, not your claude.ai subscription"
    return (
        f"Refusing to run: {how}.\n\n"
        f"{API_WARNING}\n\n"
        "To fix it: run `claude auth login` (or `/login` inside Claude Code) and sign in with the "
        "Claude Pro or Max account that is yours. If you use an `apiKeyHelper` in your Claude Code "
        "settings, or a cloud provider, every-nation cannot be used with that configuration. "
        "Then run `every-nation doctor` again."
    )


def require_subscription(claude_bin: str, env: dict[str, str], runner: Runner = subprocess.run) -> AuthStatus:
    status = auth_status(claude_bin, env, runner)
    if not status.ok:
        raise NotSubscriptionLogin(refusal_message(status))
    return status


# ---------------------------------------------------------------------------
# Usage limits
# ---------------------------------------------------------------------------

LIMIT_RE = re.compile(r"You(?:'|’)ve hit your\b[^\n]*", re.I)
LEGACY_LIMIT_RE = re.compile(r"Claude AI usage limit reached\|(\d{9,})")
AUTH_ERROR_RE = re.compile(
    r"(invalid api key|please run /login|not logged in|oauth token (has )?expired|authentication_error|"
    r"credit balance is too low|organization has been disabled)",
    re.I,
)

_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_WEEKDAYS = {d: i for i, d in enumerate(["mon", "tue", "wed", "thu", "fri", "sat", "sun"])}


class UsageLimitReached(RuntimeError):
    def __init__(self, message: str, resets_at: datetime | None):
        super().__init__(message)
        self.message = message
        self.resets_at = resets_at


class ClaudeAuthError(RuntimeError):
    pass


class ClaudeError(RuntimeError):
    pass


def parse_reset(text: str, now: datetime | None = None) -> datetime | None:
    """Parse the reset time in a usage-limit message. Returns an aware datetime, or None."""
    m = re.search(r"resets?\s+(?:at\s+)?(.+)", text, re.I)
    if not m:
        return None
    when = m.group(1).strip().rstrip(".")
    tz: Any = None
    tzm = re.search(r"\(([A-Za-z_]+(?:/[A-Za-z_+-]+)+|UTC)\)", when)
    if tzm:
        try:
            from zoneinfo import ZoneInfo

            tz = ZoneInfo(tzm.group(1))
        except Exception:
            tz = None
        when = when[: tzm.start()].strip()
    if tz is None:
        tz = (now or datetime.now().astimezone()).tzinfo
    current = (now or datetime.now(timezone.utc)).astimezone(tz)
    tm = re.search(r"(\d{1,2})(?::(\d{2}))?\s*([ap]\.?m\.?)?\s*$", when, re.I)
    if not tm:
        return None
    hour, minute = int(tm.group(1)), int(tm.group(2) or 0)
    ampm = (tm.group(3) or "").lower().replace(".", "")
    if ampm == "pm" and hour != 12:
        hour += 12
    elif ampm == "am" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        return None
    prefix = when[: tm.start()].strip().rstrip(",").strip()
    prefix = re.sub(r"\bat$", "", prefix).strip().rstrip(",")
    day = current.date()
    explicit = False
    dm = re.search(r"([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})", prefix)
    if dm and dm.group(1).lower() in _MONTHS:
        month, dom = _MONTHS[dm.group(1).lower()], int(dm.group(2))
        try:
            day = day.replace(month=month, day=dom)
        except ValueError:
            return None
        if day < current.date() - timedelta(days=1):
            day = day.replace(year=day.year + 1)
        explicit = True
    else:
        wm = re.search(r"\b([A-Za-z]{3})[a-z]*\b", prefix)
        if wm and wm.group(1).lower() in _WEEKDAYS:
            delta = (_WEEKDAYS[wm.group(1).lower()] - current.weekday()) % 7
            day = day + timedelta(days=delta)
            explicit = True
        elif prefix.lower() == "tomorrow":
            day = day + timedelta(days=1)
            explicit = True
    result = datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)
    if not explicit and result <= current:
        result += timedelta(days=1)
    elif explicit and result <= current and dm is None:
        result += timedelta(days=7)
    return result.astimezone(timezone.utc)


def detect_limit(texts: list[str], failed: bool, now: datetime | None = None) -> UsageLimitReached | None:
    """Find a usage-limit message. `failed` is True when the run did not succeed."""
    for t in texts:
        if not t:
            continue
        lm = LEGACY_LIMIT_RE.search(t)
        if lm:
            return UsageLimitReached("Claude usage limit reached", datetime.fromtimestamp(int(lm.group(1)), timezone.utc))
        m = LIMIT_RE.search(t)
        if m and (failed or t.lstrip().startswith(m.group(0)[:10])):
            msg = m.group(0).strip().strip('"')
            return UsageLimitReached(msg, parse_reset(msg, now))
    return None


# ---------------------------------------------------------------------------
# claude -p
# ---------------------------------------------------------------------------


@dataclass
class ClaudeResult:
    text: str
    structured: Any
    model: str | None
    session_id: str | None
    cost_estimate_usd: float | None
    raw: dict = field(default_factory=dict)


def _extract_json(text: str) -> Any:
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    m = re.search(r"```(?:json)?\s*\n(.*?)\n```", text, re.S)
    if m:
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            pass
    return None


class Claude:
    """Runs `claude -p` as a subprocess. Never uses the Claude Agent SDK."""

    def __init__(
        self,
        binary: str = "claude",
        model: str | None = None,
        env: dict[str, str] | None = None,
        runner: Runner = subprocess.run,
        timeout: int = 1800,
        supports_json_schema: bool | None = None,
    ):
        self.binary = binary
        self.model = model
        self.sanitized = sanitize_env(env)
        self.runner = runner
        self.timeout = timeout
        self._schema = supports_json_schema
        self.calls = 0
        self.models_used: set[str] = set()
        self.cost_estimate_usd = 0.0
        self._workdir = tempfile.mkdtemp(prefix="every-nation-claude-")

    @property
    def env(self) -> dict[str, str]:
        return self.sanitized.env

    def supports_json_schema(self) -> bool:
        if self._schema is None:
            try:
                proc = self.runner([self.binary, "--help"], env=self.env, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
                self._schema = "--json-schema" in (proc.stdout or "")
            except (OSError, subprocess.TimeoutExpired):
                self._schema = False
        return bool(self._schema)

    def command(self, system_prompt: str, schema: dict | None, max_turns: int) -> list[str]:
        cmd = [
            self.binary,
            "-p",
            "--output-format", "json",
            "--no-session-persistence",
            "--permission-mode", "dontAsk",
            "--strict-mcp-config",
            "--disable-slash-commands",
            "--max-turns", str(max_turns),
            "--system-prompt", system_prompt,
        ]
        if self.model:
            cmd += ["--model", self.model]
        if schema is not None:
            cmd += ["--json-schema", json.dumps(schema, separators=(",", ":"))]
        # Last, because --tools takes a variable number of values: "" means no tools at all.
        cmd += ["--tools", ""]
        return cmd

    def ask(self, system_prompt: str, user_input: str, schema: dict | None = None) -> ClaudeResult:
        use_schema = schema if (schema is not None and self.supports_json_schema()) else None
        cmd = self.command(system_prompt, use_schema, max_turns=4 if use_schema else 2)
        os.makedirs(self._workdir, exist_ok=True)
        try:
            proc = self.runner(
                cmd,
                input=user_input,
                env=self.env,
                cwd=self._workdir,
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
        except FileNotFoundError as e:
            raise ClaudeError("claude is not installed or not on PATH") from e
        except subprocess.TimeoutExpired as e:
            raise ClaudeError(f"claude did not finish within {self.timeout} seconds") from e
        self.calls += 1
        stdout, stderr = proc.stdout or "", proc.stderr or ""
        try:
            data = json.loads(stdout)
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            data = None
        if data is None:
            limit = detect_limit([stderr, stdout], failed=True)
            if limit:
                raise limit
            if AUTH_ERROR_RE.search(stderr + stdout):
                raise ClaudeAuthError((stderr or stdout).strip()[:300])
            raise ClaudeError(f"claude exited with status {proc.returncode} and no JSON result: {(stderr or stdout).strip()[:300]}")

        result_text = data.get("result") if isinstance(data.get("result"), str) else ""
        failed = bool(data.get("is_error")) or data.get("subtype") not in (None, "success") or proc.returncode != 0
        limit = detect_limit([result_text, stderr], failed=failed)
        if limit:
            raise limit
        cost = data.get("total_cost_usd")
        if isinstance(cost, (int, float)):
            self.cost_estimate_usd += float(cost)
        usage = data.get("modelUsage") if isinstance(data.get("modelUsage"), dict) else {}
        model = None
        if usage:
            model = max(usage, key=lambda k: (usage[k] or {}).get("outputTokens", 0) if isinstance(usage[k], dict) else 0)
            self.models_used.update(usage.keys())
        if failed:
            if AUTH_ERROR_RE.search(result_text + stderr):
                raise ClaudeAuthError((result_text or stderr).strip()[:300])
            raise ClaudeError(f"claude reported an error ({data.get('subtype')}): {(result_text or stderr).strip()[:300]}")
        structured = data.get("structured_output")
        if schema is not None and structured is None:
            structured = _extract_json(result_text)
        return ClaudeResult(result_text, structured, model, data.get("session_id"), cost if isinstance(cost, (int, float)) else None, data)

    def close(self) -> None:
        shutil.rmtree(self._workdir, ignore_errors=True)
