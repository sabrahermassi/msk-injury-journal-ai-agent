"""Does an answer agree with its source? Plain code, no model: every number, date, side and doctor the answer names must be in the
text it was written from.

- Numbers: digits, and the words two to twelve. "6/10" agrees with "six out of ten".
- Dates: compared as dates, so "19 June 2024", "June 19" and "2024-06-19" agree. A month and a year agree with any day in it.
- Sides: "left" or "right" before a body part, and "left-sided".
- Doctors: the last name after "Dr." or "Doctor".

What it can't see is listed in docs/ask-notes/README.md.
"""

import re
import unicodedata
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
ORDER_WORDS = {word: value for value, word in enumerate(
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth".split(), start=1)}
ORDER_WORD = re.compile(rf"\b(?:{'|'.join(ORDER_WORDS)})\b", re.IGNORECASE)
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
OF_YEAR = re.compile(r"(?<=\S)\s+of\s+(?=\d{4}\b)")  # "June of 2024"
DAY_MONTH = re.compile(rf"\b{DAY}\s+(?:of\s+)?([A-Za-z]{{3,9}})\b")
# "2-5 April 2024" and "April 2-5, 2024" name two days. "and" only in the first form: "April 2 and 5 pills"
DAYS_MONTH = re.compile(
    r"(?<![\d-])\b(\d{1,2})(?:st|nd|rd|th)?(\s{0,3}(?:[-\u2013]|\bto\b|\band\b|\bthrough\b)\s{0,3})"
    rf"(?={DAY}\s+(?:of\s+)?([A-Za-z]{{3,9}})\b((?:\.?,?\s+\d{{4}}\b)?))"
)
MONTH_DAYS = re.compile(
    rf"\b([A-Za-z]{{3,9}})\.?\s+{DAY}(\s{{0,3}}(?:[-\u2013]|\bto\b|\bthrough\b)\s{{0,3}})(\d{{1,2}})(?:st|nd|rd|th)?\b(?![/.:-]\d)((?:,?\s+\d{{4}}\b)?)"
)
MONTH_DAY = re.compile(rf"\b([A-Za-z]{{3,9}})\.?\s+{DAY}\b(?![/.]\d)")


def month_named(word: str) -> int | None:
    """"may" and "march" are also verbs ("week 10 may hurt"), so those two count only with a capital."""
    return None if word in ("may", "march", "mar") else month_number(word)


def both_days(text: str) -> str:
    """"2-5 April 2024" becomes "2 April 2024-5 April 2024", so the first day of a range is read too."""
    text = DAYS_MONTH.sub(lambda m: f"{m[1]} {m[4]}{m[5]}{m[2]}" if month_named(m[4]) else m[0], text)
    return MONTH_DAYS.sub(lambda m: f"{m[1]} {m[2]}{m[5]}{m[3]}{m[1]} {m[4]}{m[5]}" if month_named(m[1]) else m[0], text)


ReadDate = Callable[[re.Match[str]], set[DateMention]]


def date_mentions(text: str) -> tuple[list[tuple[str, set[DateMention]]], str]:
    """Each date in the text, as written, with every way to read it ("3/4/22" has two), and the text without its dates."""
    found: list[tuple[str, set[DateMention]]] = []
    text = both_days(OF_YEAR.sub(" ", text))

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


SLASH_PAIR = re.compile(r"(?<![\d/.])(\d{1,2})/(\d{1,2})(?![\d/])")  # "6/19", with no year


def slash_dates(pair: re.Match[str]) -> set[DateMention]:
    """"3/4" is March 4 or 3 April. "6/19" is only June 19, and "120/80" is no date."""
    first, second = int(pair[1]), int(pair[2])
    return {DateMention(None, month, day) for month, day in ((first, second), (second, first)) if 1 <= month <= 12 and 1 <= day <= 31}


def date_supported(claimed: DateMention, known: set[DateMention], source_numbers: set[float]) -> bool:
    """A part that one of the two leaves out does not disagree. A year the matching date leaves out must be somewhere in the source."""
    return any(
        claimed.month == date.month
        and (claimed.day is None or claimed.day == date.day)
        and (claimed.year is None or claimed.year == date.year or (date.year is None and claimed.year in source_numbers))
        for date in known
    )


PLACE = rf"{PART}|arm|forearm|leg|feet|chest|rib|jaw|eye|ear|side|buttock|collarbone|calves"
ONE_NAME = {"calves": "calf", "feet": "foot"}
SIDE_WORDS = r"(?:-sided)?\s+(?:(?:lower|upper|inner|outer|front|medial|lateral)\s+)?"
CLAIMED_SIDE = re.compile(rf"\b(left|right){SIDE_WORDS}({PLACE})(?:s|es)?\b", re.IGNORECASE)
SIDED = re.compile(r"\b(left|right)[-\s]sided\b", re.IGNORECASE)
# How clinicians shorten a side: "L knee", "Rt. shoulder", "(L) knee", "L-knee", and "Knee (L)"
SHORT_SIDE = re.compile(rf"(?:\(([LR])t?\.?\)|\b([LR])t?\b\.?)[\s-]{{1,3}}(?=(?:{PLACE})(?:s|es)?\b)")
SIDE_AFTER = re.compile(rf"\b((?:{PLACE})(?:s|es)?)\s{{0,3}}\((L|R|left|right)\)", re.IGNORECASE)
TWO_SIDES = re.compile(rf"\b(left|right)(\s+(?:and|or)\s+(?:the\s+|your\s+|my\s+)?)(?=(?:left|right){SIDE_WORDS}({PLACE})(?:s|es)?\b)", re.IGNORECASE)
WHOLE_SIDE = {"L": "left", "R": "right"}
BOTH = re.compile(rf"\b(?:both|bilateral)\s+(?:of\s+)?(?:(?:my|your|the)\s+)?({PLACE})(?:s|es)?\b", re.IGNORECASE)
SIDE_IN_SOURCE = re.compile(r"\b(left|right|both|bilateral)\b(?!\s+(?:now|away|after|before|the|it|at|early|work|home|for|to|me|my)\b)", re.IGNORECASE)


def whole_sides(text: str) -> str:
    """"L knee" and "Knee (L)" become "left knee", and "left and right knee" becomes "left knee and right knee"."""
    text = SHORT_SIDE.sub(lambda m: f"{WHOLE_SIDE[m[1] or m[2]]} ", text)
    text = SIDE_AFTER.sub(lambda m: f"{WHOLE_SIDE.get(m[2].upper(), m[2])} {m[1]}", text)
    return TWO_SIDES.sub(lambda m: f"{m[1]} {m[3]}{m[2]}", text)


def sides_named(text: str) -> list[tuple[str, str, str]]:
    """Each "left knee" in the text, as (what it says, side, body part)."""
    found = []
    for m in CLAIMED_SIDE.finditer(text):
        place = m[2].lower()
        if place != "back" or re.search("lower|upper", m[0], re.IGNORECASE):  # not "went right back to running"
            found.append((m[0], m[1].lower(), ONE_NAME.get(place, place)))
    return found


def sides_in(source: str) -> tuple[set[str], set[str], set[tuple[str, str]]]:
    """The sides a source writes with no body part, all the sides it writes, and each (side, body part) it names."""
    alone = {m[1].lower() for m in SIDE_IN_SOURCE.finditer(CLAIMED_SIDE.sub(" ", source))}
    written = {m[1].lower() for m in SIDE_IN_SOURCE.finditer(source)}
    if written & {"both", "bilateral"}:
        written |= {"left", "right"}
    both = {ONE_NAME.get(m[1].lower(), m[1].lower()) for m in BOTH.finditer(source)}
    return alone, written, {(side, place) for _, side, place in sides_named(source)} | {(s, p) for s in ("left", "right") for p in both}


def other_side_only(question: str, source: str) -> list[str]:
    """The question's "left hip" when the source has only the right one. [] when any side asked about can be there."""
    alone, _, pairs = sides_in(whole_sides(source))
    asked = sides_named(whole_sides(question))
    wrong = [said for said, side, place in asked
             if ("right" if side == "left" else "left", place) in pairs and (side, place) not in pairs and side not in alone]
    return wrong if len(wrong) == len(asked) else []


def sides_missing(answer: str, source: str) -> Iterator[str]:
    """A side the source never writes, or that it gives only to the other knee: "left knee" from "right knee, left ankle".
    A side with no body part may be about the knee: "Right knee feels good, left still sore"."""
    answer, source = whole_sides(answer), whole_sides(source)
    alone, written, pairs = sides_in(source)
    for said, side, place in sides_named(answer):
        other = "right" if side == "left" else "left"
        if side not in written or ((other, place) in pairs and (side, place) not in pairs):
            if side not in alone:
                yield said
    yield from (m[0] for m in SIDED.finditer(answer) if m[1].lower() not in written)


LETTER = r"[^\W\d_]"  # any alphabet's: "García", "Müller"
NAME = rf"(?![a-z]){LETTER}(?:{LETTER}|['\-])*(?![A-Z]){LETTER}"
DOCTOR = re.compile(rf"\b(?:DR\b\.?|[Dd]r\b\.?|[Dd]octor)\s+({NAME}(?:\s+(?:[A-Z]\.\s+)?{NAME})*)")
CAPS = r"[A-Z][A-Z'\-]+\b"
# "DR. NORA SMITH examined": in a sentence that is all capitals the name has no end, so only its first word is read
CAPS_DOCTOR = re.compile(rf"\bDR\b\.?\s+({CAPS}\s+{CAPS})(?!\s+[A-Z][A-Z'\-])")

# "dr. smith" or "DR. SMITH", but not "the dr. said"
UNCAPPED_DOCTOR = re.compile(rf"(?:\b(the|a|my|your|his|her|this|that)\s+)?\bdr\b\.?\s+({LETTER}(?:{LETTER}|['\-])+)", re.IGNORECASE)
NOT_A_DOCTOR = frozenset(
    "said says told tells asked gave advised recommended suggested thinks thought noted wrote mentioned prescribed ordered saw "
    "did was is has had wants wanted and or who visit visits appointment".split())


def doctors_named(text: str) -> Iterator[str]:
    """The last name of each doctor the text names."""
    for m in DOCTOR.finditer(text):
        names = [name.removesuffix("'s") for name in m[1].split()]
        while len(names) > 1 and names[-1].lower() in NOT_NAMES:  # "saw Dr. Lambert Monday"
            names.pop()
        yield names[-1]
    for m in UNCAPPED_DOCTOR.finditer(text):
        if not m[1] and (m[2].islower() or m[2].isupper()) and m[2].lower() not in NOT_A_DOCTOR:
            yield m[2].lower().removesuffix("'s").capitalize()
    for m in CAPS_DOCTOR.finditer(text):
        last = m[1].split()[-1].lower().removesuffix("'s")
        if last not in NOT_A_DOCTOR | NOT_NAMES:
            yield last.capitalize()


def without_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def doctors_missing(answer: str, source: str) -> Iterator[str]:
    plain = without_accents(source)  # "Dr. Garcia" agrees with "Dr. García"
    return (f"Dr. {name}" for name in doctors_named(answer)
            if not re.search(rf"\b{re.escape(without_accents(name))}\b", plain, re.IGNORECASE))


def unsupported(answer: str, source: str, check_numbers: bool = True) -> list[str]:
    """What the answer names and the source does not, as the answer writes it. [] when they agree."""
    answer, source = (OUT_OF_TEN.sub("", unicodedata.normalize("NFC", text).translate(CURLY)) for text in (answer, source))
    claimed, rest = date_mentions(answer)
    source_dates, source_rest = date_mentions(source)
    known = {reading for _, readings in source_dates for reading in readings}
    known |= {reading for pair in SLASH_PAIR.finditer(source_rest) for reading in slash_dates(pair)}
    # a date's day is not a quantity: a note from 10 June does not prove "10 days". Its year is ("in 2024")
    source_numbers = numbers(source_rest) | spelled_numbers(source_rest) | {float(d.year) for d in known if d.year}
    missing = [text for text, readings in claimed if not any(date_supported(r, known, source_numbers) for r in readings)]
    if check_numbers:
        ordered = {d.day for d in known} | {ORDER_WORDS[m[0].lower()] for m in ORDER_WORD.finditer(source_rest)}
        rest = SLASH_PAIR.sub(lambda m: "" if any(date_supported(r, known, source_numbers) for r in slash_dates(m)) else m[0], rest)
        rest = ORDINAL.sub(lambda m: "" if int(m[1]) in ordered else m[0], rest)  # "on the 14th", "the 2nd week"
        missing += [f"{n:g}" for n in sorted(numbers(rest) - source_numbers)]
        missing += [m[0] for m in SPELLED_NUMBER.finditer(rest) if (m[1] or CLAIMED_WORD.fullmatch(m[0]))
                    and not spelled_numbers(m[0]) <= source_numbers]
    return list(dict.fromkeys([*missing, *sides_missing(answer, source), *doctors_missing(answer, source)]))
