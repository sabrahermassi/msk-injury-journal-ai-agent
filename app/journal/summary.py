"""The doctor summary, layer 1: the facts about each injury, built by plain code. No model, so every line is true.

For each injury (a body part with "left" and "right" removed, so "Knee", "knee" and "right knee" are one injury) it lists
the notes and the saved PDFs by date, with the first and last date, how many notes, the highest and the latest pain
level, and how the pain changed from the first to the latest note. A value the note or PDF does not say is None: the
page shows "not recorded". It reads only saved fields, never note text, and every query filters by user_id.
"""

from collections import defaultdict
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel

from app.core.db import connect

# "About the same" means the latest pain level is within this many points of the first one. A plain number, shown on the page.
ABOUT_THE_SAME = 1
MAX_NOTES = 2_000  # years of daily notes
MAX_DOCUMENTS = 200

SIDES = ("left", "right", "both", "bilateral")

Trend = Literal["lower", "higher", "about_the_same"]
TREND_WORDS: dict[str, str] = {
    "lower": "lower than at first",
    "higher": "higher than at first",
    "about_the_same": "about the same as at first",
}

NOTES = """
SELECT id, note_date, body_part, severity, cause FROM (
    SELECT id, note_date, body_part, severity, cause FROM notes n
    WHERE n.user_id = %(user_id)s
      AND (%(date_from)s::date IS NULL OR n.note_date >= %(date_from)s)
      AND (%(date_to)s::date IS NULL OR n.note_date <= %(date_to)s)
    ORDER BY n.note_date DESC NULLS LAST, n.id DESC
    LIMIT %(limit)s
) newest
ORDER BY note_date NULLS LAST, id
"""  # over the limit, the newest notes are kept

DOCUMENTS = """
SELECT id, doc_date, body_part, original_name, doc_type, doctor, clinic, diagnosis, medications, follow_ups FROM (
    SELECT id, doc_date, body_part, original_name, doc_type, doctor, clinic, diagnosis, medications, follow_ups
    FROM documents d
    WHERE d.user_id = %(user_id)s
      AND (%(date_from)s::date IS NULL OR d.doc_date >= %(date_from)s)
      AND (%(date_to)s::date IS NULL OR d.doc_date <= %(date_to)s)
    ORDER BY d.doc_date DESC NULLS LAST, d.id DESC
    LIMIT %(limit)s
) newest
ORDER BY doc_date NULLS LAST, id
"""


class SummaryNote(BaseModel):
    """One note, fields only. The note text is fetched from the page when the user opens it."""
    note_id: int
    note_date: date | None
    severity: int | None
    cause: str | None
    side: str | None  # "left", "right", "both" or None: the side that was removed from the body part


class SummaryDocument(BaseModel):
    document_id: int
    doc_date: date | None
    title: str
    doc_type: str | None
    doctor: str | None
    clinic: str | None
    diagnosis: str | None
    medications: str | None
    follow_ups: str | None
    side: str | None


class PainChange(BaseModel):
    """First to latest pain level, from the notes that have a date and a level."""
    first_date: date
    first_severity: int
    latest_date: date
    latest_severity: int
    trend: Trend
    text: str  # written here, in fixed words, from the numbers


class InjurySummary(BaseModel):
    body_part: str | None  # None = the notes and PDFs that name no body part
    first_date: date | None
    last_date: date | None
    note_count: int
    highest_severity: int | None
    latest_severity: int | None
    pain_change: PainChange | None  # None with fewer than two dated levels
    notes: list[SummaryNote]  # dated ones oldest first, then the ones without a date
    documents: list[SummaryDocument]  # oldest first, then the ones without a date


class Summary(BaseModel):
    injuries: list[InjurySummary]  # most recently active first, the unnamed group last


def body_part_key(body_part: str | None) -> tuple[str | None, str | None]:
    """("Right knee" -> ("knee", "right")). A value with no body part word left, or no value, gives None for the key."""
    if body_part is None:
        return None, None
    side: str | None = None
    words = []
    for word in body_part.lower().split():
        if word in SIDES:
            side = side or word
        else:
            words.append(word)
    return (" ".join(words) or None), side


def day(value: date) -> str:
    return f"{value:%b} {value.day}, {value.year}"


def pain_change(dated: list[tuple[date, int]]) -> PainChange | None:
    """dated: (date, severity) of the notes with both, oldest first. Needs two of them."""
    if len(dated) < 2:
        return None
    (first_date, first), (latest_date, latest) = dated[0], dated[-1]
    gap = latest - first
    trend: Trend = "about_the_same" if abs(gap) <= ABOUT_THE_SAME else ("lower" if gap < 0 else "higher")
    text = f"Pain {first} on {day(first_date)}, {latest} on {day(latest_date)} ({TREND_WORDS[trend]})."
    return PainChange(first_date=first_date, first_severity=first, latest_date=latest_date, latest_severity=latest,
                      trend=trend, text=text)


def read_rows(user_id: str, date_from: date | None, date_to: date | None) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    """The user's notes and documents in the date range. A note or PDF with no date is not in a range."""
    with connect(read_limits=True) as conn:
        params = {"user_id": user_id, "date_from": date_from, "date_to": date_to}
        notes = conn.execute(NOTES, {**params, "limit": MAX_NOTES}).fetchall()
        documents = conn.execute(DOCUMENTS, {**params, "limit": MAX_DOCUMENTS}).fetchall()
    return notes, documents


def summary(user_id: str, date_from: date | None = None, date_to: date | None = None) -> Summary:
    note_rows, document_rows = read_rows(user_id, date_from, date_to)
    notes: dict[str | None, list[SummaryNote]] = defaultdict(list)
    documents: dict[str | None, list[SummaryDocument]] = defaultdict(list)
    for note_id, note_date, body_part, severity, cause in note_rows:
        key, side = body_part_key(body_part)
        notes[key].append(SummaryNote(note_id=note_id, note_date=note_date, severity=severity, cause=cause, side=side))
    for row in document_rows:
        key, side = body_part_key(row[2])
        documents[key].append(SummaryDocument(
            document_id=row[0], doc_date=row[1], title=row[3], doc_type=row[4], doctor=row[5], clinic=row[6],
            diagnosis=row[7], medications=row[8], follow_ups=row[9], side=side,
        ))
    injuries = [injury(key, notes.get(key, []), documents.get(key, [])) for key in notes.keys() | documents.keys()]
    # Most recently active first; no date last; the group with no body part is always last.
    injuries.sort(key=lambda i: (i.body_part is None, i.last_date is None, -(i.last_date.toordinal() if i.last_date else 0), i.body_part or ""))
    return Summary(injuries=injuries)


def injury(key: str | None, notes: list[SummaryNote], documents: list[SummaryDocument]) -> InjurySummary:
    dated_notes = [n for n in notes if n.note_date is not None]
    dates = [n.note_date for n in dated_notes if n.note_date is not None] + [d.doc_date for d in documents if d.doc_date is not None]
    levels = [n.severity for n in notes if n.severity is not None]
    leveled = [(n.note_date, n.severity) for n in dated_notes if n.severity is not None and n.note_date is not None]
    return InjurySummary(
        body_part=key,
        first_date=min(dates) if dates else None,
        last_date=max(dates) if dates else None,
        note_count=len(notes),
        highest_severity=max(levels) if levels else None,
        latest_severity=leveled[-1][1] if leveled else None,
        pain_change=pain_change(leveled),
        notes=notes,
        documents=documents,
    )
