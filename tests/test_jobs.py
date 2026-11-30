import copy
import json
import unittest

from helpers import FIXTURE_REPO, jobs_for

from every_nation import jobs
from every_nation.jobs import Job, JobsError


def board_dict():
    return jobs_for(FIXTURE_REPO)


class BoardTests(unittest.TestCase):
    def test_parse_board(self):
        b = jobs.parse_board(json.dumps(board_dict()))
        self.assertEqual([j.kind for j in b.jobs], ["math-lesson", "course-lesson", "course", "ui", "glossary"])
        self.assertEqual(len(b.skipped), 1)
        self.assertIn("unsupported kind", b.skipped[0])
        j = b.jobs[0]
        self.assertEqual(j.target["exercises"], "content/math/lessons/demo/exercises.es.json")
        self.assertEqual(j.branch, "every-nation/es/math-lesson/demo")
        self.assertEqual(j.title, "[every-nation] es: math-lesson demo")

    def test_example_from_the_contract(self):
        text = """{
          "version": 1, "generatedAt": "2026-11-20T10:00:00Z", "commit": "abc", "locales": ["es"],
          "jobs": [{
            "id": "math-lesson/collections/es", "kind": "math-lesson", "locale": "es", "unit": "collections",
            "source": { "lesson": "content/math/lessons/collections/en.mdx", "exercises": "content/math/lessons/collections/exercises.json" },
            "target": { "lesson": "content/math/lessons/collections/es.mdx", "exercises": "content/math/lessons/collections/exercises.es.json" },
            "sourceHash": "1a2b3c4d5e6f", "reason": "missing", "priority": 120, "words": 2300,
            "glossary": "content/registry/glossaries/es.json"
          }]
        }"""
        b = jobs.parse_board(text)
        self.assertEqual(len(b.jobs), 1)
        self.assertEqual(b.jobs[0].words, 2300)

    def test_wrong_version(self):
        d = board_dict()
        d["version"] = 2
        with self.assertRaises(JobsError):
            jobs.parse_board(json.dumps(d))

    def test_unsafe_paths_are_skipped(self):
        for mutate in (
            lambda j: j["target"].update(lesson="../../etc/es.mdx"),
            lambda j: j["target"].update(lesson="/etc/es.mdx"),
            lambda j: j["target"].update(lesson=".github/workflows/es.mdx"),
            lambda j: j["target"].update(lesson="content/math/lessons/demo/en.mdx"),
            lambda j: j["target"].update(lesson="content/math/lessons/demo/fr.mdx"),
            lambda j: j.update(locale="en"),
            lambda j: j.update(locale="es; rm -rf /"),
            lambda j: j.update(sourceHash="xyz"),
            lambda j: j.update(reason="whatever"),
            lambda j: j.update(unit="../x"),
        ):
            d = board_dict()
            mutate(d["jobs"][0])
            b = jobs.parse_board(json.dumps(d))
            self.assertNotIn("math-lesson/demo/es", [j.id for j in b.jobs])

    def test_ui_jobs_need_keys(self):
        d = board_dict()
        d["jobs"][3]["keys"] = []
        b = jobs.parse_board(json.dumps(d))
        self.assertNotIn("ui/es", [j.id for j in b.jobs])

    def test_filter_and_order(self):
        b = jobs.parse_board(json.dumps(board_dict()))
        got = jobs.filter_jobs(reversed(b.jobs), langs=["es"], kinds=["course", "math-lesson"])
        self.assertEqual([j.kind for j in got], ["math-lesson", "course"])
        self.assertEqual(jobs.filter_jobs(b.jobs, langs=["ar"]), [])

    def test_languages_with_more_speakers_come_first_within_a_priority(self):
        d = board_dict()
        ui = next(j for j in d["jobs"] if j["kind"] == "ui")
        others = []
        for locale, rank in (("sw", 11), ("zh-Hans", 2), ("ar", 5)):
            j = copy.deepcopy(ui)
            j["id"], j["locale"], j["languageRank"] = f"ui/{locale}", locale, rank
            j["target"] = {"messages": f"src/i18n/messages/{locale}.json"}
            others.append(j)
        d["jobs"] = others + [ui]
        b = jobs.parse_board(json.dumps(d))
        self.assertEqual([j.locale for j in jobs.filter_jobs(b.jobs, kinds=["ui"])], ["zh-Hans", "ar", "sw", "es"])
        self.assertEqual(next(j for j in b.jobs if j.locale == "es").language_rank, 9999)

    def test_language_rank_must_be_an_integer(self):
        d = board_dict()
        d["jobs"][0]["languageRank"] = "2"
        b = jobs.parse_board(json.dumps(d))
        self.assertNotIn(d["jobs"][0]["id"], [j.id for j in b.jobs])

    def test_branch_names_are_safe(self):
        self.assertEqual(jobs.branch_name("zh-Hans", "course-lesson", "cs/languages/rust/ownership"), "every-nation/zh-Hans/course-lesson/cs-languages-rust-ownership")


def pr(number, body, author="someone", head="branch", draft=True):
    return {"number": number, "url": f"https://github.com/lumenary-academy/lumenary-scientia/pull/{number}", "body": body, "author": {"login": author}, "headRefName": head, "isDraft": draft}


class ClaimTests(unittest.TestCase):
    def test_parse_claims(self):
        claims = jobs.parse_claims(
            [
                pr(1, "every-nation-job: math-lesson/demo/es\n\nText"),
                pr(2, "Intro\r\nevery-nation-job: ui/es\r\n"),
                pr(3, "mentions every-nation-job: course/cs/es inline, which is not a claim"),
                pr(4, "every-nation-job:  glossary/es  \nevery-nation-job: course/cs/es"),
                pr(5, None),
            ]
        )
        self.assertEqual(sorted(claims), ["course/cs/es", "glossary/es", "math-lesson/demo/es", "ui/es"])
        self.assertEqual(claims["course/cs/es"][0].number, 4)

    def test_select_skips_jobs_claimed_by_others(self):
        b = jobs.parse_board(json.dumps(board_dict()))
        claims = jobs.parse_claims([pr(1, "every-nation-job: math-lesson/demo/es")])
        got = jobs.select_jobs(b.jobs, claims, "volunteer")
        self.assertNotIn("math-lesson/demo/es", [j.id for j in got])
        self.assertEqual(got[0].id, "course-lesson/cs/hello/es")

    def test_own_claim_is_resumable(self):
        b = jobs.parse_board(json.dumps(board_dict()))
        claims = jobs.parse_claims([pr(1, "every-nation-job: math-lesson/demo/es", author="Volunteer", head="every-nation/es/math-lesson/demo")])
        got = jobs.select_jobs(b.jobs, claims, "volunteer", limit=1)
        self.assertEqual(got[0].id, "math-lesson/demo/es")
        self.assertEqual(jobs.own_claim(claims, got[0], "volunteer").number, 1)

    def test_skip_ids_and_limit(self):
        b = jobs.parse_board(json.dumps(board_dict()))
        got = jobs.select_jobs(b.jobs, {}, None, skip_ids={"math-lesson/demo/es"}, limit=2)
        self.assertEqual([j.id for j in got], ["course-lesson/cs/hello/es", "course/cs/es"])

    def test_claim_body_round_trips(self):
        b = jobs.parse_board(json.dumps(board_dict()))
        body = jobs.claim_body(b.jobs[0])
        self.assertEqual(list(jobs.parse_claims([pr(9, body)])), [b.jobs[0].id])


if __name__ == "__main__":
    unittest.main()
