"""Hybrid search: run BM25 and vector search, then merge the two ranked lists into one.

Reciprocal rank fusion (RRF) merges by position, not by score. BM25 scores (0 to ~20) and cosine
scores (0 to 1) can't be compared, but "3rd in one list" means the same in both lists.

    RRF score of a chunk = sum over the lists it appears in of 1 / (K + its rank in that list)

With K = 60 (the value from the original paper), being near the top of both lists beats being
first in only one. A chunk missing from a list gets nothing from it.
"""

from app.ask_notes.retrieve import RetrievedChunk
from app.rag_evals.retriever import Retriever
from app.semantic_search.search import SearchFilters

RRF_K = 60
CANDIDATES = 20  # each search returns this many; fusion picks the final top k from them


def rrf(ranked_lists: list[list[RetrievedChunk]], k: int = RRF_K) -> list[RetrievedChunk]:
    """Merge ranked lists into one, best first. Each chunk appears once; its score becomes its RRF score."""
    scores: dict[int, float] = {}
    chunks: dict[int, RetrievedChunk] = {}
    for ranked in ranked_lists:
        for rank, chunk in enumerate(ranked, start=1):
            scores[chunk.chunk_id] = scores.get(chunk.chunk_id, 0.0) + 1 / (k + rank)
            chunks.setdefault(chunk.chunk_id, chunk)
    order = sorted(scores, key=lambda chunk_id: -scores[chunk_id])  # stable: ties keep first-seen order
    return [chunks[chunk_id].model_copy(update={"score": scores[chunk_id]}) for chunk_id in order]


class HybridRetriever:
    """BM25 + vector, each fetching CANDIDATES chunks, merged with RRF."""

    name = "hybrid"

    def __init__(self, retrievers: list[Retriever], candidates: int = CANDIDATES, k: int = RRF_K) -> None:
        self.retrievers = retrievers
        self.candidates = candidates
        self.k = k

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        lists = [r.search(question, max(self.candidates, top_k), filters) for r in self.retrievers]
        return rrf(lists, self.k)[:top_k]


# --- Weighted fusion: the alternative to RRF (step 7) ---


def min_max(chunks: list[RetrievedChunk]) -> dict[int, float]:
    """Scale one list's scores to 0..1: its best chunk gets 1, its worst 0. All equal: all get 1."""
    if not chunks:
        return {}
    low, high = min(c.score for c in chunks), max(c.score for c in chunks)
    if high == low:
        return {c.chunk_id: 1.0 for c in chunks}
    return {c.chunk_id: (c.score - low) / (high - low) for c in chunks}


def weighted(keyword: list[RetrievedChunk], meaning: list[RetrievedChunk], vector_weight: float) -> list[RetrievedChunk]:
    """vector_weight x scaled vector score + (1 - vector_weight) x scaled BM25 score, best first.

    A chunk missing from one list gets 0 from it. Unlike RRF, the size of the scores matters:
    a chunk far ahead in one list keeps its lead.
    """
    if not 0 <= vector_weight <= 1:
        raise ValueError(f"vector_weight must be between 0 and 1, got {vector_weight}")
    keyword_scaled, meaning_scaled = min_max(keyword), min_max(meaning)
    chunks = {c.chunk_id: c for c in [*keyword, *meaning]}
    combined = {
        chunk_id: vector_weight * meaning_scaled.get(chunk_id, 0.0) + (1 - vector_weight) * keyword_scaled.get(chunk_id, 0.0)
        for chunk_id in chunks
    }
    order = sorted(combined, key=lambda chunk_id: -combined[chunk_id])
    return [chunks[chunk_id].model_copy(update={"score": combined[chunk_id]}) for chunk_id in order]


class WeightedRetriever:
    """BM25 + vector, each fetching CANDIDATES chunks, merged by weighted scaled scores."""

    def __init__(self, bm25: Retriever, vector: Retriever, vector_weight: float, candidates: int = CANDIDATES) -> None:
        self.bm25 = bm25
        self.vector = vector
        self.vector_weight = vector_weight
        self.candidates = candidates
        self.name = f"weighted-{vector_weight}"

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        n = max(self.candidates, top_k)
        keyword, meaning = self.bm25.search(question, n, filters), self.vector.search(question, n, filters)
        return weighted(keyword, meaning, self.vector_weight)[:top_k]
