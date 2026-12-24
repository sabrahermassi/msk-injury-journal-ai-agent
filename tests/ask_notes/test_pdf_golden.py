"""The Medical PDFs golden sets (golden.json and golden-2.json in eval/redesign/documents/): their labels are checked against the PDFs themselves.

No model is called. A label that points at the wrong page or a quote that is not on the page would make every later
score wrong, so each answerable question's quote must appear word for word in the text of its expected page, as the app
saves it: read by the layout reader and cut by the chunker (a word broken by a hyphen at a line end is joined, two
columns are read left then right)."""

import json
from collections import Counter
from functools import cache
from pathlib import Path
from typing import Any, cast

import pytest

from app.ask_notes.answer import normalize
from app.ask_notes.pdf_check import check_pdf
from app.ask_notes.pdf_chunker import chunk_pdf

FOLDER = Path("eval/redesign/documents")
GOLDEN = FOLDER / "golden.json"
GOLDEN_2 = FOLDER / "golden-2.json"
TYPES = {"meaning", "date", "doctor", "medication", "follow_up", "table_value",
         "detail_in_long_section", "notes_and_documents", "unanswerable"}


def load(path: Path = GOLDEN) -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], json.loads(path.read_text(encoding="utf-8"))["questions"])


@cache
def page_texts(document: str) -> dict[int, str]:
    """The saved text of each page of a PDF: its chunks' text, one space between words."""
    chunks = chunk_pdf(check_pdf((FOLDER / document).read_bytes()).layout)
    pages: dict[int, list[str]] = {}
    for chunk in chunks:
        pages.setdefault(chunk.page, []).append(normalize(chunk.text))
    return {page: " ".join(texts) for page, texts in pages.items()}


def quotes_of(case: dict[str, Any]) -> list[tuple[int, str]]:
    """(page, quote) pairs: one question has one quote on one page, or one quote per page in expected_quotes."""
    if "expected_quotes" in case:
        return [(item["page"], item["quote"]) for item in case["expected_quotes"]]
    return [(case["expected_pages"][0], case["expected_quote"])]


def test_the_set_has_40_questions_with_unique_ids_in_order() -> None:
    cases = load()
    assert [case["id"] for case in cases] == [f"q{n:02d}" for n in range(1, 41)]


def test_the_second_set_has_60_more_with_new_ids_and_new_questions_and_1_in_5_without_an_answer() -> None:
    first, second = load(), load(GOLDEN_2)
    assert [case["id"] for case in second] == [f"q{n}" for n in range(41, 101)]
    assert len({case["question"] for case in first + second}) == 100
    assert sum(not case["answerable"] for case in second) == 12
    assert {case["type"] for case in second} <= TYPES


def test_the_first_21_are_the_seed_questions_unchanged() -> None:
    seed = json.loads((FOLDER / "questions.json").read_text(encoding="utf-8"))["questions"]
    assert load()[:21] == seed


def test_every_question_has_a_known_type_and_the_set_is_mixed() -> None:
    cases = load()
    assert {case["type"] for case in cases} <= TYPES
    counts = Counter(case["type"] for case in cases)
    assert counts["unanswerable"] >= 6 and len(counts) >= 8  # refusals are measured too, and no one type fills the set


def test_an_unanswerable_question_names_no_document_and_says_why() -> None:
    for case in load() + load(GOLDEN_2):
        if case["answerable"]:
            continue
        assert case["type"] == "unanswerable" and case.get("expected_document") is None and case["why"], case["id"]


def test_an_answerable_question_names_a_document_a_page_and_a_quote() -> None:
    for case in load() + load(GOLDEN_2):
        if not case["answerable"]:
            continue
        assert case["type"] != "unanswerable" and (FOLDER / case["expected_document"]).is_file(), case["id"]
        assert case["expected_pages"] and quotes_of(case), case["id"]
        assert sorted(page for page, _ in quotes_of(case)) == sorted(case["expected_pages"]), case["id"]


@pytest.mark.parametrize("case", [c for c in load() + load(GOLDEN_2) if c["answerable"]], ids=lambda c: c["id"])
def test_each_quote_is_word_for_word_on_its_expected_page(case: dict[str, Any]) -> None:
    pages = page_texts(case["expected_document"])
    for page, quote in quotes_of(case):
        assert normalize(quote) in pages.get(page, ""), f"{case['id']}: the quote is not on page {page}"
