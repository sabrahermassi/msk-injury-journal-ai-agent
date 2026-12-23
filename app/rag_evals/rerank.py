"""Reranking: a slower, more careful second look at the first search's candidates.

First-stage search (BM25, vector, hybrid) is fast and rough: it scores the question and each chunk
separately. A reranker reads the question and each candidate together, so it can tell "mentions the
ankle" from "answers the question about the ankle".

This first version uses your local LLM as the reranker (an "LLM-as-reranker"): one call per question
scores all 20 candidates from 0 to 10. A cross-encoder model or a hosted rerank API (for example
Cohere Rerank) are faster alternatives that need a new dependency or an API key.
"""

import logging

from pydantic import BaseModel, Field, ValidationError

from app.ask_notes.retrieve import RetrievedChunk
from app.core.llm import chat
from app.rag_evals.retriever import Retriever
from app.semantic_search.search import SearchFilters

logger = logging.getLogger(__name__)

CANDIDATES = 20  # retrieve 20, rerank, keep top k (5)

SYSTEM = """You rank note passages by how well they answer a question about the user's own injury notes.
Score every passage from 0 to 10:
10 = it directly answers the question
5 = it is about the same topic but does not answer it
0 = it is unrelated
Return JSON only: {"scores": [{"id": 1, "score": 7}, {"id": 2, "score": 0}, ...]} with one entry per passage."""


class PassageScore(BaseModel):
    id: int
    score: float = Field(ge=0, le=10)


class RerankReply(BaseModel):
    scores: list[PassageScore]


def build_messages(question: str, chunks: list[RetrievedChunk]) -> list[dict[str, str]]:
    passages = "\n\n".join(f"[{number}] {chunk.text}" for number, chunk in enumerate(chunks, start=1))
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"Question: {question}\n\nPassages:\n\n{passages}"},
    ]


def rerank(question: str, chunks: list[RetrievedChunk]) -> list[RetrievedChunk]:
    """The same chunks, best first by the LLM's score; score becomes score / 10.

    Ties keep the first-stage order. A passage the model forgot to score gets 0. If the reply is not
    valid JSON in the right shape, the first-stage order is kept: reranking can only help, never break.
    """
    if not chunks:
        return []
    raw = chat(build_messages(question, chunks))
    try:
        reply = RerankReply.model_validate_json(raw)
    except ValidationError:
        logger.warning("rerank reply was invalid, keeping the first-stage order")
        return chunks
    by_number = {s.id: s.score for s in reply.scores if 1 <= s.id <= len(chunks)}
    order = sorted(range(len(chunks)), key=lambda i: -by_number.get(i + 1, 0.0))  # stable: ties keep order
    return [chunks[i].model_copy(update={"score": by_number.get(i + 1, 0.0) / 10}) for i in order]


class RerankRetriever:
    """Any first-stage retriever, then the LLM reranker over its top CANDIDATES."""

    def __init__(self, inner: Retriever, candidates: int = CANDIDATES) -> None:
        self.inner = inner
        self.candidates = candidates
        self.name = f"{inner.name}+rerank"

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        candidates = self.inner.search(question, max(self.candidates, top_k), filters)
        return rerank(question, candidates)[:top_k]
