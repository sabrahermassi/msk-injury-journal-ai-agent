import json
from pathlib import Path

import pytest

from app.ask_notes.answer import AskResult, Citation
from app.ask_notes.evaluation import answers, not_found
from app.ask_notes.evaluation.answers import grade

NOTE = "Saw Dr. Lambert about the ankle. She said no X-ray was needed because I could take four steps."
OTHER = "Cut my finger chopping onions."


def result(note_id: int, quote: str, refused: bool = False) -> AskResult:
    citation = Citation(note_id=note_id, chunk_id=1, start=0, end=1, quote=quote)
    return AskResult(answer="x", citations=[] if refused else [citation], refused=refused)


def test_right_note_and_passage_is_correct() -> None:
    texts = {1: NOTE}
    assert grade(result(1, "She said no X-ray was needed because I could take four steps."), texts, NOTE, "said no X-ray was needed") == "correct"


def test_wrong_note_is_wrong() -> None:
    assert grade(result(2, "Cut my finger"), {2: OTHER}, NOTE, "said no X-ray was needed") == "wrong"


def test_right_note_but_other_passage_is_wrong() -> None:
    assert grade(result(1, "Saw Dr. Lambert about the ankle."), {1: NOTE}, NOTE, "said no X-ray was needed") == "wrong"


def test_refusal_is_counted_as_refused() -> None:
    assert grade(result(1, "", refused=True), {}, NOTE, "said no X-ray was needed") == "refused"


def test_every_expected_passage_is_really_in_its_note() -> None:
    notes = {n["id"]: " ".join(n["text"].split()) for n in json.loads(Path("eval/ask_notes/notes.json").read_text(encoding="utf-8"))}
    cases = json.loads(Path("eval/ask_notes/answers.json").read_text(encoding="utf-8"))
    assert len(cases) == 20
    assert all(case["passage"] in notes[case["note"]] for case in cases)


def test_both_evals_read_only_the_eval_users_notes(eval_database: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """In the eval database "demo" has the 80 synthetic notes; the 20 notes these questions are about belong to "eval"."""
    users: list[str] = []
    monkeypatch.setenv("EMBED_MODEL", "fake-embed")

    def fake_ask(question: str, model: str, user_id: str = "demo") -> AskResult:
        users.append(user_id)
        return result(1, "Cut my finger")

    def fake_read(*args: object, user_id: str = "demo", **kwargs: object) -> list[object]:
        users.append(user_id)
        return []

    monkeypatch.setattr(answers, "ask", fake_ask)
    monkeypatch.setattr(answers, "get_note", lambda note_id, user_id="demo": users.append(user_id))
    answers.main()
    assert len(users) == 40  # 20 questions, one cited note each
    monkeypatch.setattr(not_found, "ask", fake_ask)
    monkeypatch.setattr(not_found, "retrieve", fake_read)
    not_found.main()
    assert len(users) > 40 and set(users) == {"eval"}
