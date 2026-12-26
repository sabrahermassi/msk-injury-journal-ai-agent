"""Experiment 4: the fields a note is saved with are checked against the note's own text. No model, no database."""

import pytest

from app.semantic_search.extraction.check import (
    check_body_part,
    check_date,
    check_fields,
    check_severity,
    readings,
)
from app.semantic_search.extraction.schema import Injury


def fields(**values: object) -> Injury:
    base: dict[str, object] = {"injury": None, "body_part": None, "severity": None, "cause": None, "date": None}
    return Injury.model_validate(base | values)


# ---------- the date ----------

@pytest.mark.parametrize("text, saved, expected", [
    # the model took a date from the middle of the text
    ("May 9, 2021\n\nSigned up for the half marathon on September 19.", "2021-09-19", "2021-05-09"),
    ("Tuesday evening. Achilles about the same, 3 out of 10.", "2023-02-14", None),  # no date line: no date
    ("September 4, 2022\n\nSigned up for a marathon: April 16, 2023.", "2023-04-16", "2022-09-04"),
    ("Sept 4, 2022\nx", None, "2022-09-04"),  # the model left it out
    ("March 3rd, 2022\nx", None, "2022-03-03"),
    ("2022-04-03\nx", "2022-04-03", "2022-04-03"),
    ("3/4/2022\nx", "2022-04-03", "2022-04-03"),  # March 4 or April 3: the model's pick counts if it is one of them
    ("3/4/2022\nx", "2022-09-09", None),
    ("3/4/2022\nx", None, None),
    ("13/4/2022\nx", None, "2022-04-13"),  # 13 can only be a day
    ("February 30, 2022\nx", None, None),  # not a real day
    ("Ma 5, 2022\nx", None, None),
])
def test_the_date_is_the_one_on_the_first_line(text: str, saved: str | None, expected: str | None) -> None:
    assert check_date(text, saved) == expected


def test_a_slash_date_with_one_reading_is_that_reading() -> None:
    assert len(readings("3/4/2022")) == 2 and len(readings("13/4/2022")) == 1 and readings("hello") == set()


# ---------- the pain level ----------

@pytest.mark.parametrize("text, expected", [
    ("the knee is a 3 out of 10 today", 3),
    ("pain was 6/10 after the run", 6),
    ("Twisted my knee running, pain 6", 6),
    ("a 5 out of 10, then a 2 out of 10", 5),  # the first one
    ("A 1 kg bottle, 3 sets of 5, a 12 out of 10 day", None),  # 12 is not a pain level
    ("Elbow a little better this week, I use a 1 kg water bottle.", None),  # no pain level stated
])
def test_the_pain_level_is_the_one_the_note_states(text: str, expected: int | None) -> None:
    assert check_severity(text) == expected


# ---------- the body part ----------

@pytest.mark.parametrize("text, saved, hurts, expected", [
    ("The left knee went down to a 2 out of 10. Stretching the thigh.", "Left Thigh", True, "left knee"),
    ("Ankle a 2 out of 10, only on uneven ground.", "Ankle", True, "ankle"),  # lowercase, no side to add
    ("Low back stiff, a 4 out of 10.", "Low back", True, "lower back"),
    ("Achilles about the same, 3 out of 10.", "ankle", True, "achilles"),  # "ankle" is not in the note
    ("Hamstring a 1 out of 10, I only notice it if I think about it.", None, True, "hamstring"),  # left out
    ("Started wrist extension exercises with a 1 kg bottle.", None, False, None),  # no injury, nothing filled in
    ("The nail of my left big toe has turned black. Thighs almost normal.", "Toe", False, "left big toe"),
    # two sides in the text: the model's word stays
    ("My right knee and my left knee both ache, 4 out of 10.", "knee", True, "knee"),
    ("Nothing hurts.", None, False, None),
])
def test_the_body_part_is_checked_against_the_text(
    text: str, saved: str | None, hurts: bool, expected: str | None
) -> None:
    assert check_body_part(text, saved, hurts) == expected


def test_a_body_part_the_note_never_names_is_dropped_when_nothing_replaces_it() -> None:
    assert check_body_part("My jaw hurts, pain 6.", "ankle", True) is None
    assert check_body_part("The plantar band is sore, 3 out of 10.", "plantar fascia", True) is None


def test_a_body_part_outside_the_list_stays_when_the_note_names_it() -> None:
    assert check_body_part("The plantar fascia is sore, 3 out of 10.", "plantar fascia", True) == "plantar fascia"


@pytest.mark.parametrize("text, saved, expected", [
    ("My lower back hurts, pain 6.", "upper back", "lower back"),  # "back" alone is not support for "upper back"
    ("Handling the bar made my hamstring sore, 4 out of 10.", "hand", "hamstring"),  # not "Handling"
    ("Came back from a run, knee hurts, pain 6.", None, "knee"),  # "back" is not a body part here
    ("It is better on the other hand, my knee is a 3 out of 10.", None, "knee"),
    ("The hammy is a 2 out of 10.", "hamstring", "hamstring"),
])
def test_the_whole_phrase_must_be_in_the_text(text: str, saved: str | None, expected: str | None) -> None:
    assert check_body_part(text, saved, True) == expected


def test_a_sided_phrase_does_not_make_an_injury_out_of_an_exercise() -> None:
    text = "Started left wrist extension exercises with a 1 kg bottle."
    assert check_body_part(text, None, False) is None
    assert check_body_part(text, "wrist", False) == "left wrist"


@pytest.mark.parametrize("text, expected", [
    ("3/10/2022\n\nMy knee hurts, pain 7", 7),  # the date's 3/10 is not a pain level
    ("3/10/2022\n\nMy knee is sore.", None),
    ("My knee is pain 3/10 today", 3),
    ("Pain 3 days after the race, knee sore", None),  # a length of time
    ("pain 2 weeks, then pain 4", 4),
    ("Pain 5 km into the run", None),
    ("Did 8/10 reps of the calf raises, knee sore", None),  # a count, not a pain level
    ("Completed 6 out of 10 sets, then the knee was a 4 out of 10", 4),
])
def test_a_date_or_a_length_of_time_is_not_a_pain_level(text: str, expected: int | None) -> None:
    assert check_severity(text) == expected


@pytest.mark.parametrize("line", [
    "Monday, March 3, 2022", "Mar. 3, 2022", "3 March 2022", "Date: 2022-03-03", "3/3/22", "March 3rd, 2022",
])
def test_the_usual_ways_of_writing_a_date_line(line: str) -> None:
    assert check_date(f"{line}\n\nKnee sore.", "2020-01-01") == "2022-03-03"


# ---------- all three ----------

def test_check_fields_keeps_the_other_fields_and_fixes_these_three() -> None:
    note = "May 9, 2021\n\nSigned up for a race on September 19. My right shin is sore, about a 3 out of 10."
    saved = fields(injury="shin splints", cause="running", body_part="Shin", severity=8, date="2021-09-19")
    checked = check_fields(note, saved)
    assert (checked.date, checked.severity, checked.body_part) == ("2021-05-09", 3, "right shin")
    assert (checked.injury, checked.cause) == ("shin splints", "running")
    assert saved.date == "2021-09-19"  # the model's own answer is not changed in place


def test_a_note_the_model_could_not_read_is_still_checked() -> None:
    checked = check_fields("June 1, 2022\n\nThe left knee is a 4 out of 10.", fields())
    assert (checked.date, checked.severity, checked.body_part) == ("2022-06-01", 4, "left knee")


def test_a_long_run_of_spaces_before_a_body_part() -> None:
    gap = " " * 200_000
    assert check_body_part(f"came{gap}x{gap}back from a run, knee sore", None, hurts=True) == "knee"
    assert check_body_part(f"came{gap}back, knee sore", None, hurts=True) == "knee"
    assert check_body_part(f"on the other{gap}hand, knee sore", None, hurts=True) == "knee"


@pytest.mark.parametrize(("saved", "expected"), [("l hip", "left hip"), ("R. wrist", "right wrist"), ("lower back", "lower back"),
                                                 ("l spine", "l spine"), ("L 4", "l 4")])
def test_a_short_side_is_written_out(saved: str, expected: str) -> None:
    assert check_body_part("It hurts, pain 3: hip, wrist, lower back, l spine, L 4.", saved, True) == expected
