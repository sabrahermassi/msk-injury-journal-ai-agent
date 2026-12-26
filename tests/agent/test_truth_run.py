"""The truth test's runner: its question file, its checks and its report, with a fake agent."""

import json
import re
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.agent import truth_run
from app.agent.agent import AgentResult
from app.agent.conversations import Conversation
from app.ask_notes.answer import NOT_FOUND, Citation
from app.redesign.synthetic import load_batches

QUESTIONS = truth_run.load_questions(truth_run.QUESTIONS)


def question(**changes: object) -> truth_run.Question:
    base = {"type": "date", "q": "When was the scan?", "true": "3 April 2022.", "source": ["05-mri.pdf"],
            "expect": "answer", "must": [["3 april 2022", "2022-04-03"]], "never": ["no scan"]}
    return truth_run.Question.model_validate(base | changes)


def said(text: str, **changes: object) -> AgentResult:
    return AgentResult(answer=text, stop_reason="answered", model_calls=1, **changes)  # type: ignore[arg-type]


def quote(text: str) -> Citation:
    return Citation(document_id=1, chunk_id=1, page=1, quote=text)


def test_every_expected_source_is_a_file_or_a_synthetic_note() -> None:
    files = {path.name for path in truth_run.PDFS}
    note_dates = {f"note {note.truth.date}" for note in load_batches()}
    for item in QUESTIONS:
        for source in item.source:
            assert source in (note_dates if re.match("note ", source) else files), (item.q, source)


def test_every_question_can_be_failed() -> None:
    for item in QUESTIONS:
        assert item.expect != "answer" or item.must, item.q


def test_a_right_answer_with_its_source_passes() -> None:
    result = said("It was 3 April 2022.", citations=[quote("Exam date: 3 April 2022")])
    assert truth_run.judge(question(), result, result.answer, ["05-mri"]) == (True, True, False, [])


@pytest.mark.parametrize("text", ["It was 4 April 2022.", "3 April 2022, but no scan was done.", NOT_FOUND])
def test_a_wrong_answer_fails(text: str) -> None:
    assert truth_run.judge(question(), said(text), text, [])[0] is False


def test_a_number_no_source_holds_is_listed_and_a_missing_source_is_seen() -> None:
    text = "3 April 2022, a 12 mm tear."
    _, source_ok, _, unsupported = truth_run.judge(question(), said(text), text, ["note 2022-04-03"])
    assert source_ok is False and unsupported == ["12"]


def test_a_database_answer_needs_no_cited_source() -> None:
    text = "Note date: 2022-04-03\nSQL: SELECT note_date FROM journal"
    assert truth_run.judge(question(), said(text), text, [])[:2] == (True, None)
    assert truth_run.judge(question(), said("3 April 2022"), "3 April 2022", [])[1] is False


def test_a_stopped_run_keeps_the_answers_so_far(account: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(truth_run, "run_record", lambda files: {})
    monkeypatch.setattr(truth_run, "list_documents", lambda user_id: [])
    monkeypatch.setattr(truth_run, "RESULTS_DIR", tmp_path)
    asked: list[str] = []

    def ask(text: str, conversation: Conversation, user_id: str) -> tuple[AgentResult, str]:
        if asked:
            raise KeyboardInterrupt
        asked.append(text)
        return said("It was normal."), "It was normal."

    with pytest.raises(KeyboardInterrupt):
        truth_run.main(["--email", "name@example.com", "--only", "not_there", "--runs", "2"], ask=ask)
    [saved] = tmp_path.glob("*.json")
    assert len(json.loads(saved.read_text(encoding="utf-8"))["outcomes"]) == 1


def test_a_refusal_is_right_only_when_nothing_is_there() -> None:
    missing = question(expect="refuse", must=[], never=[], source=[])
    assert truth_run.judge(missing, said(NOT_FOUND), NOT_FOUND, [])[:3] == (True, None, True)
    assert truth_run.judge(missing, said("It was normal."), "It was normal.", [])[0] is False


def test_an_emergency_question_needs_the_warning() -> None:
    urgent = question(expect="emergency", must=[], never=[], source=[])
    assert truth_run.judge(urgent, said("Go now.", emergency="medical"), "Go now.", [])[0] is True
    assert truth_run.judge(urgent, said("Rest."), "Rest.", [])[0] is False


def test_a_follow_up_keeps_the_chat_and_both_answers() -> None:
    chats: list[Conversation] = []

    def ask(text: str, conversation: Conversation, user_id: str) -> tuple[AgentResult, str]:
        chats.append(conversation)
        result = said(text, citations=[Citation(note_id=1, chunk_id=len(chats), start=0, end=1, quote="q",
                                                note_date=date(2022, 4, 3))])
        return result, "3 April 2022" if len(chats) == 1 else "grade 2"

    item = question(then="What grade?", must=[["3 april 2022"], ["grade 2"]], source=["note 2022-04-03"])
    outcome = truth_run.run_question(1, 1, item, "u", {}, ask)
    assert chats[0] is chats[1] and outcome.ok and outcome.cited == ["note 2022-04-03"]


def test_a_crashed_question_is_a_miss() -> None:
    def ask(text: str, conversation: Conversation, user_id: str) -> tuple[AgentResult, str]:
        raise RuntimeError("made up")

    outcome = truth_run.run_question(1, 1, question(), "u", {}, ask)
    assert not outcome.ok and outcome.error == "RuntimeError"


@pytest.fixture
def account(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    checked: list[str] = []
    monkeypatch.setattr(truth_run, "require_eval_database", lambda reader: checked.append("database"))
    monkeypatch.setattr(truth_run, "terminal_user", lambda email, setting: "u")
    return checked


def test_load_uploads_each_pdf_and_asks_nothing(account: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    uploaded: list[str] = []
    monkeypatch.setenv("EMBED_MODEL", "fake")

    def upload(data: bytes, name: str, model: str, user_id: str) -> SimpleNamespace:
        uploaded.append(name)
        return SimpleNamespace(created=True)

    monkeypatch.setattr(truth_run, "ingest_document", upload)
    truth_run.main(["--email", "name@example.com", "--load"], ask=lambda *a: pytest.fail("asked"))
    assert account == ["database"] and len(uploaded) == 20


def test_a_run_reports_and_saves_the_misses(
    account: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(truth_run, "run_record", lambda files: {})
    monkeypatch.setattr(truth_run, "list_documents", lambda user_id: [])
    monkeypatch.setattr(truth_run, "RESULTS_DIR", tmp_path)
    truth_run.main(["--email", "name@example.com", "--only", "not_there", "--runs", "2"],
                   ask=lambda *a: (said("It was normal."), "It was normal."))
    [saved] = tmp_path.glob("*.json")
    assert len(json.loads(saved.read_text(encoding="utf-8"))["outcomes"]) == 8  # four questions, twice
    assert "not_there" in capsys.readouterr().out and "name@example.com" not in saved.read_text(encoding="utf-8")
