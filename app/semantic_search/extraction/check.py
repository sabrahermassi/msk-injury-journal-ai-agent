"""Experiment 4: check the fields a note is saved with. The note's own words beat the model's guess.

A 3B model reads a note and returns a date, a body part and a pain level. It often gets them wrong in the
same few ways, and a wrong value saved here is wrong in every later count (askDatabase, the tools):
- the date: it takes a date from the middle of the text ("signed up for a race on September 19");
- the pain level: it makes one up when the note gives none;
- the body part: it leaves it out, or names one that is not in the note ("ankle" for an Achilles note).

check_fields keeps a value only when the note's text supports it. It never invents anything: no support
means the value is dropped (a date, a pain level) or the model's value stays (a body part, if it is in the text).
"""

import re
from datetime import date

from app.semantic_search.extraction.schema import Injury

PARTS = (
    "lower back", "upper back", "back", "neck", "shoulder", "elbow", "wrist", "hand", "finger", "thumb",
    "hip flexor", "hip", "groin", "hamstring", "quad", "thigh", "knee", "shin", "calf", "achilles", "ankle",
    "heel", "foot", "big toe", "toe",
)
PART = "|".join(sorted(PARTS, key=len, reverse=True))  # longest first: "big toe" before "toe"
PART_WORD = re.compile(rf"\b({PART})(?:s|es)?\b", re.IGNORECASE)
SIDE_PART = re.compile(rf"\b(left|right)\s+({PART})(?:s|es)?\b", re.IGNORECASE)
SAME_PART = {"low back": "lower back"}  # one name for one place, so a count by body part adds up
SPELLED = {"lower back": ("low back",), "hamstring": ("hammy", "hammies")}  # other words the text can use for it
SIDES = {"left", "right"}

MONTHS = {name.lower(): number for number, name in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
     "November", "December"], start=1)}
# A first line that is only a date, written the usual ways: "May 9, 2021", "Monday, March 3, 2022",
# "Mar. 3rd, 2022", "3 March 2022", "Date: 2022-03-04", "3/4/22".
LEAD = r"^(?:date:\s*)?(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+)?"
NAMED_DATE = re.compile(LEAD + r"([A-Za-z]{3,})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\s*$", re.IGNORECASE)
DAY_FIRST_DATE = re.compile(LEAD + r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,})\.?,?\s+(\d{4})\s*$", re.IGNORECASE)
ISO_DATE = re.compile(r"^(?:date:\s*)?(\d{4})-(\d{2})-(\d{2})\s*$", re.IGNORECASE)
SLASH_DATE = re.compile(r"^(?:date:\s*)?(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})\s*$", re.IGNORECASE)
# "3 out of 10", "4/10", "pain 6". Not a date ("3/10/2022"), a length of time ("pain 3 days"), a count ("8/10 reps").
NOT_A_RATING = (
    r"(?!\s*(?:days?|weeks?|months?|years?|hours?|hrs?|minutes?|mins?|times?|km|kg|x"
    r"|reps?|sets?|laps?|rounds?|steps?|runs?|sessions?|workouts?)\b)"
)
PAIN = re.compile(
    r"(?<![\d/])(\d{1,2})\s*(?:/|out of)\s*10\b(?![/\d])" + NOT_A_RATING +
    r"|\bpain(?:\s+level)?(?:\s+(?:of|is|was|at))?\s+(\d{1,2})\b" + NOT_A_RATING,
    re.IGNORECASE,
)
# Words that are also body parts: "came back from a run", "on the other hand", "on foot".
BACK_AFTER = re.compile(
    r"(?:from|to|home|on|in|at|up|off|with|after|again|into|out|over|down|soon)\b", re.IGNORECASE)
BACK_BEFORE = re.compile(
    r"\b(?:came|come|comes|coming|get|got|getting|go|going|went|bring|brought|put|take|took|call|called|looking|"
    r"looked|bounce|bounced|bouncing|set|setting|fall|fell|fight|fought)$", re.IGNORECASE)
HAND_FOOT_BEFORE = re.compile(r"\b(?:on|in|by|at|other)$", re.IGNORECASE)


def first_line(text: str) -> str:
    return text.strip().split("\n", 1)[0].strip()


def month_number(word: str) -> int | None:
    """'April', 'Apr' and 'Sept' are April, April and September; 'Ma' is nothing."""
    word = word.lower()
    return next((number for name, number in MONTHS.items() if len(word) >= 3 and name.startswith(word)), None)


def year_number(text: str) -> int:
    return 2000 + int(text) if len(text) == 2 else int(text)


def readings(line: str) -> set[date]:
    """The dates a note's first line can mean. Empty if it is not a date line."""
    try:
        if m := NAMED_DATE.match(line):
            month = month_number(m[1])
            return {date(int(m[3]), month, int(m[2]))} if month else set()
        if m := DAY_FIRST_DATE.match(line):
            month = month_number(m[2])
            return {date(int(m[3]), month, int(m[1]))} if month else set()
        if m := ISO_DATE.match(line):
            return {date(int(m[1]), int(m[2]), int(m[3]))}
        if m := SLASH_DATE.match(line):  # 3/4/2022 is March 4 or April 3: both are possible readings
            found: set[date] = set()
            for month, day in ((int(m[1]), int(m[2])), (int(m[2]), int(m[1]))):
                try:
                    found.add(date(year_number(m[3]), month, day))
                except ValueError:
                    pass
            return found
    except ValueError:
        return set()
    return set()


def check_date(text: str, saved: str | None) -> str | None:
    """The date on the note's first line. Without one, no date: "Tuesday evening" has none, and the model's
    guess comes from a date elsewhere in the text (a race, a plan), not from the day the note was written."""
    options = readings(first_line(text))
    if not options:
        return None
    if len(options) == 1:
        return next(iter(options)).isoformat()
    try:
        chosen = date.fromisoformat(saved) if saved else None
    except ValueError:
        chosen = None
    return chosen.isoformat() if chosen in options else None  # 3/4/2022 with no way to tell: no date


def check_severity(text: str) -> int | None:
    """The pain level the note states ("a 3 out of 10", "4/10", "pain 6"). No statement, no level."""
    for m in PAIN.finditer(text):
        value = int(m[1] or m[2])
        if 1 <= value <= 10:
            return value
    return None


def plain(part: str) -> str:
    words = " ".join(part.lower().replace(".", " ").split())
    return SAME_PART.get(words, words)


def names(text: str, phrase: str) -> bool:
    """The whole phrase is in the text as whole words: not "back" in "backstroke", not "lower back" in "upper back"."""
    return any(re.search(rf"\b{re.escape(word)}(?:s|es)?\b", text, re.IGNORECASE)
               for word in (phrase, *SPELLED.get(phrase, ())))


def follows(words: re.Pattern[str], before: str) -> bool:
    """`before` ends in one of the words, then space. A \\s+$ pattern takes quadratic time on a long run of spaces."""
    return before[-1:].isspace() and words.search(before.rstrip()) is not None


def precedes(words: re.Pattern[str], after: str) -> bool:
    """`after` is space, then one of the words."""
    return after[:1].isspace() and words.match(after.lstrip()) is not None


def first_part(text: str) -> str | None:
    """The first body part the text names as a body part."""
    for m in PART_WORD.finditer(text):
        part, before, after = plain(m[1]), text[:m.start()], text[m.end():]
        if part == "back" and (precedes(BACK_AFTER, after) or follows(BACK_BEFORE, before)):
            continue
        if part in ("hand", "foot") and follows(HAND_FOOT_BEFORE, before):
            continue
        return part
    return None


SHORT_SIDE = re.compile(r"^([lr])\.? (?!spine|\d)")  # "L spine" and "L 4" are the lower spine, not the left


def check_body_part(text: str, saved: str | None, hurts: bool) -> str | None:
    """What the text supports, never more:
    - one "left knee" in the text wins;
    - the model's body part stays if the whole phrase is in the text;
    - otherwise the first body part the text names takes its place;
    - nothing supported and nothing to replace it: no body part.
    A note that does not state a pain level (hurts) gets a body part only if the model gave one:
    "left wrist extension exercises" is not an injury."""
    kept = plain(saved) if saved and saved.strip() else None
    if kept:  # "l hip" and "left hip" were counted as two places
        kept = SHORT_SIDE.sub(lambda m: "left " if m[1] == "l" else "right ", kept)
    fill = kept is not None or hurts
    phrases = {f"{m[1].lower()} {plain(m[2])}" for m in SIDE_PART.finditer(text)}
    if len(phrases) == 1 and fill:
        return next(iter(phrases))
    if kept and names(text, " ".join(w for w in kept.split() if w not in SIDES) or kept):
        return kept
    return first_part(text) if fill else None


def check_fields(text: str, fields: Injury) -> Injury:
    severity = check_severity(text)
    return fields.model_copy(update={
        "date": check_date(text, fields.date),
        "severity": severity,
        "body_part": check_body_part(text, fields.body_part, hurts=severity is not None),
    })
