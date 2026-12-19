"""What the reader (Paperless-AI) is doing right now. The only place that knows its addresses and answers.

Its answers also hold titles and error texts. They stay in here: only numbers and times leave this module. Everything
works without it, so every problem is the same answer, None: not started yet, an old key, another version.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from .settings import Settings

PATIENCE = 3  # seconds
TRIES = 3  # after so many failures it leaves a document alone, `maxAttempts` in its settings
# Why it pauses, as far as the model is the reason. It also pauses while the archive is away.
MODEL = ("ai_unavailable", "rate_limit")


@dataclass(frozen=True)
class State:
    document: int | None  # the one that is being read
    since: datetime | None
    paused_until: datetime | None  # the model does not answer


class Reader:
    def __init__(self, url: str, key: str):
        self.url, self.key = url.rstrip("/"), key

    def status(self) -> State | None:
        def read(answer: Any) -> State:
            current, until = answer["current"], answer["rateLimitedUntil"]
            return State(
                document=int(current[0]["documentId"]) if current else None,
                since=_time(current[0]["startedAt"]) if current else None,
                paused_until=_time(until) if until and answer["pauseReason"] in MODEL else None,
            )

        return self._ask(read, "status")

    def problems(self) -> dict[int, datetime] | None:
        """The documents it has given up, with the time of its last try."""

        def given_up(answer: Any) -> dict[int, datetime]:
            return {
                int(d["documentId"]): _time(d["updatedAt"])
                for d in answer
                if d["status"] == "skipped" or d["attempts"] >= TRIES
            }

        failed = self._ask(given_up, "problems", status="failed")
        skipped = self._ask(given_up, "problems", status="skipped")
        return None if failed is None or skipped is None else failed | skipped

    def _ask(self, read, path: str, **params: str) -> Any:
        if not self.key:
            return None
        try:
            answer = httpx.get(
                f"{self.url}/api/processing/{path}",
                params=params,
                headers={"x-api-key": self.key},
                timeout=PATIENCE,
                trust_env=False,
            )
            return read(answer.json()) if answer.status_code == 200 else None
        except (httpx.HTTPError, ValueError, LookupError, TypeError, OverflowError, OSError):
            return None


def of(settings: Settings) -> Reader:
    url = settings.get("LESER_URL") or f"http://127.0.0.1:{settings['PORT_LESER']}"
    return Reader(url, settings.get("LESER_KEY"))


def _time(milliseconds: int) -> datetime:
    return datetime.fromtimestamp(milliseconds / 1000).astimezone()
