"""The Journal's queries on a real Postgres: exact filters, newest first, text matches, one user only."""

import os
import uuid
from collections.abc import Iterator
from datetime import date

import pytest

from app.ask_notes.retrieve import RetrievedChunk
from app.ask_notes.setup_db import setup_db
from app.core.db import connect
from app.journal.notes import TimelinePoint, body_parts, journal_notes, timeline
from app.semantic_search.search import SearchFilters

# These tests need a real Postgres (docker compose up -d). Without DATABASE_URL they are skipped.
pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)")

MODEL = "nomic-embed-text"


def vector(x: float, y: float) -> list[float]:
    """A 768-number vector pointing in direction (x, y): close directions = close meaning."""
    return [x, y] + [0.0] * 766


# Each test note: (text, its chunks' vectors, body part, severity, date). Fake notes, safe to print.
NOTES = [
    ("knee pain after running", [vector(1.0, 0.0)], "Right knee", 4, date(2026, 3, 3)),
    ("knee swollen after the hike", [vector(0.9, 0.1)], "knee", 7, date(2026, 7, 5)),
    ("lower back hurts when bending", [vector(0.5, 0.5)], "lower back", 5, date(2026, 3, 9)),
    ("cut finger chopping onions, then the knee", [vector(0.0, 1.0), vector(0.95, 0.05)], "finger", 3, date(2026, 3, 14)),
    ("ankle sprain, no date", [vector(0.8, 0.2)], "left ankle", 8, None),
]


@pytest.fixture
def user(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A unique user with the test notes saved."""
    setup_db()
    user_id = f"test-{uuid.uuid4()}"
    with connect() as conn:
        for text, vectors, body_part, severity, note_date in NOTES:
            row = conn.execute(
                "INSERT INTO notes (user_id, content_hash, text, body_part, severity, note_date)"
                " VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
                (user_id, str(uuid.uuid4()), text, body_part, severity, note_date),
            ).fetchone()
            assert row is not None
            for position, vec in enumerate(vectors):
                conn.execute(
                    "INSERT INTO chunks (note_id, position, start_offset, end_offset, text, embedding, embed_model)"
                    " VALUES (%s, %s, 0, %s, %s, %s::vector, %s)",
                    (row[0], position, len(text), text, str(vec), MODEL),
                )
    yield user_id
    with connect() as conn:
        conn.execute("DELETE FROM notes WHERE user_id = %s", (user_id,))


def texts(user: str, filters: SearchFilters | None = None, query: str | None = None) -> list[str]:
    return [n.text for n in journal_notes(filters, query, MODEL if query else None, user_id=user)]


def test_without_text_the_newest_come_first_and_undated_last(user: str) -> None:
    assert texts(user) == [
        "knee swollen after the hike", "cut finger chopping onions, then the knee",
        "lower back hurts when bending", "knee pain after running", "ankle sprain, no date",
    ]
    assert all(n.score is None for n in journal_notes(user_id=user))


def test_filters_are_exact(user: str) -> None:
    assert texts(user, SearchFilters(body_part="knee")) == ["knee swollen after the hike", "knee pain after running"]
    assert texts(user, SearchFilters(min_severity=7)) == ["knee swollen after the hike", "ankle sprain, no date"]
    march = SearchFilters(date_from=date(2026, 3, 1), date_to=date(2026, 3, 31))
    assert texts(user, march) == [
        "cut finger chopping onions, then the knee", "lower back hurts when bending", "knee pain after running"]
    assert texts(user, SearchFilters(body_part="knee", min_severity=5, date_to=date(2026, 6, 1))) == []


def fake_search(monkeypatch: pytest.MonkeyPatch, user: str, scores: dict[str, float]) -> list[tuple[object, ...]]:
    """best_search faked (no Ollama, no MiniLM): one chunk per note text, with the score given."""
    by_text = ids(user)
    calls: list[tuple[object, ...]] = []

    def search(question: str, embed_model: str, filters: SearchFilters | None, top_k: int, user_id: str,
               documents: bool = True) -> list[RetrievedChunk]:
        assert documents is False  # the journal lists notes only: a PDF chunk must not take a slot
        calls.append((question, embed_model, filters, top_k, user_id))
        return [RetrievedChunk(chunk_id=i, note_id=by_text[text], position=0, start=0, end=1, text=text[:1],
                               score=score, body_part=None, severity=None, note_date=None)
                for i, (text, score) in enumerate(scores.items())]

    monkeypatch.setattr("app.journal.notes.best_search", search)
    return calls


def test_with_text_the_best_match_comes_first_and_unrelated_notes_go(user: str, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_search(monkeypatch, user, {
        "knee pain after running": 8.5, "knee swollen after the hike": 6.0, "lower back hurts when bending": -11.9})
    ranked = journal_notes(SearchFilters(body_part="knee"), "knee", MODEL, user_id=user)
    assert [(n.text, n.score) for n in ranked] == [("knee pain after running", 8.5), ("knee swollen after the hike", 6.0)]
    assert calls == [("knee", MODEL, SearchFilters(body_part="knee"), 50, user)]  # the filters go to the search


def test_nonsense_text_lists_nothing(user: str, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_search(monkeypatch, user, {"knee pain after running": -12.0, "lower back hurts when bending": -11.6})
    assert texts(user, query="zzqx") == []


def test_another_users_note_ids_are_never_shown(user: str, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_search(monkeypatch, user, {"knee pain after running": 8.5})
    assert journal_notes(None, "knee", MODEL, user_id=f"test-{uuid.uuid4()}") == []


def test_percent_sign_in_a_filter_is_not_a_wildcard(user: str) -> None:
    assert texts(user, SearchFilters(body_part="%")) == []


def test_only_this_users_notes(user: str) -> None:
    other = f"test-{uuid.uuid4()}"
    assert journal_notes(user_id=other) == []
    assert body_parts(other) == []
    assert timeline(other) == []


def test_body_parts_are_lower_case_and_listed_once(user: str) -> None:
    assert body_parts(user) == ["finger", "knee", "left ankle", "lower back", "right knee"]


def ids(user: str) -> dict[str, int]:
    with connect() as conn:
        return dict(conn.execute("SELECT text, id FROM notes WHERE user_id = %s", (user,)).fetchall())


def test_timeline_is_oldest_first_and_skips_notes_without_a_date(user: str) -> None:
    by_text = ids(user)
    assert timeline(user) == [
        TimelinePoint(note_id=by_text["knee pain after running"], note_date=date(2026, 3, 3),
                      body_part="right knee", severity=4),
        TimelinePoint(note_id=by_text["lower back hurts when bending"], note_date=date(2026, 3, 9),
                      body_part="lower back", severity=5),
        TimelinePoint(note_id=by_text["cut finger chopping onions, then the knee"], note_date=date(2026, 3, 14),
                      body_part="finger", severity=3),
        TimelinePoint(note_id=by_text["knee swollen after the hike"], note_date=date(2026, 7, 5),
                      body_part="knee", severity=7),
    ]  # the ankle note has no date: it can't go on a chart


def test_timeline_skips_notes_without_a_severity_or_body_part(user: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE notes SET severity = NULL WHERE user_id = %s AND body_part = 'finger'", (user,))
        conn.execute("UPDATE notes SET body_part = '' WHERE user_id = %s AND body_part = 'lower back'", (user,))
    assert [p.body_part for p in timeline(user)] == ["right knee", "knee"]


def test_timeline_cap_keeps_the_newest_notes_in_date_order(user: str) -> None:
    assert [p.note_date for p in timeline(user, limit=2)] == [date(2026, 3, 14), date(2026, 7, 5)]
