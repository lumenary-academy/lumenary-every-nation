"""experts.json: the language experts who review translations and accept corrections.

Format (version 1)::

    {
      "version": 1,
      "languages": {
        "es": {
          "experts": [
            {"github": "handle", "name": "Optional Name", "regions": ["MX", "ES"],
             "review": ["language", "mathematics"], "since": "2026-12-01"}
          ]
        }
      }
    }

The main repository's review routing reads this file from the main branch of
lumenary-every-nation, and the correction workflow here uses it to decide who
may ``/accept`` or ``/reject``. Run ``python -m every_nation.experts experts.json``
to check it.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date

from .jobs import LOCALE_RE

REVIEW_AREAS = ("language", "mathematics", "computing", "engineering", "sciences")
LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$")
REGION_RE = re.compile(r"^[A-Z]{2}$|^[0-9]{3}$")


def validate_experts(data: object) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["experts.json must be a JSON object"]
    if data.get("version") != 1:
        errors.append("version must be 1")
    extra = set(data) - {"version", "languages"}
    if extra:
        errors.append(f"unexpected top-level keys: {sorted(extra)}")
    langs = data.get("languages")
    if not isinstance(langs, dict):
        return errors + ["languages must be an object keyed by BCP 47 tag"]
    for tag, entry in langs.items():
        where = f"languages.{tag}"
        if not LOCALE_RE.match(tag) or tag == "en":
            errors.append(f"{where}: not a BCP 47 tag of a translation language (e.g. es, zh-Hans, pt-BR)")
        if not isinstance(entry, dict) or set(entry) != {"experts"} or not isinstance(entry.get("experts"), list):
            errors.append(f"{where}: must be {{\"experts\": [...]}}")
            continue
        seen = set()
        for i, e in enumerate(entry["experts"]):
            w = f"{where}.experts[{i}]"
            if not isinstance(e, dict):
                errors.append(f"{w}: must be an object")
                continue
            extra = set(e) - {"github", "name", "regions", "review", "since"}
            if extra:
                errors.append(f"{w}: unexpected keys {sorted(extra)}")
            gh = e.get("github")
            if not isinstance(gh, str) or not LOGIN_RE.match(gh):
                errors.append(f"{w}: github must be a GitHub handle without @")
            elif gh.lower() in seen:
                errors.append(f"{w}: {gh} is listed twice")
            else:
                seen.add(gh.lower())
            if "name" in e and (not isinstance(e["name"], str) or not e["name"].strip()):
                errors.append(f"{w}: name must be a non-empty string when present")
            regions = e.get("regions", [])
            if not isinstance(regions, list) or not all(isinstance(r, str) and REGION_RE.match(r) for r in regions):
                errors.append(f"{w}: regions must be ISO 3166-1 alpha-2 codes (or UN M49 area codes)")
            review = e.get("review")
            if not isinstance(review, list) or not review or not all(r in REVIEW_AREAS for r in review) or len(set(review)) != len(review):
                errors.append(f"{w}: review must be a non-empty list drawn from {list(REVIEW_AREAS)}")
            since = e.get("since")
            valid = isinstance(since, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", since) is not None
            if valid:
                try:
                    date.fromisoformat(since)
                except ValueError:
                    valid = False
            if not valid:
                errors.append(f"{w}: since must be a YYYY-MM-DD date")
    return errors


def experts_for(data: dict, locale: str) -> list[dict]:
    entry = (data.get("languages") or {}).get(locale) or {}
    return [e for e in entry.get("experts", []) if isinstance(e, dict)]


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    path = argv[0] if argv else "experts.json"
    with open(path, encoding="utf-8") as f:
        try:
            data = json.load(f)
        except json.JSONDecodeError as e:
            print(f"{path}: invalid JSON: {e}")
            return 1
    errors = validate_experts(data)
    for e in errors:
        print(f"{path}: {e}")
    if not errors:
        n = sum(len(v.get("experts", [])) for v in data["languages"].values())
        print(f"{path}: ok ({n} experts in {len(data['languages'])} languages)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
