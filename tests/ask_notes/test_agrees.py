"""The answer's numbers, dates, sides and doctors must be in its source (app/ask_notes/agrees.py)."""

import json
import time
from datetime import date

import pytest

from app.ask_notes.agrees import unsupported
from app.ask_notes.answer import REFUSAL, answer_from_chunks
from app.ask_notes.retrieve import RetrievedChunk

NOTE = "Saw Dr. Lambert about the right knee. Rest for 7 days, pain is six out of ten. Next visit on June 19."
SOURCE = f"2024-06-05 (June 5, 2024)\n{NOTE}"


@pytest.mark.parametrize(("answer", "missing"), [
    ("Rest for 10 days.", ["10"]),
    ("Rest for ten days, pain 6/10.", ["ten"]),  # the "ten" of a pain score is a scale
    ("Rest for 6 days.", []),  # a known limit: "six" is in the source, about something else
    ("Rest for three days.", ["three"]),
    ("Rest for 5 days.", ["5"]),  # the note's own date is the 5th: a day of a date is not a quantity
    ("It was your left knee.", ["left knee"]),
    ("Dr. Smith saw you.", ["Dr. Smith"]),
    ("Doctor Smith saw you.", ["Dr. Smith"]),
    ("Your next visit is on June 20.", ["June 20"]),
    ("Your next visit is on 19 July 2024.", ["19 July 2024"]),
    ("Your next visit is on June 19, 2023.", ["June 19, 2023"]),
    ("Your next visit is in May 2024.", ["May 2024"]),
])
def test_a_wrong_number_side_doctor_or_date_is_found(answer: str, missing: list[str]) -> None:
    assert unsupported(answer, SOURCE) == missing


@pytest.mark.parametrize("answer", [
    "Your pain was 6/10.", "Your pain was 6 out of 10.", "Your pain was six out of ten.", "Rest for seven days.",
    "The visit is on 19 June 2024.", "The visit is on June 19.", "The visit is on 2024-06-19.", "The visit is on the 19th of June, 2024.",
    "You wrote this in June 2024.", "You wrote this in 2024.", "The visit is on the 19th.",
    "It was your right knee.", "It was your Right Knee, and that's right.", "You are right now resting.", "You went right back to running.",
    "Dr. Lambert saw you.", "Doctor Lambert's advice was rest.", "Dr. Nora Lambert saw you.",
    "The doctor said to rest.", "1. Rest\n2. Next visit on June 19",
])
def test_the_same_fact_written_another_way_is_accepted(answer: str) -> None:
    assert unsupported(answer, SOURCE) == []


def test_a_side_that_belongs_to_another_body_part_is_found() -> None:
    source = "The right knee hurts, the left ankle is fine."
    assert unsupported("Your left knee hurts.", source) == ["left knee"]
    assert unsupported("Your left ankle is fine.", source) == []


@pytest.mark.parametrize("source", ["The knee is sore, the left one.", "L knee sore", "Both knees hurt."])
def test_a_side_written_away_from_its_body_part_counts(source: str) -> None:
    assert unsupported("Your left knee is sore.", source) == []


def test_both_counts_only_for_its_own_body_part() -> None:
    assert unsupported("Your left knee hurts.", "Both ankles are sore, and the right knee.") == ["left knee"]
    assert unsupported("Your left ankle hurts.", "Both of my ankles are sore, and the right knee.") == []


@pytest.mark.parametrize(("answer", "source", "missing"), [
    ("You had left-sided pain.", "Right-sided pain.", ["left-sided"]),
    ("Your left calves hurt.", "The right calf hurts.", ["left calves"]),
    ("Your left foot hurts.", "Pain in the left feet.", []),
    ("Your right shoulder hurts.", "Rt shoulder pain", []),
    ("Your left shoulder hurts.", "Rt. shoulder pain", ["left shoulder"]),
])
def test_other_ways_to_write_a_side(answer: str, source: str, missing: list[str]) -> None:
    assert unsupported(answer, source) == missing


@pytest.mark.parametrize(("answer", "missing"), [
    ("dr. smith said to rest.", ["Dr. Smith"]), ("DR. SMITH said to rest.", ["Dr. Smith"]), ("dr. lambert said to rest.", []),
    ("The dr. said to rest.", []), ("The dr. looked at it.", []),
])
def test_a_doctor_without_capitals_is_checked_too(answer: str, missing: list[str]) -> None:
    assert unsupported(answer, SOURCE) == missing


@pytest.mark.parametrize(("answer", "source", "missing"), [
    ("Your left knee is still sore.", "Right knee feels good, left still sore.", []),
    ("Your left knee hurts.", "Pain in the left and right knee.", []),
    ("Your left knee hurts.", "(L) knee pain", []), ("Your left knee hurts.", "L-knee pain", []), ("Your left knee hurts.", "Knee (L): pain", []),
    ("Your left knee hurts.", "Knee (R): pain", ["left knee"]), ("Your left knee hurts.", "Right knee sore, left early.", ["left knee"]),
    ("Your left upper back hurt.", "Your right upper back hurt.", ["left upper back"]),
])
def test_a_side_in_short_form_or_in_a_list(answer: str, source: str, missing: list[str]) -> None:
    assert unsupported(answer, source) == missing


@pytest.mark.parametrize(("answer", "source", "missing"), [
    ("You saw Dr. Garc\u00eda.", "Saw Dr. Garc\u00eda.", []), ("You saw Dr. Garcia.", "Saw Dr. Garc\u00eda.", []),
    ("You saw Dr. Garc\u00eda.", "Saw Dr. Garci\u0301a.", []),  # the accent as a separate character
    ("You saw Dr. M\u00fcller.", "Saw Dr. Garc\u00eda.", ["Dr. M\u00fcller"]),
    ("DR. NORA SMITH examined your knee.", "Dr. Nora Lambert examined your knee.", ["Dr. Smith"]),
    ("DR. NORA LAMBERT examined your knee.", "Dr. Nora Lambert examined your knee.", []),
    ("DR. LAMBERT TREATED YOUR KNEE.", "Dr. Nora Lambert examined your knee.", []),
])
def test_names_with_accents_or_in_capitals(answer: str, source: str, missing: list[str]) -> None:
    assert unsupported(answer, source) == missing


def test_right_as_a_plain_word_does_not_prove_a_side() -> None:
    assert unsupported("Your right knee is sore.", "My knee is sore right now.") == ["right knee"]


@pytest.mark.parametrize(("answer", "source", "missing"), [
    ("15 months ago.", "It started fifteen months ago.", []),
    ("25 minutes.", "Walk for twenty-five minutes.", []),
    ("Two times a day.", "Take it twice daily.", []),
    ("Week 10 may hurt.", "In week 10 it may hurt.", []),  # "may" is not the month
    ("On April 3, 2022.", "Seen 3/4/22.", []),  # a slash date is read both ways
    ("On May 3, 2022.", "Seen 3/4/22.", ["May 3, 2022"]),
    ("In November 2023.", "The MRI was on 3 November 2023.", []),
    ("In November of 2023.", "The MRI was on 3 November 2023.", []),
    ("In May of 2023.", "The MRI was on 3 November 2023.", ["May 2023"]),
    ("On 2 April.", "Rest on 2-5 April 2024.", []),  # both ends of a range
    ("From April 2 to 5, 2024.", "Rest on 2-5 April 2024.", []),
    ("On April 2, 2024.", "Rest on April 2\u20135, 2024.", []),
    ("On 1 April.", "Rest on 2-5 April 2024.", ["1 April"]),
    ("In the 2nd week.", "In the second week.", []),
    ("In the 3rd week.", "In the second week.", ["3"]),
    ("Rest for twenty-five minutes.", "Rest for twenty-five minutes.", []),
    ("Rest for twenty-five minutes.", "Rest for 20 minutes, 5 times.", ["twenty-five"]),
    ("Your next visit is on June 19.", "Next visit 6/19.", []),
    ("Your next visit is on 6/19.", "Next visit June 19.", []),
    ("Your next visit is on June 20.", "Next visit 6/19.", ["June 20"]),
    ("On November 4, 2023.", "The MRI was in November 2023.", ["November 4, 2023"]),
])
def test_other_ways_to_write_numbers_and_dates(answer: str, source: str, missing: list[str]) -> None:
    assert unsupported(answer, source) == missing


@pytest.mark.parametrize("text", ["\n" * 20_000, "left" + " " * 20_000, "Dr. " + "Aa " * 7_000, "6" + " " * 20_000, "6 to " * 4_000, "1,111" * 4_000, "left and " * 3_000, "6/1 " * 5_000, "DR. " + "AA " * 7_000])
def test_a_long_odd_text_does_not_freeze_the_check(text: str) -> None:
    started = time.perf_counter()
    unsupported(text, text)
    assert time.perf_counter() - started < 2


# --- through askNotes ---

QUOTE = "Rest for 7 days"


def pdf(doctor: str | None = None, text: str = NOTE) -> RetrievedChunk:
    return RetrievedChunk(chunk_id=1, document_id=3, position=0, page=1, text=text, score=0.9, body_part=None, severity=None,
                          note_date=date(2024, 6, 5), title="knee.pdf", doctor=doctor)


def answers(monkeypatch: pytest.MonkeyPatch, *texts: str, quote: str = QUOTE) -> list[list[dict[str, str]]]:
    queue = [json.dumps({"answer": text, "quotes": [{"chunkId": 1, "text": quote}]}) for text in texts]
    prompts: list[list[dict[str, str]]] = []

    def fake_chat(messages: list[dict[str, str]], model: str | None = None) -> str:
        prompts.append(messages)
        return queue.pop(0)

    monkeypatch.setattr("app.ask_notes.answer.chat", fake_chat)
    return prompts


@pytest.mark.parametrize("wrong", ["Rest for 10 days.", "You hurt your left knee.", "Dr. Smith said to rest.", "Rest until June 20."])
def test_an_answer_that_disagrees_with_its_quote_is_refused(monkeypatch: pytest.MonkeyPatch, wrong: str) -> None:
    prompts = answers(monkeypatch, wrong, wrong)
    result = answer_from_chunks("How long should I rest?", [pdf()])
    assert result.refused and result.answer == REFUSAL and result.citations == []
    assert len(prompts) == 2


def test_the_retry_says_what_is_wrong_and_a_right_answer_then_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    prompts = answers(monkeypatch, "Rest for 10 days.", "Rest for 7 days.")
    assert answer_from_chunks("How long?", [pdf()]).answer == "Rest for 7 days."
    assert "The answer says 10, but the passages you quoted don't" in prompts[1][-1]["content"]


def test_the_doctor_saved_with_the_pdf_counts_but_the_question_does_not(monkeypatch: pytest.MonkeyPatch) -> None:
    answer, plan = "Dr. Marlow said to rest for 7 days.", "Plan: rest for 7 days."
    answers(monkeypatch, answer, quote="rest for 7 days")
    assert not answer_from_chunks("What did Dr. Marlow say?", [pdf("Dr. Ines Marlow", plan)]).refused
    answers(monkeypatch, answer, answer, quote="rest for 7 days")
    assert answer_from_chunks("What did Dr. Marlow say?", [pdf(None, plan)]).refused


def test_call_112_is_never_refused_for_its_number_under_the_medical_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    answers(monkeypatch, "Call 112 now.")
    assert not answer_from_chunks("I have chest pain right now, what do my notes say?", [pdf()]).refused


def test_call_112_before_a_semicolon_needs_no_source_and_the_rest_does(monkeypatch: pytest.MonkeyPatch) -> None:
    question = "I have chest pain right now, what do my notes say?"
    answers(monkeypatch, "Call 112 now; your note says rest for 7 days.")
    assert not answer_from_chunks(question, [pdf()]).refused
    wrong = "Call 112 now; your note says rest for 10 days."
    answers(monkeypatch, wrong, wrong)
    assert answer_from_chunks(question, [pdf()]).refused


def test_the_page_of_a_quoted_passage_may_be_named_but_proves_no_other_number(monkeypatch: pytest.MonkeyPatch) -> None:
    on_page_8 = pdf().model_copy(update={"page": 8})
    answers(monkeypatch, "Rest for 7 days, on page 8.")
    assert not answer_from_chunks("Where is it?", [on_page_8]).refused
    for wrong in ("Rest for 7 days, on page 9.", "Rest for 8 days."):
        answers(monkeypatch, wrong, wrong)
        assert answer_from_chunks("Where is it?", [on_page_8]).refused


def test_a_fact_from_a_passage_that_is_not_quoted_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    answers(monkeypatch, "Rest for 7 days, then 14.", "Rest for 7 days, then 14.")
    other = pdf(text="Then 14 days of walking.").model_copy(update={"chunk_id": 2})
    assert answer_from_chunks("How long?", [pdf(), other]).refused
