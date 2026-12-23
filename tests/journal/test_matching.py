"""Turning the best search's chunks into Journal notes. No database, no model."""

from typing import Self

import pytest

from app.ask_notes.retrieve import RetrievedChunk
from app.journal.notes import CLEAR_MATCH, MIN_MATCH, best_per_note, journal_notes


def chunk(note_id: int, score: float) -> RetrievedChunk:
    return RetrievedChunk(chunk_id=note_id * 10, note_id=note_id, position=0, start=0, end=1, text="x",
                          score=score, body_part=None, severity=None, note_date=None)


def test_each_note_keeps_its_best_chunk_best_note_first() -> None:
    chunks = [chunk(1, 2.0), chunk(2, 7.5), chunk(1, 4.0), chunk(3, 1.0)]
    assert best_per_note(chunks) == {2: 7.5, 1: 4.0, 3: 1.0}
    assert list(best_per_note(chunks)) == [2, 1, 3]


def test_notes_minilm_calls_unrelated_are_dropped() -> None:
    assert best_per_note([chunk(1, MIN_MATCH), chunk(2, MIN_MATCH - 0.01), chunk(3, -12.0)]) == {1: MIN_MATCH}


def test_nothing_found_never_reaches_the_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.journal.notes.best_search", lambda *args, **kwargs: [chunk(1, -12.0)])
    monkeypatch.setattr("app.journal.notes.connect", lambda **kwargs: pytest.fail("no query needed"))
    assert journal_notes("test-user", None, "zzqx", "nomic-embed-text") == []


def test_text_needs_an_embed_model() -> None:
    with pytest.raises(ValueError):
        journal_notes("test-user", None, "knee", None)


class FakeConnection:
    """Stands in for Postgres: the notes by id, for the BY_ID query."""

    def __init__(self, ids: list[int]) -> None:
        self.ids = ids

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def execute(self, sql: str, params: dict[str, object]) -> "FakeConnection":
        return self

    def fetchall(self) -> list[tuple[object, ...]]:
        return [(i, f"note {i}", "knee", 3, None) for i in self.ids]


def search_with(monkeypatch: pytest.MonkeyPatch, scores: list[float], shares_a_word: bool) -> list[str]:
    monkeypatch.setattr("app.journal.notes.best_search",
                        lambda *args, **kwargs: [chunk(i + 1, score) for i, score in enumerate(scores)])
    monkeypatch.setattr("app.journal.notes.shares_a_word", lambda *args: shares_a_word)
    monkeypatch.setattr("app.journal.notes.connect", lambda **kwargs: FakeConnection(list(range(1, len(scores) + 1))))
    return [n.text for n in journal_notes("test-user", None, "text", "nomic-embed-text")]


def test_nonsense_shows_nothing_even_above_the_note_cutoff(monkeypatch: pytest.MonkeyPatch) -> None:
    assert search_with(monkeypatch, [-11.3, -11.4], shares_a_word=False) == []  # "zzqx"


def test_a_shared_word_keeps_weak_matches(monkeypatch: pytest.MonkeyPatch) -> None:
    assert search_with(monkeypatch, [-11.3, -11.4], shares_a_word=True) == ["note 1", "note 2"]


def test_a_clear_match_shows_without_a_shared_word(monkeypatch: pytest.MonkeyPatch) -> None:
    assert search_with(monkeypatch, [CLEAR_MATCH, -11.4], shares_a_word=False) == ["note 1", "note 2"]
