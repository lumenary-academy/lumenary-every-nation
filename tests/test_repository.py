"""Checks on the repository's own files: experts.json, issue forms, workflows and documentation."""

import json
import os
import re
import unittest

from helpers import ROOT, read

from every_nation import experts, revise


def path(*parts):
    return os.path.join(ROOT, *parts)


class ExpertsFileTests(unittest.TestCase):
    def test_experts_json_is_valid(self):
        data = json.loads(read(path("experts.json")))
        self.assertEqual(experts.validate_experts(data), [])

    def test_schema_checks(self):
        good = {"version": 1, "languages": {"es": {"experts": [{"github": "maria-r", "name": "María", "regions": ["MX"], "review": ["language", "mathematics"], "since": "2026-11-19"}]}}}
        self.assertEqual(experts.validate_experts(good), [])
        self.assertEqual(experts.experts_for(good, "es")[0]["github"], "maria-r")
        for mutate in (
            lambda d: d["languages"].update({"english": {"experts": []}}),
            lambda d: d["languages"]["es"]["experts"][0].update(github="@maria"),
            lambda d: d["languages"]["es"]["experts"][0].update(review=["proofreading"]),
            lambda d: d["languages"]["es"]["experts"][0].update(review=[]),
            lambda d: d["languages"]["es"]["experts"][0].update(since="yesterday"),
            lambda d: d["languages"]["es"]["experts"][0].update(regions=["Mexico"]),
            lambda d: d["languages"]["es"]["experts"][0].update(email="x@y"),
            lambda d: d["languages"]["es"]["experts"].append(dict(d["languages"]["es"]["experts"][0], github="Maria-R")),
            lambda d: d.update(version=2),
        ):
            d = json.loads(json.dumps(good))
            mutate(d)
            self.assertNotEqual(experts.validate_experts(d), [], d)


class IssueFormTests(unittest.TestCase):
    def test_correction_form_field_ids(self):
        text = read(path(".github/ISSUE_TEMPLATE/correction.yml"))
        ids = re.findall(r"^\s+id: (\S+)$", text, re.M)
        for required in ("language", "page", "passage", "problem", "suggestion"):
            self.assertIn(required, ids)
        self.assertIn('labels: ["correction"]', text)

    def test_form_labels_match_the_parsers(self):
        text = read(path(".github/ISSUE_TEMPLATE/correction.yml"))
        # label that follows each id
        pairs = dict(re.findall(r"^\s+id: (\S+)\n\s+attributes:\n\s+label: (.+)$", text, re.M))
        for label, field in revise.FORM_LABELS.items():
            self.assertEqual(pairs[field].strip().lower(), label)
        js = read(path(".github/scripts/corrections.js"))
        for label, field in revise.FORM_LABELS.items():
            self.assertRegex(js, rf"'?{re.escape(label)}'?: '{field}'")

    def test_expert_application_has_consent(self):
        text = read(path(".github/ISSUE_TEMPLATE/expert-application.yml"))
        self.assertIn("listed publicly", text)
        self.assertIn("required: true", text)
        for area in ("Mathematics", "Computing", "Engineering", "Sciences"):
            self.assertIn(area, text)


class WorkflowTests(unittest.TestCase):
    def test_no_untrusted_text_in_expressions(self):
        for name in os.listdir(path(".github/workflows")):
            text = read(path(".github/workflows", name))
            for expr in re.findall(r"\$\{\{(.*?)\}\}", text):
                self.assertNotRegex(expr, r"\.(body|title|head_ref|label)\b", f"{name}: {expr}")
            self.assertNotIn("pull_request_target", text)

    def test_routing_uses_github_script(self):
        text = read(path(".github/workflows/route-corrections.yml"))
        self.assertIn("actions/github-script", text)
        self.assertNotRegex(text, r"^\s+run:", "no shell steps in the routing workflow")


class DocsTests(unittest.TestCase):
    def test_readme_says_the_required_things(self):
        text = read(path("README.md"))
        for phrase in (
            "Do not use an Anthropic API key",
            "bills per token",
            "not affiliated with or endorsed by Anthropic",
            "https://www.anthropic.com/legal/consumer-terms",
            "https://www.anthropic.com/legal/aup",
            "confirmation",
            "every-nation doctor",
            "--dry-run",
            "machine-draft",
        ):
            self.assertIn(phrase, text)

    def test_license_is_apache(self):
        self.assertIn("Apache License", read(path("LICENSE")))
        self.assertIn("Version 2.0", read(path("LICENSE")))

    def test_no_agent_sdk(self):
        for dirpath, _, files in os.walk(path("every_nation")):
            for f in files:
                if f.endswith(".py"):
                    src = read(os.path.join(dirpath, f))
                    self.assertNotIn("claude_agent_sdk", src)
                    self.assertNotIn('"--bare"', src)


if __name__ == "__main__":
    unittest.main()
