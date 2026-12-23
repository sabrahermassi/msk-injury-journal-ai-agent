"""The search the app answers from: Project 3's chosen pipeline, weighted 0.7 + MiniLM.

BM25 and vector search each fetch 20 chunks, their scores are fused 0.3 / 0.7, then the MiniLM
cross-encoder reads the question with each chunk and keeps the best top_k. Project 3 measured it
(finds the right note for 99% of questions, against 91% for hybrid), and Project 4.1 step 1 measured
the answers: 47 of 66 right, against 41 for plain vector search with the 0.65 cutoff
(docs/redesign/benchmark.md).

MiniLM's scores are not cosine similarities, so no 0.65 cutoff applies to them. FastAPI loads MiniLM
when it starts (warm_up, fix list #7), so the first question isn't about 6 s slower.
"""

import logging
from functools import lru_cache

from app.ask_notes.retrieve import RetrievedChunk
from app.rag_evals.cross_encoder import MODELS, load_scorer
from app.rag_evals.retriever import Retriever
from app.rag_evals.retrievers import make_retriever
from app.semantic_search.search import SearchFilters

logger = logging.getLogger(__name__)

BEST_MODE = "weighted-0.7+minilm"
RERANKER = BEST_MODE.rsplit("+", 1)[1]  # "minilm"
# A chunk MiniLM scores under this is not sent to the model; with none left the answer is "I could not find that in your notes."
# Measured on 80 note questions and 16 PDF questions with an answer, and 13 without: 87 of 89 found questions kept, 3 of 13
# unanswerable ones refused (docs/redesign/pdf-ingestion-spec.md, "Rerank cutoff, measured"). It belongs to MiniLM: measure again
# if the reranker changes. Only the answer uses it; the journal has its own (MIN_MATCH).
RERANK_CUTOFF = -10.0


def warm_up() -> None:
    """Load MiniLM now (at startup) instead of on the first question. If it can't load (no download yet and
    no network), the app still starts: the first search tries again and shows the real error."""
    try:
        load_scorer(MODELS[RERANKER])
    except Exception as error:  # noqa: BLE001  (startup must not fail over a model the first search retries)
        logger.warning("MiniLM did not load at startup (%s): the first search will load it", type(error).__name__)


@lru_cache
def retriever(embed_model: str, user_id: str, documents: bool = True) -> Retriever:
    """Built once per embedding model, user and scope; MiniLM itself is loaded once per process.
    documents=True: notes and PDF chunks (the answer); False: notes only (the journal, whose list shows notes)."""
    return make_retriever(BEST_MODE, embed_model, user_id, documents=documents)


def best_search(
    question: str, embed_model: str, filters: SearchFilters | None, top_k: int, user_id: str, documents: bool = True
) -> list[RetrievedChunk]:
    """The top_k chunks for the question, best first, with the same field filters as retrieve()."""
    return retriever(embed_model, user_id, documents).search(question, top_k, filters)
