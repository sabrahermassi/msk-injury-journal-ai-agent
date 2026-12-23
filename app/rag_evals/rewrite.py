"""Query transformation: let the LLM change the question before searching.

Three techniques, each wrapping a first-stage retriever (hybrid by default):
- rewrite: one clearer search query (expand abbreviations, drop chit-chat, use the words a note would use).
- multi-query: three different phrasings plus the original; each is searched, the lists are merged with RRF.
- HyDE (hypothetical document embeddings): the LLM writes a short made-up note entry that would answer
  the question, and we search with that. A fake answer often looks more like the real note than the
  question does.

Each can help or hurt, so each is a separate mode and is kept only if the numbers say so.
An invalid model reply always falls back to searching with the original question.
"""

import logging

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.ask_notes.retrieve import RetrievedChunk
from app.core.llm import chat
from app.rag_evals.fusion import rrf
from app.rag_evals.retriever import Retriever
from app.semantic_search.search import SearchFilters

logger = logging.getLogger(__name__)

REWRITE_SYSTEM = """You turn a question about the user's own injury notes into one search query.
Keep the meaning. Expand abbreviations, drop filler words, and use the plain words a diary entry would use
(for example "sewn up" -> "stitches", "physio" -> "physiotherapist").
Return JSON only: {"query": "..."}"""

MULTI_SYSTEM = """You help search the user's own injury notes.
Write 3 different search queries for the question: different words, same meaning.
Return JSON only: {"queries": ["...", "...", "..."]}"""

HYDE_SYSTEM = """You help search the user's own injury notes, written like a personal diary.
Write 2 or 3 sentences that could appear in such a note and would answer the question.
Make up plausible details; they are only used for searching and are never shown.
Return JSON only: {"passage": "..."}"""


class RewriteReply(BaseModel):
    # Strip before the length check: "     " is as useless as "", so it must fall back too.
    model_config = ConfigDict(str_strip_whitespace=True)
    query: str = Field(min_length=3, max_length=500)


class MultiReply(BaseModel):
    queries: list[str] = Field(min_length=1, max_length=5)


class HydeReply(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    passage: str = Field(min_length=10, max_length=1_500)


def ask_model(system: str, question: str) -> str:
    return chat([{"role": "system", "content": system}, {"role": "user", "content": question}])


def rewrite_query(question: str) -> str:
    """One clearer query, or the original question if the reply is invalid."""
    try:
        return RewriteReply.model_validate_json(ask_model(REWRITE_SYSTEM, question)).query
    except ValidationError:
        logger.warning("rewrite reply was invalid, searching with the original question")
        return question


def multi_queries(question: str) -> list[str]:
    """The original question first, then up to 3 new phrasings (empty or repeated ones dropped)."""
    try:
        extra = MultiReply.model_validate_json(ask_model(MULTI_SYSTEM, question)).queries
    except ValidationError:
        logger.warning("multi-query reply was invalid, searching with the original question only")
        extra = []
    queries = [question]
    for q in extra:
        if q.strip() and q.strip().lower() not in {x.lower() for x in queries}:
            queries.append(q.strip())
    return queries[:4]


def hyde_passage(question: str) -> str:
    """A made-up note passage that would answer the question, or the question if the reply is invalid."""
    try:
        return HydeReply.model_validate_json(ask_model(HYDE_SYSTEM, question)).passage
    except ValidationError:
        logger.warning("HyDE reply was invalid, searching with the original question")
        return question


class RewriteRetriever:
    """Search with one rewritten query."""

    def __init__(self, inner: Retriever) -> None:
        self.inner = inner
        self.name = f"{inner.name}+rewrite"

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        return self.inner.search(rewrite_query(question), top_k, filters)


class MultiQueryRetriever:
    """Search with the original and up to 3 rephrasings, merge the lists with RRF."""

    def __init__(self, inner: Retriever) -> None:
        self.inner = inner
        self.name = f"{inner.name}+multi-query"

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        lists = [self.inner.search(q, top_k, filters) for q in multi_queries(question)]
        return rrf(lists)[:top_k]


class HydeRetriever:
    """Search with a hypothetical answer instead of the question."""

    def __init__(self, inner: Retriever) -> None:
        self.inner = inner
        self.name = f"{inner.name}+hyde"

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        return self.inner.search(hyde_passage(question), top_k, filters)
