"""What the reader tells, against answers as Paperless-AI 4.11.0 gave them, with made-up content."""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from steuer import reader, settings
from steuer.settings import Settings

TITLE, REASON = "Rechnung Lindenstraße 12", "connect ECONNREFUSED Musterbank"
START = 1_766_100_000_000
CALM = {
    "running": False, "paused": False, "automatic": True, "scanning": False, "current": [], "queued": 0,
    "lastScanAt": START, "nextScanAt": START + 60_000, "lastError": None, "rateLimitedUntil": None, "pauseReason": None,
    "lastProcessed": {"documentId": 3, "title": TITLE, "processedAt": START}, "processedToday": 1, "rounds": None,
    "counts": {"processed": 3, "failed": 0, "skipped": 0},
}  # fmt: skip
CURRENT = {"documentId": 7, "title": TITLE, "source": "scan", "startedAt": START, "stage": "analyzing"}


def problem(number: int, status: str, attempts: int, at: int = START) -> dict:
    return {"documentId": number, "title": TITLE, "status": status, "reason": REASON, "attempts": attempts,
            "updatedAt": at, "url": "http://localhost/7"}  # fmt: skip


@pytest.fixture
def answers():
    """A reader that answers what the test says. Without the key, or for another address, it refuses."""
    said = {"status": CALM, "failed": [], "skipped": []}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            name = self.path.partition("status=")[2] or self.path.rpartition("/")[2]
            answer = said[name] if self.headers["x-api-key"] == "schluessel" else 401
            if answer == "slow":
                time.sleep(1)
            body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
            self.send_response(answer if isinstance(answer, int) else 200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    said["url"] = f"http://127.0.0.1:{server.server_port}"
    yield said
    server.shutdown()
    server.server_close()


def ask(answers: dict, key: str = "schluessel") -> reader.Reader:
    return reader.Reader(answers["url"], key)


def at(milliseconds: int) -> datetime:
    return datetime.fromtimestamp(milliseconds / 1000).astimezone()


def test_what_it_reads_and_since_when(answers):
    assert ask(answers).status() == reader.State(None, None, None)
    answers["status"] = CALM | {"running": True, "current": [CURRENT]}
    assert ask(answers).status() == reader.State(7, at(START), None)


def test_pause_counts_only_if_the_model_is_the_reason(answers):
    until = START + 30_000
    answers["status"] = CALM | {"rateLimitedUntil": until, "pauseReason": "ai_unavailable"}
    assert ask(answers).status() == reader.State(None, None, at(until))
    answers["status"] = CALM | {"rateLimitedUntil": until, "pauseReason": "archive_unavailable"}
    assert ask(answers).status() == reader.State(None, None, None)


def test_problems_are_what_it_will_not_try_again(answers):
    answers["failed"] = [problem(4, "failed", 3), problem(5, "failed", 2)]
    answers["skipped"] = [problem(6, "skipped", 0, START + 1000)]
    assert ask(answers).problems() == {4: at(START), 6: at(START + 1000)}


def test_no_title_and_no_error_text_leaves_the_module(answers):
    answers["status"] = CALM | {"current": [CURRENT], "lastError": REASON}
    answers["failed"] = [problem(4, "failed", 3)]
    said = f"{ask(answers).status()} {ask(answers).problems()}"
    assert not any(word in said for word in re.split(r"\W+", f"{TITLE} {REASON}") if len(word) > 2)


@pytest.mark.parametrize("answer", [500, b"<html>", b"", [], {}, None, {"current": [{}], "rateLimitedUntil": "bald"}])
def test_an_unexpected_answer_is_none(answers, answer):
    answers["status"] = answers["failed"] = answer
    assert ask(answers).status() is None
    if answer not in ([], {}):  # no problems at all is a proper answer
        assert ask(answers).problems() is None


def test_wrong_key_missing_key_slow_and_absent_reader_are_none(answers, monkeypatch):
    assert ask(answers, "falsch").status() is None and ask(answers, "falsch").problems() is None
    assert ask(answers, "").status() is None
    monkeypatch.setattr(reader, "PATIENCE", 0.2)
    answers["status"] = "slow"
    assert ask(answers).status() is None
    assert reader.Reader("http://127.0.0.1:9", "schluessel").status() is None


def test_address_in_the_container_and_on_the_pc():
    inside = reader.of(Settings({"LESER_URL": "http://leser:3000", "LESER_KEY": "k"}))
    assert (inside.url, inside.key) == ("http://leser:3000", "k")
    assert reader.of(Settings({"PORT_LESER": "18031"})).url == "http://127.0.0.1:18031"
    assert "LESER_KEY" in settings.SECRET_KEYS
