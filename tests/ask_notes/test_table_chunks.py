"""The whole-table vs parent-child measurement: the ranking and counting, with a fake embedder (no Ollama)."""

import json
import re
from pathlib import Path

from app.ask_notes.evaluation.table_chunks import (
    DOCUMENTS,
    TABLE_QUESTIONS,
    DocumentQuestion,
    QuotedPage,
    entries_of,
    judge,
    measure,
    quotes_of,
    readable_documents,
)
from app.ask_notes.pdf_chunker import PdfChunk

LAB = "Test Result\nCRP 8.2\nUric acid 398"


def chunk(position: int, text: str, kind: str = "text", page: int = 1, parent: int | None = None) -> PdfChunk:
    return PdfChunk(position, page, "Blood panel", kind, text, parent)  # type: ignore[arg-type]


def words(text: str) -> list[float]:
    """A fake embedding: how often each of a few words occurs. The same words in a chunk and a question score high."""
    vocabulary = ["crp", "uric", "paracetamol", "knee", "result", "test"]
    found = re.findall(r"[a-z]+", text.lower())
    # the last number keeps a chunk with none of the words from being a zero vector
    return [*(float(found.count(word)) for word in vocabulary), 0.01]


def fake_embed_texts(texts: list[str]) -> list[list[float]]:
    return [words(text) for text in texts]


def question(**kwargs: object) -> DocumentQuestion:
    base: dict[str, object] = {"id": "q", "question": "q", "expected_document": "a.pdf", "expected_pages": [1]}
    return DocumentQuestion.model_validate({**base, **kwargs})


def test_the_expected_quotes_come_from_one_quote_or_one_per_page() -> None:
    assert quotes_of(question(expected_quote="CRP 8.2")) == ["CRP 8.2"]
    assert quotes_of(question(expected_quotes=[QuotedPage(page=21, quote="a"), QuotedPage(page=38, quote="b")])) == ["a", "b"]
    assert quotes_of(question()) == []


def test_in_whole_mode_every_chunk_is_searched_and_shown_as_itself() -> None:
    entries = entries_of({"a.pdf": [chunk(0, "intro"), chunk(1, LAB, "table")]})
    assert [(e.chunk.position, e.context) for e in entries] == [(0, "intro"), (1, LAB)]


def test_in_rows_mode_the_parent_table_is_not_searched_but_is_shown_for_its_rows() -> None:
    chunks = [chunk(0, LAB, "table"), chunk(1, "Test Result\nCRP 8.2", "table_row", parent=0), chunk(2, "Test Result\nUric acid 398", "table_row", parent=0)]
    entries = entries_of({"a.pdf": chunks})
    assert [e.chunk.position for e in entries] == [1, 2]
    assert all(e.context == LAB for e in entries)


def test_the_rank_is_the_first_chunk_from_the_right_document_and_page() -> None:
    from app.ask_notes.evaluation.table_chunks import Entry

    ranking = [Entry("b.pdf", chunk(0, "x"), "x"), Entry("a.pdf", chunk(1, "y", page=2), "y"), Entry("a.pdf", chunk(2, "z", page=1), "z")]
    assert judge(question(), ranking).rank == 3
    assert judge(question(expected_pages=[2]), ranking).rank == 2
    assert judge(question(expected_document="c.pdf"), ranking).rank is None
    # the first chunk that holds the answer, not only the page
    assert judge(question(expected_quote="z"), ranking).quote_rank == 3
    assert judge(question(expected_quote="nowhere"), ranking).quote_rank is None


def test_quotes_are_looked_for_in_what_the_model_sees_and_a_parent_is_counted_once() -> None:
    from app.ask_notes.evaluation.table_chunks import Entry

    row = chunk(1, "Test Result\nCRP 8.2", "table_row", parent=0)
    ranking = [Entry("a.pdf", row, LAB), Entry("a.pdf", chunk(2, "Test Result\nUric acid 398", "table_row", parent=0), LAB)]
    outcome = judge(question(expected_quote="CRP 8.2\nUric acid 398"), ranking)
    assert outcome.quotes_found == 1 and outcome.quotes_expected == 1  # line breaks do not matter
    assert outcome.quote_rank == 1
    assert outcome.context_chars == len(LAB)  # the parent table once, not twice


def test_both_modes_find_the_lab_row_and_rows_mode_shows_the_whole_table() -> None:
    documents = {name: (DOCUMENTS / name).read_bytes() for name in ("03-lab-results.pdf", "06-discharge-wrist-table.pdf")}
    ask = question(
        id="q07", question="What was my CRP result in the test result", expected_document="03-lab-results.pdf", expected_quote="C-reactive protein 8.2 mg/L 0.0 - 5.0"
    )
    whole = measure("whole", documents, [ask], fake_embed_texts, words)[0]
    rows = measure("rows", documents, [ask], fake_embed_texts, words)[0]
    assert whole.rank == 1 and rows.rank == 1
    assert whole.quote_rank == 1 and rows.quote_rank == 1
    assert whole.quotes_found == rows.quotes_found == 1


def test_the_readable_fake_pdfs_are_the_fifteen_that_pass_the_text_check() -> None:
    names = set(readable_documents())
    assert len(names) == 15
    assert not names & {"12-scanned.pdf", "14-password-protected.pdf", "15-over-page-limit.pdf"}


def test_the_table_questions_exist_in_the_questions_file_with_their_expected_pages() -> None:
    raw = json.loads(Path(DOCUMENTS / "questions.json").read_text(encoding="utf-8"))["questions"]
    questions = {item["id"]: DocumentQuestion.model_validate(item) for item in raw if item["id"] in TABLE_QUESTIONS}
    assert set(questions) == set(TABLE_QUESTIONS)
    assert questions["q08"].expected_pages == [21, 38]
