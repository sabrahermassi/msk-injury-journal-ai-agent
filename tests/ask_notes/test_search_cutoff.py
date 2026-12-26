import pytest

from app.ask_notes import answer
from app.ask_notes import retrieve as retrieve_module
from app.ask_notes.best_search import RERANK_CUTOFF
from app.ask_notes.retrieve import RetrievedChunk
from app.core import query_log
from app.core.search_filters import SearchFilters


def chunk(chunk_id: int, score: float, document: bool = False) -> RetrievedChunk:
    if document:
        return RetrievedChunk(chunk_id=chunk_id, document_id=3, position=0, page=1, text="x", score=score, body_part=None, severity=None, note_date=None)
    return RetrievedChunk(chunk_id=chunk_id, note_id=1, position=0, start=0, end=1, text="x", score=score, body_part=None, severity=None, note_date=None)


def search_with(monkeypatch: pytest.MonkeyPatch, found: list[RetrievedChunk]) -> list[RetrievedChunk]:
    monkeypatch.setattr(answer, "with_exact_filters", lambda question, filters, user_id, embed_model: filters)
    monkeypatch.setattr(answer, "best_search", lambda q, m, f, k, u: found)
    return answer.search_chunks("knee?", "nomic-embed-text", None, 5, "u1")


def test_a_chunk_is_kept_at_the_cutoff_and_dropped_under_it_for_notes_and_pdfs_alike(monkeypatch: pytest.MonkeyPatch) -> None:
    found = [chunk(1, 2.0), chunk(2, RERANK_CUTOFF, document=True), chunk(3, RERANK_CUTOFF - 0.01), chunk(4, -12.0, document=True)]
    assert [c.chunk_id for c in search_with(monkeypatch, found)] == [1, 2]


def test_when_every_chunk_is_under_the_cutoff_nothing_goes_to_the_model(monkeypatch: pytest.MonkeyPatch) -> None:
    assert search_with(monkeypatch, [chunk(1, -11.0), chunk(2, -12.5, document=True)]) == []


def test_the_cutoff_is_minilm_s_not_a_cosine() -> None:
    assert RERANK_CUTOFF == -10.0 and answer.MIN_SCORE == 0.65  # the 0.65 stays for "out of scope" on cosines only


def test_the_log_gets_the_kept_chunks_and_how_many_the_cutoff_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    with query_log.tracing("ask_notes", user_id="test-user") as trace:
        search_with(monkeypatch, [chunk(1, 1.0), chunk(2, -11.0), chunk(3, -13.0)])
    assert (trace.chunk_ids, trace.scores, trace.dropped_by_threshold) == ([1], [1.0], 2)


def test_filters_still_reach_the_search(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[SearchFilters | None] = []
    monkeypatch.setattr(answer, "with_exact_filters", lambda question, filters, user_id, embed_model: filters)

    def fake_search(question: str, embed_model: str, filters: SearchFilters | None, top_k: int, user_id: str) -> list[RetrievedChunk]:
        seen.append(filters)
        return []

    monkeypatch.setattr(answer, "best_search", fake_search)
    answer.search_chunks("knee?", "nomic-embed-text", SearchFilters(body_part="knee"), 5, "u1")
    assert seen == [SearchFilters(body_part="knee")]


def test_a_named_doctor_or_date_skips_the_cutoff_and_is_logged_as_nothing_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.ask_notes.retrieve import DocumentFilters

    found = [chunk(1, 2.0, document=True), chunk(2, -10.9, document=True), chunk(3, -13.0, document=True)]
    monkeypatch.setattr(answer, "with_exact_filters", lambda question, filters, user_id, embed_model: DocumentFilters(doctor="Marlow"))
    monkeypatch.setattr(answer, "best_search", lambda q, m, f, k, u: found)
    with query_log.tracing("ask_notes", user_id="test-user") as trace:
        kept = answer.search_chunks("What did Dr. Marlow say?", "nomic-embed-text", None, 5, "u1")
    assert [c.chunk_id for c in kept] == [1, 2, 3] and trace.dropped_by_threshold == 0


def test_a_short_pdf_is_given_whole_and_a_note_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    note = RetrievedChunk(chunk_id=1, note_id=1, position=0, text="note", score=2.0, body_part=None, severity=None, note_date=None)
    title = RetrievedChunk(
        chunk_id=2, document_id=7, position=0, text="title", score=1.0, body_part=None, severity=None, note_date=None
    )
    rows: list[tuple[object, ...]] = [(2, 7, 0, "title", None, None, 1, None, "a.pdf", None), (3, 7, 1, "finding", None, None, 1, "Findings", "a.pdf", None)]

    class Connection:
        def __enter__(self) -> "Connection":
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def execute(self, sql: str, params: dict[str, object]) -> "Connection":
            assert params["user_id"] == "u1"
            return self

        def fetchall(self) -> list[tuple[object, ...]]:
            return rows

    monkeypatch.setattr(retrieve_module, "connect", lambda **kwargs: Connection())
    found = retrieve_module.with_whole_short_documents([title, note], "model", "u1")
    assert [c.text for c in found] == ["title", "note", "finding"]
    assert retrieve_module.with_whole_short_documents([note], "model", "u1") == [note]
