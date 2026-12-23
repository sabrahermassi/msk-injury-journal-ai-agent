import os
import uuid
from collections.abc import Iterator
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.api import app
from app.ask_notes.ingest import NoteFields, fix_fields, ingest_note
from app.ask_notes.setup_db import setup_db
from app.core.db import connect
from app.semantic_search.extraction.schema import Injury

# These tests need a real Postgres (docker compose up -d). Without DATABASE_URL they are skipped.
pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)")

FIELDS = Injury(injury="sprain", body_part="ankle", severity=6, cause="curb", date="2026-04-02")
MODEL = "nomic-embed-text"


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Fake models that count their calls."""
    counts = {"extract": 0, "embed": 0}

    def fake_extract(text: str) -> Injury:
        counts["extract"] += 1
        return FIELDS

    def fake_embed(texts: list[str], model: str) -> list[list[float]]:
        counts["embed"] += 1
        return [[1.0] + [0.0] * 767 for _ in texts]

    monkeypatch.setattr("app.ask_notes.ingest.extract", fake_extract)
    monkeypatch.setattr("app.ask_notes.ingest.embed_documents", fake_embed)
    monkeypatch.setenv("EMBED_MODEL", MODEL)
    setup_db()
    return counts


@pytest.fixture
def user() -> Iterator[str]:
    """A user of this test only. Its notes, and their chunks, are deleted after the test."""
    name = f"test-{uuid.uuid4()}"
    yield name
    with connect() as conn:
        conn.execute("DELETE FROM notes WHERE user_id = %s", (name,))


def long_note() -> str:
    first = f"April 2, 2026\n\ntest-run-{uuid.uuid4()}. I rolled my left ankle on the curb, a 6 out of 10. "
    return first + "It swelled up a lot. " * 30


def chunk_count(note_id: int) -> int:
    with connect() as conn:
        row = conn.execute("SELECT count(*) FROM chunks WHERE note_id = %s", (note_id,)).fetchone()
    assert row is not None
    return int(row[0])


def test_saves_note_fields_and_chunks(calls: dict[str, int], user: str) -> None:
    result = ingest_note(long_note(), MODEL, user_id=user)
    assert result.created and result.chunks > 1
    assert chunk_count(result.note_id) == result.chunks
    with connect() as conn:
        row = conn.execute("SELECT body_part, severity, note_date::text FROM notes WHERE id = %s", (result.note_id,)).fetchone()
    assert row == ("left ankle", 6, "2026-04-02")  # checked against the note's text (experiment 4)


def test_saving_twice_does_not_duplicate(calls: dict[str, int], user: str) -> None:
    text = long_note()
    first = ingest_note(text, MODEL, user_id=user)
    second = ingest_note(text, MODEL, user_id=user)
    assert second.note_id == first.note_id
    assert not second.created
    assert chunk_count(first.note_id) == first.chunks
    assert calls == {"extract": 1, "embed": 1}  # the second save made no model calls


def test_a_note_without_a_date_line_is_saved_without_a_date(calls: dict[str, int], user: str) -> None:
    """Experiment 4: the model said 2026-04-02, but the note names no day: that date is dropped."""
    result = ingest_note(f"test-run-{uuid.uuid4()}. Sore knee today.", MODEL, user_id=user)
    with connect() as conn:
        row = conn.execute("SELECT note_date FROM notes WHERE id = %s", (result.note_id,)).fetchone()
    assert row == (None,)


def test_a_wrong_date_from_the_model_is_replaced_by_the_notes_own(
    calls: dict[str, int], user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.ask_notes.ingest.extract", lambda text: FIELDS.model_copy(update={"date": "last spring"}))
    result = ingest_note(long_note(), MODEL, user_id=user)
    with connect() as conn:
        row = conn.execute("SELECT note_date::text FROM notes WHERE id = %s", (result.note_id,)).fetchone()
    assert row == ("2026-04-02",)


def test_post_notes_endpoint(calls: dict[str, int]) -> None:
    client = TestClient(app, base_url="http://localhost")
    text = long_note()
    first = client.post("/notes", json={"text": text})
    assert first.status_code == 200
    try:
        again = client.post("/notes", json={"text": text})
        assert first.json()["created"] is True
        assert again.json() == {**first.json(), "created": False}
    finally:  # the route saves as the user "demo", so this note is deleted by its id
        with connect() as conn:
            conn.execute("DELETE FROM notes WHERE id = %s", (first.json()["note_id"],))


@pytest.mark.parametrize("body", [{"text": ""}, {"text": "   \n  "}, {"text": "x" * 20_001}, {"text": "knee\x00pain"}, {}])
def test_post_notes_rejects_bad_input(body: dict[str, str]) -> None:
    assert TestClient(app, base_url="http://localhost").post("/notes", json=body).status_code == 422


# --- Project 4.1: the Journal corrects the extracted fields ---


def fields_of(note_id: int) -> tuple[object, ...] | None:
    with connect() as conn:
        return conn.execute("SELECT body_part, severity, note_date::text FROM notes WHERE id = %s", (note_id,)).fetchone()


def test_fix_fields_replaces_the_extracted_ones(calls: dict[str, int], user: str) -> None:
    saved = ingest_note(long_note(), MODEL, user_id=user)
    fixed = fix_fields(saved.note_id, NoteFields(body_part="knee", severity=3, note_date=date(2026, 4, 3)), user_id=user)
    assert fixed is not None and (fixed.body_part, fixed.severity, fixed.note_date) == ("knee", 3, date(2026, 4, 3))
    assert fields_of(saved.note_id) == ("knee", 3, "2026-04-03")


def test_fix_fields_can_clear_a_wrong_field(calls: dict[str, int], user: str) -> None:
    saved = ingest_note(long_note(), MODEL, user_id=user)
    fix_fields(saved.note_id, NoteFields(body_part="ankle", severity=None, note_date=None), user_id=user)
    assert fields_of(saved.note_id) == ("ankle", None, None)


def test_another_users_note_cannot_be_fixed(calls: dict[str, int], user: str) -> None:
    saved = ingest_note(long_note(), MODEL, user_id=user)
    other = f"test-{uuid.uuid4()}"
    assert fix_fields(saved.note_id, NoteFields(body_part="knee", severity=1, note_date=None), user_id=other) is None
    assert fields_of(saved.note_id) == ("left ankle", 6, "2026-04-02")  # unchanged


def test_saving_the_same_text_again_keeps_the_fix(calls: dict[str, int], user: str) -> None:
    text = long_note()
    saved = ingest_note(text, MODEL, user_id=user)
    fix_fields(saved.note_id, NoteFields(body_part="knee", severity=3, note_date=None), user_id=user)
    ingest_note(text, MODEL, user_id=user)
    assert fields_of(saved.note_id) == ("knee", 3, None)
