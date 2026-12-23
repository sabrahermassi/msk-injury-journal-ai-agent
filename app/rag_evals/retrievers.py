"""Search methods behind one interface, so the harness can measure any of them the same way.

The strategy pattern: every retriever has a `name` and a `search` method with the same signature.
The harness only knows that interface; adding a search method never changes the harness.
"""

from app.ask_notes.retrieve import RetrievedChunk, retrieve
from app.rag_evals.bm25 import BM25Retriever
from app.rag_evals.cross_encoder import CrossEncoderRetriever
from app.rag_evals.fusion import HybridRetriever, WeightedRetriever
from app.rag_evals.rerank import RerankRetriever
from app.rag_evals.retriever import Retriever
from app.rag_evals.rewrite import (
    HydeRetriever,
    MultiQueryRetriever,
    RewriteRetriever,
)
from app.semantic_search.search import SearchFilters

EVAL_USER = "eval"  # the test notes are saved under this user, apart from your real notes


class VectorRetriever:
    """Project 2's search: pgvector cosine similarity, with the same field filters."""

    name = "vector"

    def __init__(self, embed_model: str, user_id: str = EVAL_USER, documents: bool = False) -> None:
        self.embed_model = embed_model
        self.user_id = user_id
        self.documents = documents  # also search the user's PDF chunks (off: notes only)

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        return retrieve(question, self.embed_model, filters, top_k, user_id=self.user_id, documents=self.documents)


MODES = [
    "bm25", "vector", "hybrid", "weighted-0.3", "weighted-0.5", "weighted-0.7",
    "hybrid+rerank", "weighted-0.7+rerank", "weighted-0.7+minilm", "weighted-0.7+bge",
    "hybrid+rewrite", "hybrid+multi-query", "hybrid+hyde",
    "weighted-0.7+rewrite+minilm", "weighted-0.7+multi-query+minilm", "weighted-0.7+hyde+minilm",
]


def make_retriever(mode: str, embed_model: str, user_id: str = EVAL_USER, documents: bool = False) -> Retriever:
    """The retriever for a mode name used on the command line. With `documents`, it searches the user's PDF chunks too."""
    if mode == "bm25":
        return BM25Retriever(embed_model, user_id, documents)
    if mode == "vector":
        return VectorRetriever(embed_model, user_id, documents)
    bm25, vector = BM25Retriever(embed_model, user_id, documents), VectorRetriever(embed_model, user_id, documents)
    if mode == "hybrid":
        return HybridRetriever([bm25, vector])
    if mode == "hybrid+rerank":
        return RerankRetriever(HybridRetriever([bm25, vector]))
    if mode == "hybrid+rewrite":
        return RewriteRetriever(HybridRetriever([bm25, vector]))
    if mode == "hybrid+multi-query":
        return MultiQueryRetriever(HybridRetriever([bm25, vector]))
    if mode == "hybrid+hyde":
        return HydeRetriever(HybridRetriever([bm25, vector]))
    # On the chosen pipeline: change the question, search with weighted 0.7, then MiniLM reranks
    # the 20 candidates against the ORIGINAL question (the rewrite is only used for searching).
    if mode == "weighted-0.7+rewrite+minilm":
        return CrossEncoderRetriever(RewriteRetriever(WeightedRetriever(bm25, vector, 0.7)), "minilm")
    if mode == "weighted-0.7+multi-query+minilm":
        return CrossEncoderRetriever(MultiQueryRetriever(WeightedRetriever(bm25, vector, 0.7)), "minilm")
    if mode == "weighted-0.7+hyde+minilm":
        return CrossEncoderRetriever(HydeRetriever(WeightedRetriever(bm25, vector, 0.7)), "minilm")
    if mode == "weighted-0.7+rerank":  # reranking on top of the chosen fusion
        return RerankRetriever(WeightedRetriever(bm25, vector, 0.7))
    if mode in ("weighted-0.7+minilm", "weighted-0.7+bge"):  # cross-encoder on top of weighted 0.7
        return CrossEncoderRetriever(WeightedRetriever(bm25, vector, 0.7), mode.removeprefix("weighted-0.7+"))
    if mode.startswith("weighted-"):  # weighted-0.7 = 0.7 x vector + 0.3 x BM25
        return WeightedRetriever(bm25, vector, float(mode.removeprefix("weighted-")))
    raise ValueError(f"unknown mode {mode!r}, choose from {MODES}")
