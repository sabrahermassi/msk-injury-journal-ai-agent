import json
from pathlib import Path

import pytest

from app.agent.truth_run import Question
from app.agent.truth_trace import Seen, failed_numbers, first_bad_box, watching
from app.ask_notes import answer as ask_notes

QUESTION = Question(type="fact", q="What dose?", true="300 mg", source=[], expect="answer", must=[["300 mg"]], never=[])
SAVED = ["Gabapentin 300 mg at night."]


@pytest.mark.parametrize(
    ("tools", "seen", "refused", "box"),
    [
        (["askDatabase"], Seen(), True, "tool choice"),
        (["askNotes"], Seen(scopes=["out_of_scope"]), True, "off-topic check"),
        (["askNotes"], Seen(passages=["Another passage"]), True, "search"),
        (["askNotes"], Seen(passages=SAVED, replies=["200 mg"]), True, "model"),
        (["askNotes"], Seen(passages=SAVED, replies=["300 mg"]), True, "answer check"),
        (["askNotes"], Seen(passages=SAVED, replies=["300 mg"]), False, "after askNotes"),
    ],
)
def test_the_first_box_that_loses_the_fact(tools: list[str], seen: Seen, refused: bool, box: str) -> None:
    assert first_bad_box(QUESTION, tools, seen, SAVED, refused, ok=False) == box


def test_a_fact_in_no_saved_passage_points_at_the_saved_passages() -> None:
    assert first_bad_box(QUESTION, ["askNotes"], Seen(passages=["x"]), ["x"], True, ok=False) == "saved passages"


def test_an_answer_to_something_not_there_points_at_the_missing_check() -> None:
    question = QUESTION.model_copy(update={"expect": "refuse"})
    box = first_bad_box(question, ["askNotes"], Seen(passages=["x"]), [], False, ok=False)
    assert box == "no check that the passage is about the thing asked"


def test_watching_records_the_reply_and_puts_the_function_back(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = lambda messages, stream, model=None: ("raw", False)  # noqa: E731
    monkeypatch.setattr(ask_notes, "generate", fake)
    seen = Seen()
    with watching(seen):
        ask_notes.generate([{"content": "a"}, {"content": "b"}, {"content": "try again"}], None)
    assert seen.replies == ["raw"] and seen.retries == ["try again"]
    assert ask_notes.generate is fake


def test_only_the_untrue_questions_are_traced(tmp_path: Path) -> None:
    path = tmp_path / "results.json"
    path.write_text(json.dumps({"outcomes": [{"number": 1, "true_ok": True}, {"number": 2, "true_ok": False}]}))
    assert failed_numbers(path) == {2}
