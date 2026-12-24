import sys
import types
from collections.abc import Iterator
from datetime import date

import pytest

from app.ask_notes.retrieve import RetrievedChunk
from app.rag_evals.cross_encoder import (
    MODELS,
    CrossEncoderRetriever,
    cross_rerank,
    load_scorer,
    passage_text,
)
from app.rag_evals.retrievers import make_retriever
from app.core.search_filters import SearchFilters


def chunk(chunk_id: int, text: str) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id, note_id=1, position=0, start=0, end=len(text), text=text, score=0.5,
        body_part=None, severity=None, note_date=date(2026, 4, 6),
    )


CHUNKS = [chunk(1, "The ankle is swollen."), chunk(2, "She said no X-ray was needed."), chunk(3, "I went cycling.")]


class Fixed:
    name = "weighted-0.7"

    def __init__(self) -> None:
        self.asked: list[int] = []

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        self.asked.append(top_k)
        return CHUNKS


def test_reorders_by_the_cross_encoder_score() -> None:
    calls: list[list[tuple[str, str]]] = []

    def score(pairs: list[tuple[str, str]]) -> list[float]:
        calls.append(pairs)
        return [0.1, 0.9, 0.4]

    reranked = cross_rerank("Did I need an X-ray?", CHUNKS, score)
    assert [c.chunk_id for c in reranked] == [2, 3, 1]
    assert [c.score for c in reranked] == [0.9, 0.4, 0.1]
    assert calls == [[("Did I need an X-ray?", c.text) for c in CHUNKS]]  # question paired with every passage


def pdf_chunk(section_title: str | None, body_part: str | None) -> RetrievedChunk:
    return RetrievedChunk(chunk_id=9, document_id=3, position=1, text="Balance drills daily.", score=0.5, body_part=body_part,
                          severity=None, note_date=None, page=1, section_title=section_title)


@pytest.mark.parametrize(("section_title", "body_part", "line"), [
    ("PLAN", "right ankle", "Plan for the right ankle:"),
    ("5. Follow-up", "left knee", "Follow-up for the left knee:"),
    ("PLAN", None, "Plan:"),
    (None, "right ankle", "About the right ankle:"),
])
def test_the_reranker_reads_a_pdf_chunk_with_its_section_and_body_part(section_title: str | None, body_part: str | None, line: str) -> None:
    assert passage_text(pdf_chunk(section_title, body_part)) == f"{line}\nBalance drills daily."


def test_a_pdf_chunk_with_no_section_and_no_body_part_and_a_note_are_read_as_they_are() -> None:
    assert passage_text(pdf_chunk(None, None)) == "Balance drills daily."
    note = chunk(1, "The ankle is swollen.").model_copy(update={"body_part": "ankle"})
    assert passage_text(note) == "The ankle is swollen."


def test_the_line_for_the_reranker_never_reaches_the_chunk_the_quotes_are_checked_against() -> None:
    seen: list[str] = []

    def score(pairs: list[tuple[str, str]]) -> list[float]:
        seen.extend(text for _, text in pairs)
        return [1.0]

    [kept] = cross_rerank("What was the plan?", [pdf_chunk("PLAN", "right ankle")], score)
    assert seen == ["Plan for the right ankle:\nBalance drills daily."] and kept.text == "Balance drills daily."


def test_ties_keep_the_first_stage_order() -> None:
    assert [c.chunk_id for c in cross_rerank("q", CHUNKS, lambda pairs: [0.5, 0.5, 0.5])] == [1, 2, 3]


def test_no_candidates_means_no_model_call() -> None:
    assert cross_rerank("q", [], lambda pairs: pytest.fail("model should not be called")) == []


def test_retrieve_20_rerank_keep_k() -> None:
    inner = Fixed()
    retriever = CrossEncoderRetriever(inner, "minilm", scorer=lambda pairs: [0.1, 0.9, 0.4])
    assert retriever.name == "weighted-0.7+minilm"
    assert [c.chunk_id for c in retriever.search("q", top_k=2)] == [2, 3]
    assert inner.asked == [20]


def test_unknown_model_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown cross-encoder"):
        CrossEncoderRetriever(Fixed(), "nope")


def test_modes_build_without_loading_a_model() -> None:
    assert MODELS["minilm"] == "cross-encoder/ms-marco-MiniLM-L-6-v2"
    assert MODELS["bge"] == "BAAI/bge-reranker-base"
    assert make_retriever("weighted-0.7+minilm", "nomic-embed-text").name == "weighted-0.7+minilm"
    assert make_retriever("weighted-0.7+bge", "nomic-embed-text").name == "weighted-0.7+bge"


class Empty:
    name = "weighted-0.7"

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        return []


def test_no_candidates_means_no_model_load(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.rag_evals.cross_encoder.load_scorer", lambda model_id: pytest.fail("model should not load"))
    assert CrossEncoderRetriever(Empty(), "minilm").search("q", top_k=5) == []


@pytest.fixture
def fake_sentence_transformers(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """A fake sentence_transformers module: no PyTorch import, no download. Yields the model ids loaded."""
    loaded: list[str] = []

    class FakeCrossEncoder:
        def __init__(self, model_id: str) -> None:
            loaded.append(model_id)
            self.seen: list[tuple[str, str]] = []

        def predict(self, pairs: list[tuple[str, str]]) -> list[int]:
            self.seen.extend(pairs)
            return [len(passage) for _, passage in pairs]  # ints, so the test sees the float conversion

    module = types.ModuleType("sentence_transformers")
    module.CrossEncoder = FakeCrossEncoder  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", module)
    load_scorer.cache_clear()
    yield loaded
    load_scorer.cache_clear()


def test_load_scorer_forwards_pairs_and_returns_floats(fake_sentence_transformers: list[str]) -> None:
    scorer = load_scorer("some/model")
    scores = scorer([("q", "ab"), ("q", "abcd")])
    assert scores == [2.0, 4.0]
    assert all(type(score) is float for score in scores)
    assert fake_sentence_transformers == ["some/model"]


def test_load_scorer_builds_one_model_per_id(fake_sentence_transformers: list[str]) -> None:
    assert load_scorer("some/model") is load_scorer("some/model")
    load_scorer("other/model")
    assert fake_sentence_transformers == ["some/model", "other/model"]
