from datetime import date

from app.ask_notes.retrieve import RetrievedChunk
from app.rag_evals.bm25 import BM25Retriever
from app.rag_evals.fusion import HybridRetriever, rrf
from app.rag_evals.golden import load_golden, load_notes
from app.rag_evals.harness import resolve_note_ids, run_eval
from app.rag_evals.retrievers import VectorRetriever, make_retriever
from app.core.search_filters import SearchFilters


def chunk(chunk_id: int, score: float = 0.5) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id, note_id=1, position=0, start=0, end=1, text=f"chunk {chunk_id}",
        score=score, body_part=None, severity=None, note_date=date(2026, 3, 3),
    )


def ids(chunks: list[RetrievedChunk]) -> list[int]:
    return [c.chunk_id for c in chunks]


def test_near_the_top_of_both_lists_beats_first_in_one() -> None:
    keyword = [chunk(1), chunk(2), chunk(3)]
    meaning = [chunk(4), chunk(2), chunk(5)]
    assert ids(rrf([keyword, meaning]))[0] == 2


def test_scores_are_ignored_only_ranks_count() -> None:
    """A huge BM25 score must not beat a chunk that both lists agree on."""
    keyword = [chunk(1, score=25.0), chunk(2, score=1.0)]
    meaning = [chunk(2, score=0.3)]
    assert ids(rrf([keyword, meaning])) == [2, 1]


def test_each_chunk_appears_once_with_its_rrf_score() -> None:
    fused = rrf([[chunk(1)], [chunk(1)]], k=60)
    assert ids(fused) == [1]
    assert fused[0].score == 2 / 61


def test_one_empty_list_leaves_the_other_in_order() -> None:
    assert ids(rrf([[chunk(3), chunk(1)], []])) == [3, 1]


class Fixed:
    def __init__(self, name: str, chunks: list[RetrievedChunk]) -> None:
        self.name = name
        self.chunks = chunks
        self.asked: list[int] = []

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        self.asked.append(top_k)
        return self.chunks[:top_k]


def test_hybrid_fetches_candidates_from_each_then_cuts_to_top_k() -> None:
    a, b = Fixed("a", [chunk(i) for i in range(30)]), Fixed("b", [chunk(i) for i in range(29, -1, -1)])
    results = HybridRetriever([a, b], candidates=20).search("q", top_k=5)
    assert a.asked == b.asked == [20]
    assert len(results) == 5


def test_hybrid_mode_on_the_golden_set(eval_user: str) -> None:
    """Real BM25 + word-based fake vectors on real Postgres: the hybrid runs and is a valid ranking."""
    assert make_retriever("hybrid", "nomic-embed-text").name == "hybrid"
    hybrid = HybridRetriever([BM25Retriever("nomic-embed-text", eval_user), VectorRetriever("nomic-embed-text", eval_user)])
    results = run_eval(hybrid, load_golden(), resolve_note_ids(load_notes(), eval_user))
    assert len(results) == 80
    assert sum(r.score.hit for r in results) >= 50
