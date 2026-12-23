from datetime import date

from app.ask_notes.retrieve import RetrievedChunk
from app.rag_evals.golden import GoldenCase, load_golden, load_notes
from app.rag_evals.harness import resolve_note_ids, run_eval
from app.rag_evals.retrievers import VectorRetriever
from app.rag_evals.threshold import ThresholdRetriever, format_sweep, sweep
from app.core.search_filters import SearchFilters

CASE = GoldenCase.model_validate(
    {"id": "g001", "question": "X-ray?", "kind": "keyword", "relevant": [{"note": "n06", "passage": "no X-ray was needed"}]}
)


def chunk(note_id: int, text: str, score: float) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=1, note_id=note_id, position=0, start=0, end=len(text), text=text,
        score=score, body_part=None, severity=None, note_date=date(2026, 4, 6),
    )


RIGHT = chunk(6, "She said no X-ray was needed.", 0.62)
WEAK = chunk(9, "Something unrelated.", 0.35)


class Fixed:
    name = "fixed"

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        return [RIGHT, WEAK]


def test_threshold_retriever_drops_weak_chunks() -> None:
    retriever = ThresholdRetriever(Fixed(), 0.5)
    assert retriever.name == "fixed>=0.5"
    assert retriever.search("q", 5) == [RIGHT]


def test_a_strict_threshold_costs_recall_and_a_loose_one_keeps_unanswerables() -> None:
    rows = sweep([(CASE, [RIGHT, WEAK])], [[WEAK]], {"n06": 6}, [0.3, 0.5, 0.7])
    assert [(r.recall, r.unanswerable_kept) for r in rows] == [(1.0, 1), (1.0, 0), (0.0, 0)]
    assert "0.50" in format_sweep(rows, 1)


def test_date_filters_lift_filtered_questions(eval_user: str) -> None:
    """The vague filtered questions are found far more often with their date filter."""
    cases = [c for c in load_golden() if c.kind == "filtered"]
    note_ids = resolve_note_ids(load_notes(), eval_user)
    retriever = VectorRetriever("nomic-embed-text", eval_user)
    without = sum(r.score.hit for r in run_eval(retriever, cases, note_ids, use_filters=False))
    with_filters = sum(r.score.hit for r in run_eval(retriever, cases, note_ids, use_filters=True))
    assert with_filters > without
