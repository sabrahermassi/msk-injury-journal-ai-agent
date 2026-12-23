"""The exact path: what a question names, and when the filter is used. A fake connection stands in for Postgres."""

from datetime import date
from types import TracebackType
from typing import Any

import pytest

from app.ask_notes import exact_path
from app.ask_notes.exact_path import Named, dates_named, doctor_named, last_name, question_names, with_exact_filters
from app.ask_notes.retrieve import DocumentFilters, RetrievedChunk
from app.core.search_filters import SearchFilters

DOCTORS = ["Dr. Nora Halloway", "Dr. Ines Marlow"]


@pytest.mark.parametrize(
    ("doctor", "expected"),
    [("Dr. Nora Halloway", "Halloway"), ("Dr N. Halloway", "Halloway"), ("Halloway", "Halloway"), ("Dr. Li", None), ("Dr.", None), ("Mrs", None)],
)
def test_a_doctors_last_name_is_the_last_word_after_the_titles(doctor: str, expected: str | None) -> None:
    assert last_name(doctor) == expected


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("What did Dr. Halloway say about my knee?", "Halloway"),
        ("what did DR HALLOWAY say", "Halloway"),
        ("What did Dr. Nora Halloway say?", "Halloway"),
        ("What did Nora Halloway write?", "Halloway"),
        ("What did Halloway say?", None),  # a bare last name is not enough
        ("What did the doctor say?", None),
        ("Did Dr. Hallowayan say anything?", None),  # a whole word only
        ("Did Dr. Halloway or Dr. Marlow see the wrist?", None),  # two doctors: nothing is narrowed
    ],
)
def test_a_doctor_is_named_by_the_last_name_as_a_whole_word_and_only_one(question: str, expected: str | None) -> None:
    assert doctor_named(question, DOCTORS) == expected


def test_the_same_doctor_written_two_ways_is_one_doctor() -> None:
    assert doctor_named("What did Dr. Halloway say?", ["Dr. Nora Halloway", "Dr N. Halloway"]) == "Halloway"


@pytest.mark.parametrize("question", ["What is on page 3?", "What is on Page 3?", "Which doctor on page 3 wrote it?", "What did Will say?"])
def test_a_doctor_whose_last_name_is_a_common_word_is_not_named_by_that_word(question: str) -> None:
    assert doctor_named(question, ["Dr. Will Page"]) is None


@pytest.mark.parametrize("question", ["What did Dr. Page say?", "What did Dr. Will Page say?", "What did Will Page write on page 3?"])
def test_the_same_doctor_is_named_with_a_title_or_a_first_name(question: str) -> None:
    assert doctor_named(question, ["Dr. Will Page"]) == "Page"


def test_a_user_with_no_doctor_names_none() -> None:
    assert doctor_named("What did Dr. Halloway say?", []) is None


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("the report of 12 March 2024", (date(2024, 3, 12), date(2024, 3, 12))),
        ("what happened on March 12, 2024", (date(2024, 3, 12), date(2024, 3, 12))),
        ("the visit on 2024-03-12", (date(2024, 3, 12), date(2024, 3, 12))),
        ("what was written in March 2024", (date(2024, 3, 1), date(2024, 3, 31))),
        ("February 2024", (date(2024, 2, 1), date(2024, 2, 29))),
        ("from 2024-03-12 to 2025-01-14", (date(2024, 3, 12), date(2025, 1, 14))),
        ("between March 2024 and May 2024", (date(2024, 3, 1), date(2024, 5, 31))),
        ("12 March 2024", (date(2024, 3, 12), date(2024, 3, 12))),  # a full date wins over the month it holds
        # a month that is its own end of the range
        ("from March 2024 through 14 January 2025", (date(2024, 3, 1), date(2025, 1, 14))),
        ("reports from 12 March 2024 and from May 2024", (date(2024, 3, 12), date(2024, 5, 31))),
        # a separate month in the same month as a date
        ("reports from March 2024 and 14 March 2024", (date(2024, 3, 1), date(2024, 3, 31))),
        ("14 March 2024 and March 2024", (date(2024, 3, 1), date(2024, 3, 31))),
        ("what does my report from March 0000 say", (None, None)),  # a year that is no date does not stop the question
        ("March 0000 and April 2024", (date(2024, 4, 1), date(2024, 4, 30))),
        ("my knee in the last weeks", (None, None)),
        ("I may 2024 try it", (date(2024, 5, 1), date(2024, 5, 31))),  # a word that is also a month, followed by a year
        ("Ma 2024", (None, None)),
    ],
)
def test_a_full_date_is_that_day_and_a_month_with_a_year_is_the_whole_month(question: str, expected: tuple[date | None, date | None]) -> None:
    assert dates_named(question) == expected


def test_a_question_can_name_a_doctor_and_a_date_together() -> None:
    assert question_names("Dr. Halloway in March 2024", DOCTORS) == Named("Halloway", date(2024, 3, 1), date(2024, 3, 31))
    assert question_names("my knee", DOCTORS) == Named()


class FakeResult:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None


class FakeConnection:
    """Answers the doctors query and the count query, and keeps what the count query was asked."""

    def __init__(self, doctors: list[str], count: int) -> None:
        self.doctors = doctors
        self.count = count
        self.counted: list[dict[str, Any]] = []

    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> FakeResult:
        if sql == exact_path.DOCTORS_SQL:
            assert params == ("u1",)  # the doctors of this user only
            return FakeResult([(doctor,) for doctor in self.doctors])
        self.counted.append(params)
        return FakeResult([(self.count,)])


def run(monkeypatch: pytest.MonkeyPatch, question: str, filters: SearchFilters | None, count: int = 3) -> tuple[SearchFilters | None, FakeConnection]:
    conn = FakeConnection(DOCTORS, count)
    monkeypatch.setattr(exact_path, "connect", lambda **kwargs: conn)
    return with_exact_filters(question, filters, "u1", "nomic-embed-text"), conn


def test_a_question_that_names_nothing_comes_back_unchanged_with_no_count_query(monkeypatch: pytest.MonkeyPatch) -> None:
    caller = SearchFilters(body_part="knee")
    result, conn = run(monkeypatch, "how is my knee?", caller)
    assert result is caller and conn.counted == []


def test_a_named_doctor_and_month_narrow_the_pdfs_and_keep_the_callers_filters(monkeypatch: pytest.MonkeyPatch) -> None:
    result, conn = run(monkeypatch, "What did Dr. Halloway write in March 2024?", SearchFilters(body_part="knee"))
    assert isinstance(result, DocumentFilters)
    assert (result.doctor, result.doc_date_from, result.doc_date_to, result.body_part) == ("Halloway", date(2024, 3, 1), date(2024, 3, 31), "knee")
    assert result.date_from is None and result.date_to is None  # the note date filter is not touched
    assert conn.counted[0]["user_id"] == "u1" and conn.counted[0]["doctor"] == r"\mHalloway\M"


def test_a_filter_that_leaves_no_pdf_chunk_is_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    caller = SearchFilters(body_part="knee")
    result, _ = run(monkeypatch, "What did Dr. Halloway write?", caller, count=0)
    assert result is caller


def test_the_count_applies_the_callers_own_filters_too(monkeypatch: pytest.MonkeyPatch) -> None:
    _, conn = run(monkeypatch, "What did Dr. Halloway write in March 2024?", SearchFilters(body_part="knee", date_from=date(2020, 1, 1)))
    assert conn.counted[0]["body_part"] == "%knee%" and conn.counted[0]["date_from"] == date(2020, 1, 1)
    assert "d.body_part ILIKE" in exact_path.COUNT_SQL and "d.doc_date >= %(date_from)s" in exact_path.COUNT_SQL


def test_a_date_the_caller_set_is_not_replaced_by_the_one_in_the_question(monkeypatch: pytest.MonkeyPatch) -> None:
    result, _ = run(monkeypatch, "In March 2024, what did Dr. Halloway say?", SearchFilters(date_from=date(2023, 1, 1)))
    assert isinstance(result, DocumentFilters)
    assert (result.doctor, result.doc_date_from, result.doc_date_to, result.date_from) == ("Halloway", None, None, date(2023, 1, 1))


def test_a_doctor_the_caller_set_is_not_replaced_by_the_one_in_the_question(monkeypatch: pytest.MonkeyPatch) -> None:
    result, _ = run(monkeypatch, "What did Dr. Halloway say?", DocumentFilters(doctor="Marlow"))
    assert isinstance(result, DocumentFilters) and result.doctor == "Marlow"


def test_search_chunks_uses_the_filters_the_exact_path_gives(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.ask_notes import answer

    seen: list[SearchFilters | None] = []
    narrowed = DocumentFilters(doctor="Halloway")
    monkeypatch.setattr(answer, "with_exact_filters", lambda question, filters, user_id, embed_model: narrowed)

    def fake_search(question: str, embed_model: str, filters: SearchFilters | None, top_k: int, user_id: str) -> list[RetrievedChunk]:
        seen.append(filters)
        return []

    monkeypatch.setattr(answer, "best_search", fake_search)
    answer.search_chunks("What did Dr. Halloway say?", "nomic-embed-text", None, 5, "u1")
    assert seen == [narrowed]
