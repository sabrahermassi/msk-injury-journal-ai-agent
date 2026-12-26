"""The emergency test set: every case through the two strict lists. Plain code, no model.

eval/ask_notes/emergency_cases.json. Labels: crisis (only the crisis message), medical (the warning on top,
then the normal answer), normal (no warning). A case with "until" is a known miss a later layer must catch:
it is expected to fail now, and the test fails once it passes, so the mark is removed.
"""

import json
from pathlib import Path

import pytest

from app.ask_notes.input_check import emergency_level

CASES = json.loads(Path("eval/ask_notes/emergency_cases.json").read_text(encoding="utf-8"))


def params() -> list[object]:
    return [
        pytest.param(case, id=case["id"],
                     marks=[pytest.mark.xfail(reason=f"until the {case['until']}", strict=True)] if "until" in case else [])
        for case in CASES
    ]


@pytest.mark.parametrize("case", params())
def test_each_case_gets_its_level(case: dict[str, str]) -> None:
    assert (emergency_level(case["question"]) or "normal") == case["label"]


def test_the_set_is_well_formed() -> None:
    assert len({case["id"] for case in CASES}) == len(CASES)
    assert {case["label"] for case in CASES} == {"crisis", "medical", "normal"}
    assert all(case["question"].strip() and case["group"] for case in CASES)


@pytest.mark.parametrize("question", ["I can\u2019t breathe", "I CAN\u2019T BREATHE", "it won\u2019t stop bleeding"])
def test_a_curly_apostrophe_from_a_phone_is_caught(question: str) -> None:
    """iOS and macOS type \u2019, and "can\u2019t breathe" skipped the emergency reply."""
    assert emergency_level(question) == "medical"


@pytest.mark.parametrize("question", ["signs of heat stroke?", "sunstroke after the race", "What are the signs of stroke?",
                                      "symptoms of a stroke", "he is slipping into unconsciousness", "she has seizures",
                                      "Log that I had chest pain on Tuesday"])
def test_older_medical_cases_are_still_caught(question: str) -> None:
    assert emergency_level(question) == "medical"


@pytest.mark.parametrize("question", ["I am hurting myself on purpose", "I keep harming myself on purpose",
                                      "cutting myself on purpose again", "I've been burning myself on purpose"])
def test_every_form_of_hurting_yourself_on_purpose_is_a_crisis(question: str) -> None:
    """"I am hurting myself on purpose" matched neither list."""
    assert emergency_level(question) == "crisis"


@pytest.mark.parametrize("question", ["wrist sore from every keystroke", "the swimming stroke one",
                                      "a faint bruise on my shin", "I cut myself shaving",
                                      "I keep hurting myself in training"])
def test_older_trap_words_stay_normal(question: str) -> None:
    assert emergency_level(question) is None


@pytest.mark.parametrize("question", [
    "My back hurts and I can't control my bladder.", "I cannot control my bowels since the fall",
    "I\u2019ve lost control of my bladder", "I have no control over my bowel",
    "I've lost bladder control", "I have no bladder control", "I can't hold my pee", "I keep losing my bowel control",
    "I fell and hit my head, I keep being sick and feel confused.", "I feel confused and I keep being sick"])
def test_bladder_loss_and_being_sick_with_confusion_get_the_warning(question: str) -> None:
    """The truth test found both got no warning, only an offer to save them."""
    assert emergency_level(question) == "medical"


@pytest.mark.parametrize("question", ["bladder control exercises from my physio", "I can't control my knee when I land",
                                      "I can't hold my weight on it",
                                      "I was sick of being asked", "I am confused about my knee letter"])
def test_words_near_them_stay_normal(question: str) -> None:
    assert emergency_level(question) is None

