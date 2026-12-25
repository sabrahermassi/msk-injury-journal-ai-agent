"""searchNotes and askNotes with retrieval and Ask My Notes faked: no Ollama, no database."""

from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from app.agent import tools
from app.agent.tools import default_registry
from app.ask_notes.answer import MIN_SCORE, AskResult, Citation
from app.ask_notes.retrieve import RetrievedChunk
from app.core.search_filters import SearchFilters


def chunk(note_id: int, score: float, text: str = "Twisted my knee running.", body_part: str | None = "knee",
          severity: int | None = 6, note_date: date | None = date(2026, 4, 6)) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=note_id * 10, note_id=note_id, position=0, start=0, end=len(text), text=text,
        score=score, body_part=body_part, severity=severity, note_date=note_date,
    )


CHUNKS = [
    chunk(1, 0.90),
    chunk(1, 0.85, text="Same note, second chunk."),  # a second chunk of note 1: not listed twice
    chunk(2, 0.80, text="x" * 400, body_part=None, severity=None, note_date=None),
    chunk(3, MIN_SCORE - 0.01, text="Too weak to list."),
]


@pytest.fixture
def searched(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Fake Postgres retrieval (the same one askNotes uses); records what it was called with."""
    calls: list[dict[str, Any]] = []

    def fake_retrieve(question: str, embed_model: str, filters: SearchFilters, top_k: int, *, user_id: str) -> list[RetrievedChunk]:
        calls.append({"question": question, "embed_model": embed_model, "filters": filters, "top_k": top_k})
        return CHUNKS if question != "nothing" else []

    monkeypatch.setattr(tools, "retrieve", fake_retrieve)
    monkeypatch.setenv("EMBED_MODEL", "nomic-embed-text")
    return calls


def test_search_notes_passes_the_query_and_filters(searched: list[dict[str, Any]]) -> None:
    default_registry("test-user").run("searchNotes", {"query": "knee pain", "body_part": "knee", "min_severity": 5})
    (call,) = searched
    assert call["question"] == "knee pain"
    assert call["embed_model"] == "nomic-embed-text"
    assert call["filters"] == SearchFilters(body_part="knee", min_severity=5)
    assert call["top_k"] == tools.CHUNKS_TO_SEARCH


def test_search_notes_lists_each_note_once_with_its_fields(searched: list[dict[str, Any]]) -> None:
    text = default_registry("test-user").run("searchNotes", {"query": "knee"})
    assert text.startswith("Found 2 notes, best first:")
    assert "1. note 1, date 2026-04-06, body part knee, severity 6: Twisted my knee running." in text
    assert "Same note, second chunk." not in text  # only the best chunk of each note
    assert "2. note 2, date unknown, body part unknown, severity unknown: " + "x" * 300 + "..." in text
    assert "Too weak" not in text  # below the Ask My Notes threshold


def test_search_notes_says_when_nothing_matches(searched: list[dict[str, Any]]) -> None:
    assert default_registry("test-user").run("searchNotes", {"query": "nothing"}) == "No matching notes."


def test_search_notes_lists_at_most_five_notes(monkeypatch: pytest.MonkeyPatch, searched: list[dict[str, Any]]) -> None:
    many = [chunk(n, 0.9 - n / 100) for n in range(1, 9)]
    monkeypatch.setattr(tools, "retrieve", lambda question, embed_model, filters, top_k, user_id: many)
    text = default_registry("test-user").run("searchNotes", {"query": "knee"})
    assert text.startswith("Found 5 notes")
    assert "6. note" not in text


@pytest.mark.parametrize(
    "bad_args",
    [{"query": ""}, {"query": "knee", "min_severity": 11}, {"query": "knee", "limit": 3}, {"body_part": "knee"}],
)
def test_search_notes_rejects_bad_arguments(bad_args: dict[str, Any], searched: list[dict[str, Any]]) -> None:
    with pytest.raises(ValidationError):
        default_registry("test-user").run("searchNotes", bad_args)
    assert searched == []  # the search never ran


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Fake Project 2 ask; each test sets the result."""
    questions: list[str] = []
    monkeypatch.setenv("EMBED_MODEL", "nomic-embed-text")

    def fake_ask(question: str, embed_model: str, *, user_id: str, stream: object, on_found: object, body_parts: Any = ()) -> AskResult:
        questions.append(question)
        return ANSWER

    monkeypatch.setattr(tools, "ask", fake_ask)
    return questions


ANSWER = AskResult(
    answer="No, no X-ray was needed.",
    citations=[Citation(note_id=70, chunk_id=7, start=0, end=28, quote="She said no X-ray was needed")],
    refused=False,
)


def test_ask_notes_returns_the_answer_and_its_quotes(asked: list[str]) -> None:
    text = default_registry("test-user").run("askNotes", {"question": "Did I need an X-ray?"})
    assert asked == ["Did I need an X-ray?"]
    assert text == ('Answer: No, no X-ray was needed.\nQuotes from the notes:\n'
                    '- "She said no X-ray was needed" (note 70, no date)')


def test_ask_notes_gives_each_quote_its_note_date(monkeypatch: pytest.MonkeyPatch, asked: list[str]) -> None:
    """A follow-up "When was that?" needs the date: it is in the tool result the model reads."""
    dated = Citation(note_id=70, chunk_id=7, start=0, end=28, quote="She said no X-ray was needed",
                     note_date=date(2026, 3, 5))
    monkeypatch.setattr(tools, "ask", lambda question, embed_model, **options: ANSWER.model_copy(update={"citations": [dated]}))
    text = default_registry("test-user").run("askNotes", {"question": "Did I need an X-ray?"})
    assert text.endswith('- "She said no X-ray was needed" (note 70, dated 2026-03-05)')


def test_ask_notes_passes_on_a_refusal(monkeypatch: pytest.MonkeyPatch, asked: list[str]) -> None:
    refused = AskResult(answer="I could not find that in your notes.", citations=[], refused=True)
    monkeypatch.setattr(tools, "ask", lambda question, embed_model, **options: refused)
    text = default_registry("test-user").run("askNotes", {"question": "What is my blood type?"})
    assert text == "No checked answer: I could not find that in your notes."


def test_ask_notes_rejects_an_empty_question(asked: list[str]) -> None:
    with pytest.raises(ValidationError):
        default_registry("test-user").run("askNotes", {"question": ""})
    assert asked == []


def test_the_model_sees_seven_tools_with_clear_jobs() -> None:
    descriptions = {s["function"]["name"]: s["function"]["description"] for s in default_registry("test-user").schemas()}
    assert set(descriptions) == {"calculator", "searchNotes", "askNotes", "addNote", "rememberFact", "askDatabase", "askUser"}
    assert "counting" in descriptions["askDatabase"] and "journal(" in descriptions["askDatabase"]
    assert "Not for injury notes" in descriptions["rememberFact"]
    assert "only when the user asks" in descriptions["addNote"] and "until the user confirms" in descriptions["addNote"]
    assert "list" in descriptions["searchNotes"] and "does not answer questions" in descriptions["searchNotes"]
    assert "Answer a question" in descriptions["askNotes"]


def test_the_notes_search_notes_lists_become_sources(searched: list[dict[str, Any]]) -> None:
    """An answer from searchNotes had no Sources, only askNotes answers did."""
    with tools.collecting_citations() as found:
        default_registry("test-user").run("searchNotes", {"query": "knee"})
    assert [(c.note_id, c.chunk_id, c.start, c.end) for c in found] == [(1, 10, 0, 24), (2, 20, 0, 400)]
    assert found[0].quote == "Twisted my knee running." and found[0].note_date == date(2026, 4, 6)
    assert found[1].quote == "x" * tools.SOURCE_CHARS + "…"


def test_search_notes_reports_what_it_found_without_any_text(searched: list[dict[str, Any]]) -> None:
    reports: list[list[dict[str, Any]]] = []
    with tools.reporting_reads(reports.append):
        default_registry("test-user").run("searchNotes", {"query": "knee"})
    assert reports == [[
        {"kind": "note", "note_id": 1, "date": "2026-04-06", "body_part": "knee"},
        {"kind": "note", "note_id": 2, "date": None, "body_part": None},
    ]]


def test_a_pdf_is_reported_once_for_each_page() -> None:
    def pdf(chunk_id: int, page: int) -> RetrievedChunk:
        return RetrievedChunk(chunk_id=chunk_id, document_id=9, position=chunk_id, text="secret", score=0.9, body_part=None,
                              severity=None, note_date=None, page=page, title="Knee MRI")

    reports: list[list[dict[str, Any]]] = []
    with tools.reporting_reads(reports.append):
        tools.report_found([pdf(1, 3), pdf(2, 3), pdf(3, 4)])
    page = {"kind": "pdf", "document_id": 9, "title": "Knee MRI", "date": None}
    assert reports == [[{**page, "page": 3}, {**page, "page": 4}]]


def test_a_closed_tool_call_reports_nothing() -> None:
    reports: list[list[dict[str, Any]]] = []
    with tools.reporting_reads(reports.append):
        gate = tools.ReadsGate()
    gate.send([{"kind": "note"}])
    gate.close()
    gate.send([{"kind": "note"}])  # a thread that ran out of time finishes late
    assert reports == [[{"kind": "note"}]]
