import json
from datetime import date

import pytest

from app.ask_notes.retrieve import RetrievedChunk
from app.core import query_log
from app.rag_evals.rerank import RerankRetriever, build_messages, rerank
from app.rag_evals.retrievers import make_retriever
from app.semantic_search.search import SearchFilters


def chunk(chunk_id: int, text: str) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id, note_id=1, position=0, start=0, end=len(text), text=text, score=0.5,
        body_part=None, severity=None, note_date=date(2026, 4, 6),
    )


CHUNKS = [chunk(1, "The ankle is swollen."), chunk(2, "She said no X-ray was needed."), chunk(3, "I went cycling.")]


def fake_model(monkeypatch: pytest.MonkeyPatch, reply: str) -> list[list[dict[str, str]]]:
    prompts: list[list[dict[str, str]]] = []

    def fake_chat(messages: list[dict[str, str]]) -> str:
        prompts.append(messages)
        return reply

    monkeypatch.setattr("app.rag_evals.rerank.chat", fake_chat)
    return prompts


def scores(*pairs: tuple[int, float]) -> str:
    return json.dumps({"scores": [{"id": i, "score": s} for i, s in pairs]})


def test_reorders_by_the_models_scores(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_model(monkeypatch, scores((1, 5), (2, 10), (3, 0)))
    reranked = rerank("Did I need an X-ray?", CHUNKS)
    assert [c.chunk_id for c in reranked] == [2, 1, 3]
    assert [c.score for c in reranked] == [1.0, 0.5, 0.0]


def test_unscored_passages_go_last_and_ties_keep_the_first_order(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_model(monkeypatch, scores((3, 7), (1, 7)))  # passage 2 forgotten
    assert [c.chunk_id for c in rerank("q", CHUNKS)] == [1, 3, 2]


def test_an_invalid_reply_keeps_the_first_stage_order(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_model(monkeypatch, '{"scores": "lots"}')
    assert rerank("q", CHUNKS) == CHUNKS


def test_scores_out_of_range_are_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_model(monkeypatch, scores((1, 99)))
    assert rerank("q", CHUNKS) == CHUNKS


def test_the_prompt_numbers_every_passage() -> None:
    user = build_messages("Did I need an X-ray?", CHUNKS)[1]["content"]
    assert "[1] The ankle is swollen." in user and "[3] I went cycling." in user


def test_no_candidates_means_no_model_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.rag_evals.rerank.chat", lambda messages: pytest.fail("model should not be called"))
    assert rerank("q", []) == []


class Fixed:
    name = "hybrid"

    def __init__(self) -> None:
        self.asked: list[int] = []

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        self.asked.append(top_k)
        return CHUNKS


def test_retrieve_20_rerank_keep_k(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_model(monkeypatch, scores((1, 1), (2, 9), (3, 5)))
    inner = Fixed()
    retriever = RerankRetriever(inner)
    assert retriever.name == "hybrid+rerank"
    assert [c.chunk_id for c in retriever.search("q", top_k=2)] == [2, 3]
    assert inner.asked == [20]
    assert make_retriever("hybrid+rerank", "nomic-embed-text").name == "hybrid+rerank"
    assert make_retriever("weighted-0.7+rerank", "nomic-embed-text").name == "weighted-0.7+rerank"


def test_rerank_tokens_go_into_the_query_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real chat() adds Ollama's token counts to the current trace: the eval row shows the cost."""

    class Reply:
        prompt_eval_count, eval_count = 1200, 40

        class message:  # noqa: N801 - the shape of Ollama's response
            content = scores((2, 9))

    class FakeClient:
        def __init__(self, host: str, timeout: float) -> None: ...

        def chat(self, **kwargs: object) -> Reply:
            return Reply()

    monkeypatch.setenv("OLLAMA_URL", "http://ollama")
    monkeypatch.setenv("LLM_MODEL", "qwen2.5:3b")
    monkeypatch.setattr("app.core.llm.Client", FakeClient)
    with query_log.tracing("eval", user_id="test-user") as trace:
        rerank("q", CHUNKS)
    assert (trace.input_tokens, trace.output_tokens) == (1200, 40)
