import json
import subprocess
import unittest
from datetime import datetime, timezone

from helpers import ROOT  # noqa: F401

from every_nation import claude as cl
from every_nation.claude import API_WARNING, Claude, ClaudeAuthError, ClaudeError, UsageLimitReached


def proc(stdout="", stderr="", code=0):
    return subprocess.CompletedProcess([], code, stdout, stderr)


class Recorder:
    """A fake subprocess.run that records calls and replays answers."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        a = self.answers.pop(0) if self.answers else proc()
        if isinstance(a, BaseException):
            raise a
        return a


class EnvTests(unittest.TestCase):
    ENV = {
        "PATH": "/usr/bin",
        "HOME": "/home/v",
        "ANTHROPIC_API_KEY": "sk-ant-xxx",
        "ANTHROPIC_AUTH_TOKEN": "t",
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "CLAUDE_CODE_USE_VERTEX": "1",
        "CLAUDE_CODE_USE_FOUNDRY": "1",
        "CLAUDE_CODE_OAUTH_TOKEN": "o",
        "ANTHROPIC_PROFILE": "p",
        "ANTHROPIC_FEDERATION_RULE_ID": "f",
        "ANTHROPIC_ORGANIZATION_ID": "org",
        "ANTHROPIC_BASE_URL": "https://proxy.example",
        "AWS_BEARER_TOKEN_BEDROCK": "b",
        "CLAUDE_CONFIG_DIR": "/home/v/.claude",
    }

    def test_every_credential_variable_is_removed(self):
        s = cl.sanitize_env(self.ENV)
        for name in cl.CREDENTIAL_VARS:
            self.assertNotIn(name, s.env)
        self.assertNotIn("ANTHROPIC_BASE_URL", s.env)
        self.assertNotIn("AWS_BEARER_TOKEN_BEDROCK", s.env)
        self.assertEqual(s.env["PATH"], "/usr/bin")
        self.assertEqual(s.env["CLAUDE_CONFIG_DIR"], "/home/v/.claude")

    def test_api_warning(self):
        s = cl.sanitize_env({"ANTHROPIC_API_KEY": "x", "PATH": "/bin"})
        self.assertEqual(s.removed_api, ["ANTHROPIC_API_KEY"])
        w = " ".join(s.warnings())
        self.assertIn("Do not use an Anthropic API key", w)
        self.assertIn("bills per token", w)

    def test_clean_environment_has_no_warnings(self):
        s = cl.sanitize_env({"PATH": "/bin"})
        self.assertEqual(s.removed, [])
        self.assertEqual(s.warnings(), [])

    def test_input_env_is_not_modified(self):
        env = dict(self.ENV)
        cl.sanitize_env(env)
        self.assertEqual(env, self.ENV)


class AuthTests(unittest.TestCase):
    def status(self, stdout, code=0):
        r = Recorder(proc(stdout, "", code))
        s = cl.auth_status("claude", {"PATH": "/bin"}, r)
        self.assertEqual(r.calls[0][0], ["claude", "auth", "status"])
        self.assertEqual(r.calls[0][1]["env"], {"PATH": "/bin"})
        return s

    def test_subscription_login_accepted(self):
        s = self.status(json.dumps({"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "max", "email": "x@y"}))
        self.assertTrue(s.ok)
        self.assertEqual(s.subscription, "max")

    def test_api_key_refused(self):
        s = self.status(json.dumps({"loggedIn": True, "authMethod": "api_key"}))
        self.assertFalse(s.ok)
        msg = cl.refusal_message(s)
        self.assertIn("Do not use an Anthropic API key", msg)
        self.assertIn("api_key", msg)

    def test_not_logged_in(self):
        s = self.status(json.dumps({"loggedIn": False}), code=1)
        self.assertFalse(s.ok)
        self.assertIn("not logged in", cl.refusal_message(s))

    def test_garbage_output(self):
        self.assertFalse(self.status("not json").ok)
        self.assertFalse(self.status("[]").ok)

    def test_missing_binary(self):
        s = cl.auth_status("claude", {}, Recorder(FileNotFoundError()))
        self.assertFalse(s.ok)

    def test_require_subscription_raises(self):
        r = Recorder(proc(json.dumps({"loggedIn": True, "authMethod": "oauth_token"})))
        with self.assertRaises(cl.NotSubscriptionLogin) as ctx:
            cl.require_subscription("claude", {}, r)
        self.assertIn(API_WARNING, str(ctx.exception))


def result(obj=None, text=None, is_error=False, subtype="success", structured=True):
    d = {"type": "result", "subtype": subtype, "is_error": is_error, "result": text if text is not None else json.dumps(obj), "session_id": "s", "total_cost_usd": 0.01, "modelUsage": {"claude-x": {"outputTokens": 5}, "claude-small": {"outputTokens": 1}}}
    if obj is not None and structured:
        d["structured_output"] = obj
    return proc(json.dumps(d))


class AskTests(unittest.TestCase):
    def make(self, *answers, schema=True, env=None):
        r = Recorder(*answers)
        return Claude("claude", model="sonnet", env=env or {"PATH": "/bin", "ANTHROPIC_API_KEY": "k"}, runner=r, supports_json_schema=schema), r

    def test_command_line(self):
        c, r = self.make(result({"translation": "hola"}))
        out = c.ask("SYSTEM", "INPUT", {"type": "object"})
        cmd, kw = r.calls[0]
        self.assertEqual(cmd[:2], ["claude", "-p"])
        self.assertEqual(cmd[-2:], ["--tools", ""])
        for flag in ("--output-format", "--no-session-persistence", "--strict-mcp-config", "--json-schema", "--system-prompt", "--model"):
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[cmd.index("--output-format") + 1], "json")
        self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "dontAsk")
        self.assertNotIn("--bare", cmd)
        self.assertEqual(kw["input"], "INPUT")
        self.assertNotIn("ANTHROPIC_API_KEY", kw["env"])
        self.assertTrue(kw["cwd"])
        self.assertEqual(out.structured, {"translation": "hola"})
        self.assertEqual(out.model, "claude-x")
        self.assertEqual(c.calls, 1)
        c.close()

    def test_structured_output_absent(self):
        c, r = self.make(result(text='Here you go:\n```json\n{"translation": "hola"}\n```'), schema=False)
        out = c.ask("S", "I", {"type": "object"})
        self.assertNotIn("--json-schema", r.calls[0][0])
        self.assertEqual(out.structured, {"translation": "hola"})

    def test_usage_limit_in_result(self):
        c, _ = self.make(result(text="You've hit your session limit · resets 3:45pm", is_error=True))
        with self.assertRaises(UsageLimitReached) as ctx:
            c.ask("S", "I")
        self.assertIn("session limit", ctx.exception.message)
        self.assertIsNotNone(ctx.exception.resets_at)

    def test_usage_limit_reported_as_success(self):
        c, _ = self.make(result(text="You’ve hit your weekly limit · resets Nov 21, 3pm"))
        with self.assertRaises(UsageLimitReached):
            c.ask("S", "I")

    def test_usage_limit_on_stderr_without_json(self):
        c, _ = self.make(proc("", "You've hit your Opus limit · resets 10am", 1))
        with self.assertRaises(UsageLimitReached):
            c.ask("S", "I")

    def test_legacy_limit_format(self):
        c, _ = self.make(result(text="Claude AI usage limit reached|1795000000", is_error=True))
        with self.assertRaises(UsageLimitReached) as ctx:
            c.ask("S", "I")
        self.assertEqual(ctx.exception.resets_at, datetime.fromtimestamp(1795000000, timezone.utc))

    def test_translation_mentioning_the_phrase_is_not_a_limit(self):
        c, _ = self.make(result({"translation": "Gideon said: You've hit your target."}))
        self.assertEqual(c.ask("S", "I", {"type": "object"}).structured["translation"], "Gideon said: You've hit your target.")

    def test_auth_error(self):
        c, _ = self.make(result(text="Invalid API key · Please run /login", is_error=True))
        with self.assertRaises(ClaudeAuthError):
            c.ask("S", "I")

    def test_other_errors(self):
        c, _ = self.make(result(text="", is_error=True, subtype="error_max_turns"))
        with self.assertRaises(ClaudeError):
            c.ask("S", "I")
        c, _ = self.make(proc("crash", "boom", 3))
        with self.assertRaises(ClaudeError):
            c.ask("S", "I")
        c, _ = self.make(subprocess.TimeoutExpired("claude", 1))
        with self.assertRaises(ClaudeError):
            c.ask("S", "I")


class ResetTests(unittest.TestCase):
    NOW = datetime(2026, 11, 19, 14, 0, tzinfo=timezone.utc)

    def test_time_today_or_tomorrow(self):
        self.assertEqual(cl.parse_reset("resets 3:45pm (UTC)", self.NOW), datetime(2026, 11, 19, 15, 45, tzinfo=timezone.utc))
        self.assertEqual(cl.parse_reset("resets 1pm (UTC)", self.NOW), datetime(2026, 11, 20, 13, 0, tzinfo=timezone.utc))
        self.assertEqual(cl.parse_reset("resets 12am (UTC)", self.NOW), datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc))

    def test_date(self):
        self.assertEqual(cl.parse_reset("resets Nov 21, 3pm (UTC)", self.NOW), datetime(2026, 11, 21, 15, 0, tzinfo=timezone.utc))
        self.assertEqual(cl.parse_reset("resets Jan 2 at 9am (UTC)", self.NOW), datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc))

    def test_timezone(self):
        try:
            from zoneinfo import ZoneInfo

            ZoneInfo("Europe/Paris")
        except Exception:
            self.skipTest("no time zone database")
        # 3pm in Paris is 14:00 UTC in November; that is now, so the reset is tomorrow.
        self.assertEqual(cl.parse_reset("resets 3pm (Europe/Paris)", self.NOW), datetime(2026, 11, 20, 14, 0, tzinfo=timezone.utc))
        self.assertEqual(cl.parse_reset("resets 4pm (Europe/Paris)", self.NOW), datetime(2026, 11, 19, 15, 0, tzinfo=timezone.utc))

    def test_unparseable(self):
        self.assertIsNone(cl.parse_reset("resets soon", self.NOW))
        self.assertIsNone(cl.parse_reset("no reset here", self.NOW))


if __name__ == "__main__":
    unittest.main()
