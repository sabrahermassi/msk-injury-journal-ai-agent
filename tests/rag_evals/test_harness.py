from datetime import date

import pytest

from app.ask_notes.retrieve import RetrievedChunk
from app.core.query_log import QueryTrace
from app.rag_evals.golden import GoldenCase, load_golden, load_notes
from app.rag_evals.harness import format_report, new_run_id, resolve_note_ids, run_eval
from app.rag_evals.retrievers import VectorRetriever
from app.core.search_filters import SearchFilters

CASE = GoldenCase.model_validate(
    {"id": "g001", "question": "X-ray?", "kind": "keyword", "relevant": [{"note": "n06", "passage": "no X-ray was needed"}]}
)


class FakeRetriever:
    """Returns the chunks it is given and remembers what it was asked."""

    name = "fake"

    def __init__(self, chunks: list[RetrievedChunk]) -> None:
        self.chunks = chunks
        self.calls: list[tuple[str, int, SearchFilters | None]] = []

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        self.calls.append((question, top_k, filters))
        return self.chunks[:top_k]


def chunk(chunk_id: int, note_id: int, text: str) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id, note_id=note_id, position=0, start=0, end=len(text), text=text,
        score=0.8, body_part=None, severity=None, note_date=date(2026, 4, 6),
    )


def test_each_question_is_one_eval_row(saved_traces: list[QueryTrace]) -> None:
    retriever = FakeRetriever([chunk(5, 9, "Other text."), chunk(6, 6, "She said no X-ray was needed.")])
    results = run_eval(retriever, [CASE], {"n06": 6}, k=5, run_id="run-1")
    assert results[0].score.reciprocal_rank == 0.5
    [trace] = saved_traces
    assert (trace.feature, trace.run_id, trace.case_id, trace.search_mode, trace.k) == ("eval", "run-1", "g001", "fake", 5)
    assert (trace.hit, trace.recall, trace.reciprocal_rank, trace.chunk_ids) == (True, 1.0, 0.5, [5, 6])
    assert trace.retrieval_ms is not None


def test_filters_are_passed_only_when_asked() -> None:
    case = GoldenCase.model_validate(
        {"id": "g077", "question": "Back?", "kind": "filtered", "relevant": [{"note": "n02", "passage": "lower back"}],
         "filters": {"date_from": "2026-03-01"}}
    )
    retriever = FakeRetriever([])
    run_eval(retriever, [case], {"n02": 2}, use_filters=False)
    run_eval(retriever, [case], {"n02": 2}, use_filters=True)
    assert [call[2] for call in retriever.calls] == [None, case.filters]


def test_report_lists_scores_per_kind_and_misses() -> None:
    results = run_eval(FakeRetriever([]), [CASE], {"n06": 6}, k=5)
    report = format_report("fake", results, 5)
    assert "keyword" in report and "Missed (1): g001" in report


# --- with a real database: the whole pipeline on the 20 test notes ---


def test_missing_test_notes_are_explained(eval_user: str) -> None:
    with pytest.raises(RuntimeError, match="load_notes"):
        resolve_note_ids({"n99": "a note that was never saved"}, eval_user)


def test_vector_search_end_to_end(eval_user: str, saved_traces: list[QueryTrace]) -> None:
    """Real Postgres, real chunks, fake (word-based) embeddings: the pipeline runs and scores make sense."""
    cases = load_golden()
    note_ids = resolve_note_ids(load_notes(), eval_user)
    assert len(note_ids) == 20
    results = run_eval(VectorRetriever("nomic-embed-text", eval_user), cases, note_ids, k=5)
    assert len(results) == len(saved_traces) == 80
    hits = sum(r.score.hit for r in results)
    assert hits >= 20  # random top 5 out of ~75 chunks would hit about 5; word matching does far better


def test_two_runs_started_in_the_same_second_get_different_ids() -> None:
    first, second = new_run_id("vector"), new_run_id("vector")
    assert first != second
    assert "-vector-" in first
