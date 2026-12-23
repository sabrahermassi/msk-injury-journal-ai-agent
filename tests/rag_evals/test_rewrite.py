import json
from datetime import date

import pytest

from app.ask_notes.retrieve import RetrievedChunk
from app.rag_evals.cross_encoder import CrossEncoderRetriever
from app.rag_evals.retrievers import make_retriever
from app.rag_evals.rewrite import (
    HydeRetriever,
    MultiQueryRetriever,
    RewriteRetriever,
    hyde_passage,
    multi_queries,
    rewrite_query,
)
from app.core.search_filters import SearchFilters


def chunk(chunk_id: int) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id, note_id=1, position=0, start=0, end=1, text="", score=0.5,
        body_part=None, severity=None, note_date=date(2026, 3, 3),
    )


def fake_model(monkeypatch: pytest.MonkeyPatch, reply: str) -> None:
    monkeypatch.setattr("app.rag_evals.rewrite.chat", lambda messages: reply)


class Recorder:
    """A retriever that remembers every query and returns chunks chosen per query."""

    name = "hybrid"

    def __init__(self, results: dict[str, list[RetrievedChunk]] | None = None) -> None:
        self.queries: list[str] = []
        self.results = results or {}

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        self.queries.append(question)
        return self.results.get(question, [])


def test_rewrite_searches_with_the_new_query(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_model(monkeypatch, json.dumps({"query": "stitches finger cut"}))
    inner = Recorder()
    retriever = RewriteRetriever(inner)
    retriever.search("Did my finger need to be sewn up?", 5)
    assert inner.queries == ["stitches finger cut"]
    assert retriever.name == "hybrid+rewrite"


@pytest.mark.parametrize(
    "reply", ["not json", '{"query": ""}', '{"text": "x"}', '{"query": "     "}', '{"passage": "          "}']
)
def test_invalid_replies_fall_back_to_the_question(monkeypatch: pytest.MonkeyPatch, reply: str) -> None:
    fake_model(monkeypatch, reply)
    assert rewrite_query("my question") == "my question"
    assert hyde_passage("my question") == "my question"
    assert multi_queries("my question") == ["my question"]


def test_a_valid_reply_is_stripped(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_model(monkeypatch, json.dumps({"query": "  stitches  ", "passage": "  Got four stitches today.  "}))
    assert rewrite_query("my question") == "stitches"
    assert hyde_passage("my question") == "Got four stitches today."


def test_multi_query_keeps_the_original_and_drops_repeats(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_model(monkeypatch, json.dumps({"queries": ["knee pain running", "My question", "  ", "IT band"]}))
    assert multi_queries("My question") == ["My question", "knee pain running", "IT band"]


def test_multi_query_merges_the_lists_with_rrf(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_model(monkeypatch, json.dumps({"queries": ["other words"]}))
    inner = Recorder({"q": [chunk(1), chunk(2)], "other words": [chunk(2), chunk(3)]})
    results = MultiQueryRetriever(inner).search("q", 5)
    assert inner.queries == ["q", "other words"]
    assert [c.chunk_id for c in results][0] == 2  # in both lists


def test_hyde_searches_with_the_made_up_passage(monkeypatch: pytest.MonkeyPatch) -> None:
    passage = "The nurse said the cut didn't need stitches, so I used butterfly strips."
    fake_model(monkeypatch, json.dumps({"passage": passage}))
    inner = Recorder()
    HydeRetriever(inner).search("Did my finger need to be sewn up?", 5)
    assert inner.queries == [passage]


def test_modes_exist() -> None:
    for mode in (
        "hybrid+rewrite", "hybrid+multi-query", "hybrid+hyde",
        "weighted-0.7+rewrite+minilm", "weighted-0.7+multi-query+minilm", "weighted-0.7+hyde+minilm",
    ):
        assert make_retriever(mode, "nomic-embed-text").name == mode


def test_minilm_scores_against_the_original_question(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rewrite is only used for searching; the reranker judges passages against what the user asked."""
    fake_model(monkeypatch, json.dumps({"query": "stitches finger cut"}))
    inner = Recorder({"stitches finger cut": [chunk(1), chunk(2)]})
    pairs: list[tuple[str, str]] = []

    def scorer(batch: list[tuple[str, str]]) -> list[float]:
        pairs.extend(batch)
        return [0.1, 0.9]

    retriever = CrossEncoderRetriever(RewriteRetriever(inner), "minilm", scorer=scorer)
    found = retriever.search("Did my finger need to be sewn up?", 5)
    assert inner.queries == ["stitches finger cut"]  # searched with the rewrite
    assert {q for q, _ in pairs} == {"Did my finger need to be sewn up?"}  # reranked against the original
    assert [c.chunk_id for c in found] == [2, 1]
    assert retriever.name == "hybrid+rewrite+minilm"
