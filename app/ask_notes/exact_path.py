"""The exact path: a question that names a date or a doctor narrows the user's PDFs by SQL before the search ranks anything.

"What did Dr. Halloway say about my knee?" and "the report from March 2024" name something the PDF fields hold exactly
(`documents.doctor`, `documents.doc_date`), so a filter finds it better than a vector can (the chunk-size and table tests
missed q05 and q08 for this reason). Plain code, no model.

- It narrows PDFs only. A note has no doctor, and a note's date is left alone, so every note answer stays as it was.
- A doctor is named when the question writes the last name of one of the user's own doctors after a title ("Dr. Halloway") or
  after the doctor's first name ("Nora Halloway"). A bare last name does not count, so a doctor called Page is not named by
  "what is on page 3". Two different last names (or none) name no doctor.
- A date is named when the question holds a full date or a month and a year ("March 2024" is the whole month). Several dates
  make a range.
- If the filter leaves no PDF chunk (the date is in the text but not in `doc_date`, or the doctor was read wrongly), it is not
  used: the search runs without it. A quote still has to be word for word in the passage, so a wrong match cannot become an answer.
"""

import calendar
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from app.ask_notes.pdf_fields import TITLES, dates_in
from app.ask_notes.retrieve import DocumentFilters, doctor_pattern, filter_params
from app.core.db import connect
from app.semantic_search.extraction.check import month_number
from app.core.search_filters import SearchFilters

MONTH_YEAR = re.compile(r"\b([A-Za-z]{3,9})\.?,?\s+(\d{4})\b")
DAY_MONTH_YEAR = re.compile(r"\b\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9}\.?,?\s+\d{4}\b")  # the one full-date form that holds a month and a year
MIN_NAME_LETTERS = 3  # "Li" or "Ng" would match too many words


@dataclass(frozen=True)
class Named:
    """What a question names: a doctor's last name, and a first and last day. Each is None when the question names none."""

    doctor: str | None = None
    date_from: date | None = None
    date_to: date | None = None


def last_name(doctor: str) -> str | None:
    """'Dr. Nora Halloway' is 'Halloway'; a title alone, or a name under 3 letters, has none."""
    words = [word for word in re.findall(r"[A-Za-z'’-]+", doctor) if word.lower().strip(".") not in TITLES]
    return words[-1] if words and len(words[-1]) >= MIN_NAME_LETTERS else None


DOCTOR_TITLES = "dr|doctor|mr|mrs|ms|miss|prof|professor"


def names_this_doctor(question: str, doctor: str, name: str) -> bool:
    """The question writes the doctor's last name right after a title ("Dr. Halloway", "Dr. Nora Halloway") or right after the
    doctor's own first name ("Nora Halloway"). A bare last name is not enough: a doctor called Page would otherwise be named by
    "what is on page 3", and the PDFs would be narrowed to his documents."""
    last = re.escape(name)
    if re.search(rf"\b(?i:{DOCTOR_TITLES})\.?\s+(?:[A-Z][A-Za-z'’-]*\.?\s+)?(?i:{last})\b", question):
        return True
    firsts = [word for word in re.findall(r"[A-Za-z'’-]+", doctor) if len(word) >= MIN_NAME_LETTERS and word.lower() not in DOCTOR_TITLES.split("|") and word != name]
    return any(re.search(rf"\b(?i:{re.escape(first)}\s+{last})\b", question) for first in firsts)


def doctor_named(question: str, doctors: Iterable[str]) -> str | None:
    """The one last name of the user's doctors that the question names (see names_this_doctor); None when none or several."""
    found = {name.lower(): name for doctor in doctors if (name := last_name(doctor)) and names_this_doctor(question, doctor, name)}
    return next(iter(found.values())) if len(found) == 1 else None


def dates_named(question: str) -> tuple[date | None, date | None]:
    """The first and last day the question names. A full date is that day; a month and a year is the whole month.
    "12 March 2024" holds "March 2024", so a month written inside a full date adds nothing; a month written on its own
    ("from March 2024 through 14 January 2025", "March 2024 and 14 March 2024") is an end of the range too.
    A year that is no date (0000) is skipped."""
    full_dates = [m.span() for m in DAY_MONTH_YEAR.finditer(question) if dates_in(m[0])]
    ranges = [(day, day) for day in dates_in(question)]
    for m in MONTH_YEAR.finditer(question):
        month = month_number(m[1])
        if not month or any(start <= m.start() and m.end() <= end for start, end in full_dates):
            continue
        try:
            ranges.append((date(int(m[2]), month, 1), date(int(m[2]), month, calendar.monthrange(int(m[2]), month)[1])))
        except ValueError:
            continue
    return (min(first for first, _ in ranges), max(last for _, last in ranges)) if ranges else (None, None)


def question_names(question: str, doctors: Iterable[str]) -> Named:
    date_from, date_to = dates_named(question)
    return Named(doctor_named(question, doctors), date_from, date_to)


# The user's own doctors, and how many of their PDF chunks pass the caller's filters and the exact filter. user_id filters both, as everywhere.
DOCTORS_SQL = "SELECT DISTINCT doctor FROM documents WHERE user_id = %s AND doctor IS NOT NULL"
COUNT_SQL = """
SELECT count(*)
FROM chunks c
JOIN documents d ON d.id = c.document_id
WHERE d.user_id = %(user_id)s
  AND c.embed_model = %(embed_model)s
  AND (%(body_part)s::text IS NULL OR d.body_part ILIKE %(body_part)s)
  AND %(min_severity)s::int IS NULL
  AND (%(date_from)s::date IS NULL OR d.doc_date >= %(date_from)s)
  AND (%(date_to)s::date IS NULL OR d.doc_date <= %(date_to)s)
  AND (%(doctor)s::text IS NULL OR d.doctor ~* %(doctor)s)
  AND (%(doc_date_from)s::date IS NULL OR d.doc_date >= %(doc_date_from)s)
  AND (%(doc_date_to)s::date IS NULL OR d.doc_date <= %(doc_date_to)s)
"""


def with_exact_filters(question: str, filters: SearchFilters | None, user_id: str, embed_model: str) -> SearchFilters | None:
    """The filters to search with: the caller's, plus the doctor and the dates the question names, for PDFs only.

    A filter the caller already set is not replaced (a named date is ignored when the caller set any date). When the question
    names nothing, or the named filter leaves no PDF chunk, the caller's filters come back unchanged."""
    current = filters if isinstance(filters, DocumentFilters) else DocumentFilters.model_validate((filters or SearchFilters()).model_dump())
    with connect(with_vectors=False, read_limits=True) as conn:
        doctors = [row[0] for row in conn.execute(DOCTORS_SQL, (user_id,)).fetchall()]
        named = question_names(question, doctors)
        doctor = current.doctor or named.doctor
        dated_by_caller = any(day is not None for day in (current.date_from, current.date_to, current.doc_date_from, current.doc_date_to))
        date_from, date_to = (current.doc_date_from, current.doc_date_to) if dated_by_caller else (named.date_from, named.date_to)
        if doctor is None and date_from is None and date_to is None:
            return filters
        params = filter_params(current, user_id, embed_model, True)  # the caller's own filters count too
        params.update(doctor=doctor_pattern(doctor) if doctor else None, doc_date_from=date_from, doc_date_to=date_to)
        row = conn.execute(COUNT_SQL, params).fetchone()
    if row is None or row[0] == 0:
        return filters
    return current.model_copy(update={"doctor": doctor, "doc_date_from": date_from, "doc_date_to": date_to})
