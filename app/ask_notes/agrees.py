"""Does an answer agree with its source? Plain code, no model: every number, date, side and doctor the answer names must be in the
text it was written from.

- Numbers: digits, and the words two to twelve. "6/10" agrees with "six out of ten".
- Dates: compared as dates, so "19 June 2024", "June 19" and "2024-06-19" agree. A month and a year agree with any day in it.
- Sides: "left" or "right" before a body part.
- Doctors: the last name after "Dr." or "Doctor".

Limits: it can't see a negation ("did not hurt"), and a wrong value that is also somewhere in the source passes.
"""

import re
from collections.abc import Callable, Iterator
from typing import NamedTuple

from app.ask_notes.exact_path import MONTH_YEAR
from app.ask_notes.pdf_fields import NOT_NAMES, dates_in
from app.semantic_search.extraction.check import PART, month_number

CURLY = str.maketrans({"\u2019": "'", "\u2018": "'", "\u2212": "-"})  # I\u2019ve -> I've, \u22128 -> -8
# One number, read whole: a sign (not the "-" inside 2025-03-05), thousands ("1,000", but "101, 102" stays two ids),
# decimals and an exponent ("1e-07").
NUMBER = re.compile(
    r"(?:(?<![\w.\-])-)?(?<![\d.])(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?"
)
LIST_MARKER = re.compile(r"^[^\S\n]*\d+[.)]\s", re.MULTILINE)  # "1. " in a numbered list is not a claim


def numbers(text: str) -> set[float]:
    """The numbers in a text, as values: "8", "8.0", "08" are the same number, so are "1,000" and "1000",
    and "1e-07" and "0.0000001". "-8" and "8" are different numbers."""
    plain = LIST_MARKER.sub("", text.translate(CURLY))
    return {float(n.replace(",", "")) for n in NUMBER.findall(plain)}


UNITS = {word: value for value, word in enumerate(
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen "
    "nineteen".split(), start=1)}
TENS = {word: value * 10 for value, word in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), start=2)}
SPELLED = UNITS | TENS | {"twice": 2}
SPELLED_NUMBER = re.compile(
    rf"\b(?:({'|'.join(TENS)})[-\s]({'|'.join(list(UNITS)[:9])})|({'|'.join(SPELLED)}))\b", re.IGNORECASE
)
CLAIMED_WORD = re.compile(rf"\b(?:{'|'.join(list(UNITS)[1:12])})\b", re.IGNORECASE)  # not "one": "the left one"
# The 10 of a pain score is a scale, not a quantity: "pain 6/10" does not prove "10 days"
OUT_OF_TEN = re.compile(r"(?<=[\da-z])\s*(?:/|\bout of\b)\s*(?:10|ten)\b(?![/\d])", re.IGNORECASE)


def spelled_numbers(text: str) -> set[float]:
    return {float(TENS[m[1].lower()] + UNITS[m[2].lower()] if m[1] else SPELLED[m[3].lower()]) for m in SPELLED_NUMBER.finditer(text)}


class DateMention(NamedTuple):
    """A date as a text writes it. "June 19" has no year, "June 2024" has no day."""

    year: int | None
    month: int
    day: int | None


DAY = r"(\d{1,2})(?:st|nd|rd|th)?"
FULL_DATE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}(?!\d)|\b\d{1,2}/\d{1,2}/(?:\d{4}|\d{2})\b"
    rf"|\b{DAY}\s+(?:of\s+)?[A-Za-z]{{3,9}}\.?,?\s+\d{{4}}\b|\b[A-Za-z]{{3,9}}\.?\s+{DAY},?\s+\d{{4}}\b"
)
ORDINAL = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b")
ISO_MONTH = re.compile(r"\b(\d{4})-(\d{2})\b(?!-)")
OF_YEAR = re.compile(r"\s+of\s+(?=\d{4}\b)")  # "June of 2024"
DAY_MONTH = re.compile(rf"\b{DAY}\s+(?:of\s+)?([A-Za-z]{{3,9}})\b")
MONTH_DAY = re.compile(rf"\b([A-Za-z]{{3,9}})\.?\s+{DAY}\b(?![/.]\d)")


def month_named(word: str) -> int | None:
    """"may" and "march" are also verbs ("week 10 may hurt"), so those two count only with a capital."""
    return None if word in ("may", "march", "mar") else month_number(word)


ReadDate = Callable[[re.Match[str]], set[DateMention]]


def date_mentions(text: str) -> tuple[list[tuple[str, set[DateMention]]], str]:
    """Each date in the text, as written, with every way to read it ("3/4/22" has two), and the text without its dates."""
    found: list[tuple[str, set[DateMention]]] = []
    text = OF_YEAR.sub(" ", text)

    def take(pattern: re.Pattern[str], read: ReadDate) -> None:
        nonlocal text

        def replace(m: re.Match[str]) -> str:
            readings = read(m)
            if not readings:
                return m[0]
            found.append((m[0], readings))
            return " ; "  # not a space: the words around a date must not join into a new one

        text = pattern.sub(replace, text)

    def one(year: int | None, month: int | None, day: int | None) -> set[DateMention]:
        return {DateMention(year, month, day)} if month and 1 <= month <= 12 and (day is None or 1 <= day <= 31) else set()

    take(FULL_DATE, lambda m: {DateMention(d.year, d.month, d.day) for d in dates_in(m[0].replace(" of ", " "))})
    take(ISO_MONTH, lambda m: one(int(m[1]), int(m[2]), None))
    take(MONTH_YEAR, lambda m: one(int(m[2]), month_named(m[1]), None))
    take(DAY_MONTH, lambda m: one(None, month_named(m[2]), int(m[1])))
    take(MONTH_DAY, lambda m: one(None, month_named(m[1]), int(m[2])))
    return found, text


def date_supported(claimed: DateMention, known: set[DateMention], source_numbers: set[float]) -> bool:
    """A part that one of the two leaves out does not disagree. A year the matching date leaves out must be somewhere in the source."""
    return any(
        claimed.month == date.month
        and (claimed.day is None or claimed.day == date.day)
        and (claimed.year is None or claimed.year == date.year or (date.year is None and claimed.year in source_numbers))
        for date in known
    )


PLACE = rf"{PART}|arm|forearm|leg|feet|chest|rib|jaw|eye|ear|side|buttock|collarbone"
SIDE_WORDS = r"(?:-sided)?\s+(?:(?:lower|upper|inner|outer|front|medial|lateral)\s+)?"
CLAIMED_SIDE = re.compile(rf"\b(left|right){SIDE_WORDS}({PLACE})(?:s|es)?\b", re.IGNORECASE)
SHORT_SIDE = re.compile(rf"\b([LR])(?=\s+(?:{PLACE})(?:s|es)?\b)")  # "L knee" in a quick note
WHOLE_SIDE = {"L": "left", "R": "right"}
SIDE_IN_SOURCE = re.compile(r"\b(left|right|both|bilateral)\b(?!\s+(?:now|away|after|before|the|it|at)\b)", re.IGNORECASE)


def sides_missing(answer: str, source: str) -> Iterator[str]:
    """A side the source never writes, or that it gives only to the other knee: "left knee" from "right knee, left ankle"."""
    source = SHORT_SIDE.sub(lambda m: WHOLE_SIDE[m[1]], source)
    written = {m[1].lower() for m in SIDE_IN_SOURCE.finditer(source)}
    if written & {"both", "bilateral"}:
        return
    pairs = {(m[1].lower(), m[2].lower()) for m in CLAIMED_SIDE.finditer(source)}
    for m in CLAIMED_SIDE.finditer(answer):
        side, place = m[1].lower(), m[2].lower()
        if place == "back" and "lower" not in m[0].lower():
            continue  # "went right back to running"
        other = "right" if side == "left" else "left"
        if side not in written or ((other, place) in pairs and (side, place) not in pairs):
            yield m[0]


NAME = r"[A-Z][A-Za-z'\-]*[a-z]"
DOCTOR = re.compile(rf"\b(?:[Dd]r\b\.?|[Dd]octor)\s+({NAME}(?:\s+(?:[A-Z]\.\s+)?{NAME})*)")


def doctors_missing(answer: str, source: str) -> Iterator[str]:
    for m in DOCTOR.finditer(answer):
        names = [name.removesuffix("'s") for name in m[1].split()]
        while len(names) > 1 and names[-1].lower() in NOT_NAMES:  # "saw Dr. Lambert Monday"
            names.pop()
        if not re.search(rf"\b{re.escape(names[-1])}\b", source, re.IGNORECASE):
            yield f"Dr. {names[-1]}"


def unsupported(answer: str, source: str, check_numbers: bool = True) -> list[str]:
    """What the answer names and the source does not, as the answer writes it. [] when they agree."""
    answer, source = (OUT_OF_TEN.sub("", text.translate(CURLY)) for text in (answer, source))
    claimed, rest = date_mentions(answer)
    source_dates, source_rest = date_mentions(source)
    known = {reading for _, readings in source_dates for reading in readings}
    # a date's day is not a quantity: a note from 10 June does not prove "10 days". Its year is ("in 2024")
    source_numbers = numbers(source_rest) | spelled_numbers(source_rest) | {float(d.year) for d in known if d.year}
    missing = [text for text, readings in claimed if not any(date_supported(r, known, source_numbers) for r in readings)]
    if check_numbers:
        days = {d.day for d in known}
        rest = ORDINAL.sub(lambda m: "" if int(m[1]) in days else m[0], rest)  # "on the 14th"
        missing += [f"{n:g}" for n in sorted(numbers(rest) - source_numbers)]
        missing += [m[0] for m in CLAIMED_WORD.finditer(rest) if UNITS[m[0].lower()] not in source_numbers]
    return list(dict.fromkeys([*missing, *sides_missing(answer, source), *doctors_missing(answer, source)]))
