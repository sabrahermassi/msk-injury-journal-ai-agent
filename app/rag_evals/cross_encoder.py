"""Reranking with a cross-encoder: a small model trained only to score (question, passage) pairs.

The LLM reranker (rerank.py) asks a chat model to score 20 passages in one prompt and parse its JSON.
A cross-encoder is the usual tool instead: it reads the question and one passage together and returns
one number, for each of the 20 pairs. It cannot return bad JSON, and it is much smaller than the LLM.

It runs locally through sentence-transformers (PyTorch underneath): the model downloads once from
Hugging Face, then works offline, so notes never leave the machine.
"""

import re
from collections.abc import Callable
from functools import lru_cache

from app.ask_notes.retrieve import RetrievedChunk
from app.rag_evals.rerank import CANDIDATES
from app.rag_evals.retriever import Retriever
from app.core.search_filters import SearchFilters

# short name used in the mode (weighted-0.7+minilm) -> Hugging Face model id
MODELS = {
    "minilm": "cross-encoder/ms-marco-MiniLM-L-6-v2",  # ~22M parameters, fast, English
    "bge": "BAAI/bge-reranker-base",  # ~280M parameters, stronger, English and Chinese
}

Scorer = Callable[[list[tuple[str, str]]], list[float]]  # (question, passage) pairs in, one score each out


@lru_cache
def load_scorer(model_id: str) -> Scorer:
    """Load the model once per process (the first call downloads it), then reuse it."""
    # Imported here, not at the top: loading PyTorch is slow, and only these modes need it.
    from sentence_transformers import CrossEncoder

    model = CrossEncoder(model_id)
    return lambda pairs: [float(score) for score in model.predict(pairs)]


def passage_text(chunk: RetrievedChunk) -> str:
    """What the reranker reads: a note's text as it is, a PDF chunk's with its section and body part in front.

    "Balance drills daily." says nothing about an ankle or a plan. Only the reranker sees this line: the chunk keeps its own
    text, so the line can never be in a quote. A phrase works and a list does not ("PLAN | right ankle" stayed out of the
    top 5: docs/redesign/pdf-ingestion-spec.md, "Section title in the search, measured")."""
    if chunk.document_id is None:
        return chunk.text
    title = re.sub(r"^[\d.\s]+", "", chunk.section_title or "").strip().capitalize()  # "5. PLAN" -> "Plan"
    if chunk.body_part:
        about = f"{title} for the {chunk.body_part}" if title else f"About the {chunk.body_part}"
    else:
        about = title
    return f"{about}:\n{chunk.text}" if about else chunk.text


def cross_rerank(question: str, chunks: list[RetrievedChunk], scorer: Scorer) -> list[RetrievedChunk]:
    """The same chunks, best first by the cross-encoder's score; ties keep the first-stage order."""
    if not chunks:
        return []
    scores = scorer([(question, passage_text(chunk)) for chunk in chunks])
    order = sorted(range(len(chunks)), key=lambda i: -scores[i])  # stable: ties keep order
    return [chunks[i].model_copy(update={"score": scores[i]}) for i in order]


class CrossEncoderRetriever:
    """Any first-stage retriever, then a cross-encoder over its top CANDIDATES."""

    def __init__(self, inner: Retriever, short_name: str, candidates: int = CANDIDATES, scorer: Scorer | None = None) -> None:
        if short_name not in MODELS:
            raise ValueError(f"unknown cross-encoder {short_name!r}, choose from {sorted(MODELS)}")
        self.inner = inner
        self.model_id = MODELS[short_name]
        self.candidates = candidates
        self.scorer = scorer  # tests pass a fake; None loads the real model on the first search
        self.name = f"{inner.name}+{short_name}"

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        candidates = self.inner.search(question, max(self.candidates, top_k), filters)
        if not candidates:  # nothing to score: don't load (or download) the model
            return []
        scorer = self.scorer or load_scorer(self.model_id)
        return cross_rerank(question, candidates, scorer)[:top_k]
