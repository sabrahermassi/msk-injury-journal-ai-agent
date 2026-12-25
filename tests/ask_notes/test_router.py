from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.agent import router as agent_router
from app.api import app
from tests.conftest import TEST_USER
from app.ask_notes.ingest import Note, NoteFields

client = TestClient(app, base_url="http://localhost")


@pytest.fixture
def saved(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A fake ingest_note that records each note, so tests can check it was (or wasn't) called."""
    notes: list[str] = []

    def fake_ingest(text: str, model: str, user_id: str) -> dict[str, object]:
        notes.append(text)
        return {"note_id": 1, "created": True, "chunks": 1}

    monkeypatch.setattr("app.ask_notes.router.ingest_note", fake_ingest)
    monkeypatch.setenv("EMBED_MODEL", "nomic-embed-text")
    return notes


def test_nul_character_is_rejected_before_saving(saved: list[str]) -> None:
    assert client.post("/notes", json={"text": "knee\x00pain"}).status_code == 422
    assert saved == []


def test_removed_question_endpoints_are_gone() -> None:
    """Since Project 4.1 every question goes through /agent/stream."""
    for path in ("/retrieve", "/ask", "/ask/stream"):
        assert client.post(path, json={"question": "knee"}).status_code == 404


@pytest.fixture
def fixes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, NoteFields]]:
    """A fake fix_fields: note 5 is the user's, every other id isn't."""
    received: list[tuple[int, NoteFields]] = []

    def fake(note_id: int, fields: NoteFields, user_id: str) -> Note | None:
        received.append((note_id, fields))
        if note_id != 5:
            return None
        return Note(id=5, text="knee pain", body_part=fields.body_part, severity=fields.severity, note_date=fields.note_date)

    monkeypatch.setattr("app.ask_notes.router.fix_fields", fake)
    return received


def test_fixing_fields_returns_the_corrected_note(fixes: list[tuple[int, NoteFields]]) -> None:
    body = {"body_part": " knee ", "severity": 3, "note_date": "2026-04-03"}
    response = client.put("/notes/5/fields", json=body)
    assert response.status_code == 200
    assert response.json() == {"id": 5, "text": "knee pain", "body_part": "knee", "severity": 3, "note_date": "2026-04-03"}
    assert fixes == [(5, NoteFields(body_part="knee", severity=3, note_date=date(2026, 4, 3)))]


def test_null_or_blank_clears_a_field(fixes: list[tuple[int, NoteFields]]) -> None:
    client.put("/notes/5/fields", json={"body_part": "   ", "severity": None, "note_date": None})
    assert fixes == [(5, NoteFields(body_part=None, severity=None, note_date=None))]


def test_someone_elses_or_a_missing_note_is_404(fixes: list[tuple[int, NoteFields]]) -> None:
    assert client.put("/notes/6/fields", json=ALL).status_code == 404


ALL = {"body_part": "knee", "severity": 3, "note_date": "2026-04-03"}


@pytest.mark.parametrize("body", [
    {**ALL, "severity": 0},
    {**ALL, "severity": 11},
    {**ALL, "severity": 2.5},
    {**ALL, "note_date": "2026-02-30"},
    {**ALL, "note_date": "last spring"},
    {**ALL, "body_part": "knee\x00"},
    {**ALL, "body_part": "x" * 101},
    {**ALL, "injury": "sprain"},
    {"body_part": "knee"},  # a missing key would clear that field: all three are required
    {"body_part": "knee", "severity": 3},
    {},
])
def test_bad_fields_are_rejected_before_the_database(body: dict[str, Any], fixes: list[tuple[int, NoteFields]]) -> None:
    assert client.put("/notes/5/fields", json=body).status_code == 422
    assert fixes == []


def test_the_chats_forget_after_a_delete_and_not_after_a_404(monkeypatch: pytest.MonkeyPatch) -> None:
    forgotten: list[str] = []
    monkeypatch.setattr(agent_router.conversations, "forget_memories", forgotten.append)
    monkeypatch.setattr("app.ask_notes.router.delete_note", lambda note_id, user_id: note_id == 5)
    assert client.delete("/notes/6").status_code == 404 and forgotten == []
    response = client.delete("/notes/5")
    assert response.status_code == 204 and response.content == b"" and forgotten == [TEST_USER]
