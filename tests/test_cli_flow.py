"""End-to-end runs of the command with fake `claude` and `gh` binaries and local git repositories.

Nothing here touches the network, GitHub or a real Claude account.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

from helpers import claude_calls, fake_env, git, jobs_for, make_git_repo, read, run_cli
from test_validate import ES

from every_nation import validate


@unittest.skipIf(sys.platform == "win32", "the fake binaries are POSIX scripts")
class FlowTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="every-nation-test-")
        self.work, self.upstream, self.fork = make_git_repo(self.tmp)
        self.jobs = os.path.join(self.tmp, "jobs.json")
        with open(self.jobs, "w", encoding="utf-8") as f:
            json.dump(jobs_for(self.work), f)
        self.gh_state = os.path.join(self.tmp, "gh.json")
        self.write_gh({"login": "volunteer", "prs": [], "issues": [], "next": 100})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_gh(self, data):
        with open(self.gh_state, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def gh(self):
        with open(self.gh_state, encoding="utf-8") as f:
            return json.load(f)

    def env(self, **extra):
        return fake_env(self.tmp, FAKE_GH_STATE=self.gh_state, FAKE_GH_ORIGIN=self.fork, EVERY_NATION_UPSTREAM_URL=self.upstream, **extra)

    def state(self):
        with open(os.path.join(self.tmp, "state", "state.json"), encoding="utf-8") as f:
            return json.load(f)


class DryRunTests(FlowTestCase):
    def test_dry_run_translates_and_validates_every_kind(self):
        out = os.path.join(self.tmp, "out")
        r = run_cli(["run", "--dry-run", "--jobs", self.jobs, "--repo-dir", self.work, "--out", out, "--max-jobs", "10"], self.env(ANTHROPIC_API_KEY="sk-ant-test", CLAUDE_CODE_OAUTH_TOKEN="tok"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Do not use an Anthropic API key", r.stdout)
        self.assertIn("5 job(s) translated and validated locally", r.stdout)
        es = read(os.path.join(out, "content/math/lessons/demo/es.mdx"))
        rep = validate.validate_mdx_file(read(os.path.join(self.work, "content/math/lessons/demo/en.mdx")), es, "math-lesson", {"status": "machine-draft", "reviewers": []})
        self.assertTrue(rep.ok, rep.errors)
        self.assertIn("status: machine-draft", es)
        for rel in ("content/math/lessons/demo/exercises.es.json", "content/cs/lessons/hello/lesson.es.mdx", "content/cs/course.es.json", "src/i18n/messages/es.json", "content/registry/glossaries/es.json"):
            self.assertTrue(os.path.exists(os.path.join(out, rel)), rel)
        msgs = json.loads(read(os.path.join(out, "src/i18n/messages/es.json")))
        self.assertEqual(msgs["nav"]["home"], "Inicio")
        self.assertIn("lessons", msgs["nav"])
        stages = [c["stage"] for c in claude_calls(self.tmp)]
        self.assertIn("review", stages)
        self.assertEqual(self.gh()["prs"], [])
        # The working tree it read from is untouched.
        self.assertEqual(git(self.work, "status", "--porcelain"), "")

    def test_refuses_without_subscription_login(self):
        r = run_cli(["run", "--dry-run", "--jobs", self.jobs, "--repo-dir", self.work], self.env(FAKE_CLAUDE_AUTH=json.dumps({"loggedIn": True, "authMethod": "api_key"})))
        self.assertEqual(r.returncode, 2)
        self.assertIn("Refusing to run", r.stdout)
        self.assertIn("Do not use an Anthropic API key", r.stdout)
        self.assertEqual(claude_calls(self.tmp), [])

    def test_doctor_offline(self):
        r = run_cli(["doctor", "--offline"], self.env())
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("Do not use an Anthropic API key", r.stdout)
        self.assertIn("uses your claude.ai subscription login (pro plan)", r.stdout)
        r = run_cli(["doctor", "--offline"], self.env(FAKE_CLAUDE_AUTH=json.dumps({"loggedIn": False})))
        self.assertEqual(r.returncode, 1)


class RunTests(FlowTestCase):
    def run_real(self, *extra, **env):
        return run_cli(["run", "--jobs", self.jobs, *extra], self.env(**env))

    def test_claims_translates_and_opens_ready_pull_request(self):
        self.write_gh({"login": "volunteer", "next": 100, "issues": [], "prs": [
            {"number": 5, "url": "u5", "body": "every-nation-job: math-lesson/demo/es\n", "headRefName": "x", "isDraft": True, "author": {"login": "someone-else"}, "state": "OPEN"}
        ]})
        r = self.run_real("--max-jobs", "1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        prs = self.gh()["prs"]
        self.assertEqual(len(prs), 2, "the job claimed by someone else is skipped; the next one is taken")
        pr = prs[1]
        self.assertEqual(pr["title"], "[every-nation] es: course-lesson cs/hello")
        self.assertFalse(pr["isDraft"])
        self.assertIn("every-nation-job: course-lesson/cs/hello/es\n", pr["body"])
        self.assertIn("AI draft translation", pr["body"])
        self.assertIn("own Claude subscription", pr["body"])
        self.assertEqual(pr["headRefName"], "every-nation/es/course-lesson/cs-hello")
        files = git(self.fork, "show", "--name-only", "--format=", "every-nation/es/course-lesson/cs-hello").split()
        self.assertEqual(sorted(files), ["content/cs/lessons/hello/exercises.es.json", "content/cs/lessons/hello/lesson.es.mdx"])
        self.assertEqual(git(self.fork, "rev-list", "--count", "every-nation/es/course-lesson/cs-hello").strip(), "2", "one commit on top of main")
        st = self.state()
        self.assertEqual([f["job"] for f in st["finished"]], ["course-lesson/cs/hello/es"])
        self.assertIn("Done: 1 AI draft(s) submitted", r.stdout)

    def test_usage_limit_stops_cleanly_and_resumes(self):
        r = self.run_real("--kind", "math-lesson", FAKE_CLAUDE_MODE="limit-after-3")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("usage limit reached", r.stdout.lower())
        pr = self.gh()["prs"][0]
        self.assertTrue(pr["isDraft"])
        self.assertEqual(pr["state"], "OPEN")
        st = self.state()
        self.assertIn("math-lesson/demo/es", st["unfinished"])
        self.assertTrue(st["limit"]["until"])
        calls_before = len(claude_calls(self.tmp))

        r = self.run_real("--kind", "math-lesson")
        self.assertIn("resets at", r.stdout)
        self.assertEqual(len(claude_calls(self.tmp)), calls_before)

        r = self.run_real("--kind", "math-lesson", "--ignore-limit")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("resuming your draft", r.stdout)
        prs = self.gh()["prs"]
        self.assertEqual(len(prs), 1, "the same draft pull request is reused")
        self.assertFalse(prs[0]["isDraft"])
        resumed_calls = len(claude_calls(self.tmp)) - calls_before
        self.assertLess(resumed_calls, 6, "finished steps are not repeated after a usage limit")
        self.assertEqual(self.state()["unfinished"], {})

    def test_invalid_translation_is_abandoned_not_submitted(self):
        r = self.run_real("--kind", "math-lesson", FAKE_CLAUDE_MODE="break")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("abandoned", r.stdout)
        pr = self.gh()["prs"][0]
        self.assertEqual(pr["state"], "CLOSED")
        self.assertIn("could not produce a translation that passes validation", pr["comments"][0])
        self.assertNotIn("every-nation/es/math-lesson/demo", git(self.fork, "branch", "--list"))
        self.assertEqual(self.state()["abandoned"][0]["job"], "math-lesson/demo/es")
        # Not retried on this computer for the same English text.
        r = self.run_real("--kind", "math-lesson")
        self.assertEqual(len(self.gh()["prs"]), 1)

    def test_jobs_and_status_commands(self):
        self.write_gh({"login": "volunteer", "next": 100, "issues": [], "prs": [
            {"number": 5, "url": "u5", "body": "every-nation-job: ui/es\n", "headRefName": "x", "isDraft": True, "author": {"login": "amina"}, "state": "OPEN"}
        ]})
        r = run_cli(["jobs", "--jobs", self.jobs, "--lang", "es"], self.env())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("5 jobs for es", r.stdout)
        self.assertIn("#5 amina", r.stdout)
        r = run_cli(["status"], self.env())
        self.assertEqual(r.returncode, 0)
        self.assertIn("Finished: 0", r.stdout)


class ReviseFlowTests(FlowTestCase):
    def test_accepted_correction_becomes_pull_request(self):
        # Put a Spanish translation on upstream main.
        with open(os.path.join(self.work, "content/math/lessons/demo/es.mdx"), "w", encoding="utf-8") as f:
            f.write(ES)
        git(self.work, "add", ".")
        git(self.work, "-c", "user.name=T", "-c", "user.email=t@example.org", "commit", "-q", "-m", "es")
        git(self.work, "push", "-q", self.upstream, "main")
        body = (
            "### Language\n\nes\n\n### Page\n\nhttps://lumenary.academy/es/math/lessons/demo/\n\n"
            "### Passage\n\nAmara tiene una caja\n\n### What is wrong\n\nShould be cesta.\n\n### Suggested correction\n\nAmara tiene una cesta\n"
        )
        self.write_gh({"login": "volunteer", "next": 100, "prs": [], "issues": [
            {"number": 12, "url": "https://github.com/lumenary-academy/lumenary-every-nation/issues/12", "title": "Correction", "body": body, "labels": [{"name": "correction"}, {"name": "lang:es"}, {"name": "correction-accepted"}]}
        ]})
        r = run_cli(["revise"], self.env())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        pr = self.gh()["prs"][0]
        self.assertIn("every-nation-job: revise/12", pr["body"])
        self.assertIn("Fixes lumenary-academy/lumenary-every-nation#12", pr["body"])
        self.assertFalse(pr["isDraft"])
        changed = git(self.fork, "show", "every-nation/es/revise/12:content/math/lessons/demo/es.mdx")
        self.assertIn("Amara tiene una cesta", changed)
        self.assertIn("status: machine-draft", changed)


if __name__ == "__main__":
    unittest.main()
