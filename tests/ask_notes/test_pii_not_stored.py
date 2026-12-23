"""A question that holds a name, an email and a phone number: none of them is stored in the query log, in a log line or in the
guard's memory. (The query log has no text field at all; this test is the proof that stays true if one is ever added.)"""

import dataclasses
import json
import logging
import re
from datetime import date

import pytest

from app.ask_notes import guard
from app.ask_notes.answer import ask
from app.ask_notes.retrieve import RetrievedChunk
from app.core import query_log, redact

QUESTION = "Dr. Sarah Lee said to call 555-123-4567 or write alex.sample@example.com: did I need an X-ray?"
RAW = ["Sarah Lee", "555-123-4567", "alex.sample@example.com"]
CHUNK = RetrievedChunk(chunk_id=7, note_id=70, position=0, start=0, end=44, text="Saw Dr. Lambert. She said no X-ray was needed.",
                       score=0.9, body_part="ankle", severity=6, note_date=date(2026, 4, 6))
GOOD = json.dumps({"answer": "No X-ray was needed.", "quotes": [{"chunkId": 1, "text": "She said no X-ray was needed"}]})


@pytest.fixture
def redacting_logs() -> object:
    original = logging.getLogRecordFactory()
    redact._installed = False
    redact.install_log_redaction()
    yield
    logging.setLogRecordFactory(original)
    redact._installed = False


def test_no_raw_name_email_or_phone_reaches_the_query_log_a_log_line_or_the_guard_memory(
    monkeypatch: pytest.MonkeyPatch, saved_traces: list[query_log.QueryTrace], caplog: pytest.LogCaptureFixture, redacting_logs: object
) -> None:
    monkeypatch.setenv("EMBED_MODEL", "nomic-embed-text")
    monkeypatch.setenv("GUARD_MODEL", "llama-guard3:8b")
    monkeypatch.setattr("app.ask_notes.answer.best_search", lambda q, m, f, k, u: [CHUNK])
    monkeypatch.setattr("app.ask_notes.answer.chat", lambda messages, model=None: GOOD)
    monkeypatch.setattr(guard, "ask_guard", lambda text, model: "safe")
    guard.forget_verdicts()

    with caplog.at_level(logging.DEBUG):
        with query_log.tracing("ask_notes", user_id="test-user"):
            assert guard.guard_says_crisis(QUESTION) is False  # the guard remembers its verdict
            result = ask(QUESTION, "nomic-embed-text", user_id="test-user")
        logging.getLogger("probe").warning("a careless line: %s", QUESTION)  # even a line written by mistake is redacted

    assert not result.refused
    stored = json.dumps([dataclasses.asdict(trace) for trace in saved_traces], default=str)
    logged = "\n".join(record.getMessage() for record in caplog.records)
    remembered = " ".join(guard._verdicts)
    for raw in RAW:
        assert raw not in stored, f"{raw} is in the query log row"
        assert raw not in logged, f"{raw} is in a log line"
        assert raw not in remembered, f"{raw} is in the guard's memory"
    assert "[NAME]" in logged and "[PHONE]" in logged and "[EMAIL]" in logged  # the careless line shows the placeholders
    assert all(re.fullmatch(r"[0-9a-f]{64}", key) for key in guard._verdicts)  # keys are hashes, never the message
