"""Local state: finished, unfinished and abandoned jobs, and usage-limit resets.

Stored in ~/.local/state/every-nation/state.json on Linux (or $XDG_STATE_HOME),
~/Library/Application Support/every-nation on macOS, and
%LOCALAPPDATA%\\every-nation\\state on Windows. Nothing here is ever uploaded.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from typing import Any


def _home() -> str:
    return os.path.expanduser("~")


def state_dir() -> str:
    if os.environ.get("EVERY_NATION_STATE_DIR"):
        return os.environ["EVERY_NATION_STATE_DIR"]
    if sys.platform == "win32":
        return os.path.join(os.environ.get("LOCALAPPDATA", os.path.join(_home(), "AppData", "Local")), "every-nation", "state")
    if sys.platform == "darwin":
        return os.path.join(_home(), "Library", "Application Support", "every-nation")
    return os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.join(_home(), ".local", "state"), "every-nation")


def cache_dir() -> str:
    if os.environ.get("EVERY_NATION_CACHE_DIR"):
        return os.environ["EVERY_NATION_CACHE_DIR"]
    if sys.platform == "win32":
        return os.path.join(os.environ.get("LOCALAPPDATA", os.path.join(_home(), "AppData", "Local")), "every-nation", "cache")
    if sys.platform == "darwin":
        return os.path.join(_home(), "Library", "Caches", "every-nation")
    return os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(_home(), ".cache"), "every-nation")


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class State:
    def __init__(self, path: str | None = None):
        self.path = path or os.path.join(state_dir(), "state.json")
        self.data: dict[str, Any] = {"version": 1, "finished": [], "unfinished": {}, "abandoned": [], "limit": None}
        if os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    self.data.update(loaded)
            except (OSError, ValueError):
                pass

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    # -- jobs ---------------------------------------------------------------

    @property
    def finished(self) -> list[dict]:
        return self.data["finished"]

    @property
    def unfinished(self) -> dict[str, dict]:
        return self.data["unfinished"]

    @property
    def abandoned(self) -> list[dict]:
        return self.data["abandoned"]

    def finished_ids(self) -> set[str]:
        return {f["job"] for f in self.finished}

    def abandoned_ids(self, source_hash: dict[str, str] | None = None) -> set[str]:
        """Jobs abandoned on this computer for the same English text (they would fail again)."""
        out = set()
        for a in self.abandoned:
            if source_hash is None or source_hash.get(a["job"]) == a.get("sourceHash"):
                out.add(a["job"])
        return out

    def mark_unfinished(self, job_id: str, **info: Any) -> None:
        entry = self.unfinished.get(job_id, {})
        entry.update(info)
        entry["at"] = now_iso()
        self.unfinished[job_id] = entry
        self.save()

    def mark_finished(self, job_id: str, **info: Any) -> None:
        self.unfinished.pop(job_id, None)
        self.finished.append({"job": job_id, "at": now_iso(), **info})
        self.save()

    def mark_abandoned(self, job_id: str, reason: str, **info: Any) -> None:
        self.unfinished.pop(job_id, None)
        self.abandoned.append({"job": job_id, "reason": reason, "at": now_iso(), **info})
        self.save()

    # -- usage limits -------------------------------------------------------

    def set_limit(self, message: str, until: datetime | None) -> None:
        self.data["limit"] = {"message": message, "until": until.isoformat() if until else None, "at": now_iso()}
        self.save()

    def clear_limit(self) -> None:
        if self.data.get("limit"):
            self.data["limit"] = None
            self.save()

    def limit_until(self, now: datetime | None = None) -> datetime | None:
        lim = self.data.get("limit")
        if not lim or not lim.get("until"):
            return None
        try:
            until = datetime.fromisoformat(lim["until"])
        except ValueError:
            return None
        if until.tzinfo is None:
            until = until.replace(tzinfo=timezone.utc)
        return until if until > (now or datetime.now(timezone.utc)) else None
