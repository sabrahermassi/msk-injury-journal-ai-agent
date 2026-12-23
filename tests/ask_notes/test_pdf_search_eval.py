"""The search evaluation over PDFs: the ranking rule, the database guard, the scoring and the loader. No Ollama."""

import os
import uuid
from datetime import date

import pytest

from app.ask_notes.evaluation import pdf_search
from app.ask_notes.evaluation.pdf_search import METHODS, Method, Row, as_ranking, delete_documents, load_documents, measure, ranking_key, require_eval_database, winner
from app.ask_notes.evaluation.table_chunks import DocumentQuestion
from app.ask_notes.retrieve import RetrievedChunk, retrieve
from app.semantic_search.search import SearchFilters


def row(method: str, hit: float, mrr: float, shown: float) -> Row:
    return Row(method, hit, hit, mrr, shown, {})


def test_the_five_ways_are_in_the_order_a_tie_is_settled_in() -> None:
    assert [m.mode for m in METHODS] == ["vector", "bm25", "weighted-0.7", "weighted-0.7+minilm", "weighted-0.7+minilm"]
    assert [m.exact for m in METHODS] == [False, False, False, False, True]


def test_more_hits_beat_a_higher_mrr_which_beats_fewer_characters_and_a_tie_keeps_the_first() -> None:
    assert winner([row("a", 0.5, 0.9, 100), row("b", 0.6, 0.1, 900)]).method == "b"
    assert winner([row("a", 0.5, 0.2, 100), row("b", 0.5, 0.3, 900)]).method == "b"
    assert winner([row("a", 0.5, 0.3, 900), row("b", 0.5, 0.3, 100)]).method == "b"
    tied = [row("simple", 0.5, 0.3, 100), row("complex", 0.5, 0.3, 100)]
    assert ranking_key(tied[0]) == ranking_key(tied[1]) and winner(tied).method == "simple"


def test_the_evaluation_refuses_a_database_that_does_not_end_in_eval(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost:5432/injury_ai")
    with pytest.raises(SystemExit):
        require_eval_database()
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost:5432/injury_eval")
    require_eval_database()
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost:5432/safe_eval?dbname=injury_ai")  # psycopg connects to the query's name
    with pytest.raises(SystemExit):
        require_eval_database()


def chunk(**changes: object) -> RetrievedChunk:
    base: dict[str, object] = dict(chunk_id=1, document_id=3, position=0, text="Suspected medial meniscus strain.", score=0.9, body_part=None,
                                   severity=None, note_date=None, page=1, section_title="Diagnosis", title="01-knee.pdf")
    return RetrievedChunk.model_validate({**base, **changes})


def test_a_found_chunk_is_scored_by_its_documents_name_and_its_own_text() -> None:
    pairs = as_ranking([chunk()])
    assert pairs[0][0] == "01-knee.pdf" and pairs[0][1].text == "Suspected medial meniscus strain." and pairs[0][1].page == 1


class FakeRetriever:
    """Ranks the chunks in a fixed order and records the filters it was given."""

    name = "fake"

    def __init__(self, found: list[RetrievedChunk]) -> None:
        self.found = found
        self.filters: list[SearchFilters | None] = []

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        self.filters.append(filters)
        return self.found[:top_k]


def question(document: str, quote: str) -> DocumentQuestion:
    return DocumentQuestion(id="q1", question="?", expected_document=document, expected_pages=[1], expected_quote=quote)


def test_a_question_scores_a_hit_when_the_expected_document_and_quote_are_in_the_top_five() -> None:
    wrong = chunk(chunk_id=2, text="Return in four weeks.", title="02-other.pdf")
    right = chunk(chunk_id=3)
    first = measure(Method("m", "vector"), [question("01-knee.pdf", "medial meniscus")], FakeRetriever([wrong, right]))
    assert (first.hit, first.mrr, first.ranks) == (1.0, 0.5, {"q1": 2})
    missed = measure(Method("m", "vector"), [question("02-other.pdf", "medial meniscus")], FakeRetriever([wrong, right]))
    assert (missed.hit, missed.ranks) == (0.0, {"q1": None})  # the quote is in the wrong document


def test_the_exact_path_filters_are_given_to_the_search_only_for_the_method_that_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    narrowed = SearchFilters(body_part="knee")
    monkeypatch.setattr(pdf_search, "with_exact_filters", lambda question, filters, user_id, embed_model: narrowed)
    plain, exact = FakeRetriever([chunk()]), FakeRetriever([chunk()])
    measure(Method("m", "vector"), [question("01-knee.pdf", "meniscus")], plain)
    measure(Method("m", "vector", exact=True), [question("01-knee.pdf", "meniscus")], exact)
    assert plain.filters == [None] and exact.filters == [narrowed]


@pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)")
def test_the_loader_saves_a_pdf_as_a_document_with_its_fields_and_chunks_without_the_header(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.ask_notes.setup_db import setup_db

    setup_db()
    user = f"test-{uuid.uuid4()}"
    seen: list[list[str]] = []

    def embed(texts: list[str]) -> list[list[float]]:
        seen.append(texts)
        return [[1.0] + [0.0] * 767 for _ in texts]

    monkeypatch.setattr("app.ask_notes.retrieve.embed_query", lambda text, model: [1.0] + [0.0] * 767)
    try:
        counts = load_documents(user, embed, only=["01-knee-consultation.pdf"])
        assert list(counts) == ["01-knee-consultation.pdf"] and counts["01-knee-consultation.pdf"] >= 1
        assert all(text.startswith("Report 2024-03-12 | Dr. Nora Halloway") for text in seen[0])  # the header is in what is embedded
        found = retrieve("knee", pdf_search.MODEL, None, 50, user, documents=True)
        assert len(found) == counts["01-knee-consultation.pdf"]
        assert not any(c.text.startswith("Report 2024-03-12") for c in found)  # and not in what is saved
        assert {(c.title, c.note_date) for c in found} == {("01-knee-consultation.pdf", date(2024, 3, 12))}
    finally:
        delete_documents(user)
    assert retrieve("knee", pdf_search.MODEL, None, 50, user, documents=True) == []
