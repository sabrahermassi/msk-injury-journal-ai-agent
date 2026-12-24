"""The judge check: the owner's file gives nothing away, and the count keeps right and wrong answers apart. No model is called."""

import json
from pathlib import Path

import pytest

from app.ask_notes.evaluation import judge_check as check
from app.ask_notes.retrieve import RetrievedChunk
from app.rag_evals.judge import Verdict

CANDIDATES = [check.Candidate(id=f"q{n:02d}", question=f"Question {n}?", passages=[f"Passage {n}."], answer=f"Real {n}.") for n in range(1, 5)]
PICKS: dict[str, check.Change | None] = {"q01": None, "q02": check.Change(kind="number", answer="Changed 2."), "q03": None}


def judged(question: str, chunks: list[RetrievedChunk], answer: str, model: str | None = None) -> Verdict:
    return Verdict(faithful=answer.startswith("Real"), relevant=True)


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(check, "judge", judged)
    check.build(CANDIDATES, PICKS, "judge-model", tmp_path)
    return tmp_path


def key_of(folder: Path) -> list[check.KeyRow]:
    return [check.KeyRow.model_validate(row) for row in json.loads((folder / check.KEY).read_text(encoding="utf-8"))["answers"]]


def test_the_owners_file_has_the_changed_answer_and_no_verdict_no_hint_and_no_id(folder: Path) -> None:
    text = (folder / check.MARKS).read_text(encoding="utf-8")
    assert "Changed 2." in text and "Real 1." in text and "Passage 3." in text and "Question 4?" not in text
    for hint in ("Real 2.", "faithful", "judge-model", "planted", "number", "q02"):
        assert hint not in text


def test_the_key_says_what_was_changed_and_what_the_judge_said(folder: Path) -> None:
    rows = {row.question_id: row for row in key_of(folder)}
    assert sorted(row.number for row in rows.values()) == [1, 2, 3]
    assert (rows["q02"].planted, rows["q02"].real_answer, rows["q02"].judge_faithful) == ("number", "Real 2.", False)
    assert (rows["q01"].planted, rows["q01"].real_answer, rows["q01"].judge_faithful) == (None, None, True)


def test_the_marks_are_read_back_from_the_file_the_owner_fills_in(folder: Path) -> None:
    text = (folder / check.MARKS).read_text(encoding="utf-8")
    for word in ("right", " Wrong", "`right`"):
        text = text.replace("Your mark: \n", f"Your mark: {word}\n", 1)
    assert check.read_marks(text) == {1: True, 2: False, 3: True}


@pytest.mark.parametrize("word", ["", "maybe"])
def test_a_missing_or_unclear_mark_stops_the_count(word: str) -> None:
    with pytest.raises(ValueError, match="answer 7"):
        check.read_marks(f"## Answer 7\n\nYour mark: {word}\n")


def row(number: int, planted: str | None, faithful: bool | None) -> check.KeyRow:
    return check.KeyRow(number=number, question_id=f"q{number}", planted=planted, real_answer=None, judge_faithful=faithful)


def test_right_and_wrong_answers_are_counted_apart_and_an_invalid_verdict_never_agrees() -> None:
    key = [row(1, None, True), row(2, None, False), row(3, "side", False), row(4, "date", True), row(5, "doctor", None), row(6, None, False)]
    result = check.compare({1: True, 2: True, 3: False, 4: False, 5: True, 6: False}, key)
    assert (result.right_agreed, result.right_total) == (1, 3)  # 1 yes; 2 no; 5 has no verdict
    assert (result.wrong_agreed, result.wrong_total) == (2, 3)  # 3 and 6 yes; 4 no
    assert result.planted_missed == [4, 5] and result.not_as_planted == [5]


def test_marks_for_other_answers_than_the_key_are_refused() -> None:
    with pytest.raises(ValueError, match="same answers"):
        check.compare({1: True}, [row(1, None, True), row(2, None, True)])


def test_collect_refuses_a_database_that_does_not_end_in_eval(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pw@localhost:5432/injury")
    with pytest.raises(SystemExit):
        check.main(["--collect", str(tmp_path / "answers.json")])
