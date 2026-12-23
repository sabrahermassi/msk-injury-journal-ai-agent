"""Project 4.1: measure the journal before choosing a new design.

Answers one question with numbers: do all the notes fit in a 3B model's context, now and in a year?
Prints counts only: never a note's text, body part or any other value from a note.
Text stays in Postgres: the query reads its length, not the text.

The one eval that does not call require_eval_database: it measures the owner's real notes on purpose, on the real database.
Only the owner runs it, never Claude.

Run: uv run --env-file .env python -m app.redesign.measure_data
The synthetic notes: add --user synthetic
"""

import argparse
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from app.core.db import connect
from app.core.users import ONLY_USER

CHARS_PER_TOKEN = 4  # rough rule for English text; the exact count depends on the model's tokenizer
MODEL_CONTEXT = 32_768  # qwen2.5:3b's full context window
OLLAMA_DEFAULT_CONTEXT = 4_096  # what Ollama uses when num_ctx is not set, as in this app today
FIELDS = ("note_date", "body_part", "injury", "cause", "severity")
SIDE = re.compile(r"\b(left|right)\b", re.IGNORECASE)

NOTES = """
SELECT char_length(text), note_date, body_part, injury, cause, severity
FROM notes
WHERE user_id = %(user_id)s
"""
CHUNKS = """
SELECT count(*)
FROM chunks JOIN notes ON notes.id = chunks.note_id
WHERE notes.user_id = %(user_id)s
"""


@dataclass(frozen=True)
class NoteRow:
    chars: int
    note_date: date | None
    body_part: str | None
    injury: str | None
    cause: str | None
    severity: int | None


@dataclass(frozen=True)
class Profile:
    notes: int
    total_chars: int
    avg_chars: float
    max_chars: int
    months: int  # from the first to the last note_date, both counted
    notes_per_month: float
    dated_chars: int  # growth counts dated notes only: an undated note has no place on the timeline
    missing: dict[str, int]  # field name -> notes where it is empty
    body_part_spellings: int  # distinct values as saved
    body_parts: int  # distinct after lowercase, trim, and without left/right
    chunks: int

    @property
    def tokens(self) -> int:
        return estimate_tokens(self.total_chars)

    @property
    def tokens_per_month(self) -> float | None:
        """None: no dated note, so growth is unknown (not zero)."""
        return estimate_tokens(self.dated_chars) / self.months if self.months else None

    @property
    def tokens_in_a_year(self) -> int | None:
        rate = self.tokens_per_month
        return None if rate is None else round(self.tokens + 12 * rate)


def estimate_tokens(chars: int) -> int:
    return -(-chars // CHARS_PER_TOKEN)  # rounded up


def base_body_part(value: str) -> str:
    """'Right Knee ' -> 'knee': the same body part however it was written."""
    return " ".join(SIDE.sub(" ", value).lower().split())


def is_empty(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def month_span(dates: list[date]) -> int:
    if not dates:
        return 0
    first, last = min(dates), max(dates)
    return (last.year - first.year) * 12 + last.month - first.month + 1


def profile(rows: Iterable[NoteRow], chunks: int) -> Profile:
    rows = list(rows)
    lengths = [r.chars for r in rows]
    dates = [r.note_date for r in rows if r.note_date is not None]
    spellings = {r.body_part.strip() for r in rows if r.body_part and r.body_part.strip()}
    months = month_span(dates)
    return Profile(
        notes=len(rows),
        total_chars=sum(lengths),
        avg_chars=sum(lengths) / len(rows) if rows else 0.0,
        max_chars=max(lengths, default=0),
        months=months,
        notes_per_month=len(dates) / months if months else 0.0,
        dated_chars=sum(r.chars for r in rows if r.note_date is not None),
        missing={f: sum(is_empty(getattr(r, f)) for r in rows) for f in FIELDS},
        body_part_spellings=len(spellings),
        body_parts=len({base_body_part(s) for s in spellings} - {""}),
        chunks=chunks,
    )


def share(tokens: int, context: int) -> str:
    return f"{round(100 * tokens / context)}% of {context:,}"


def growth(p: Profile) -> list[str]:
    rate, year = p.tokens_per_month, p.tokens_in_a_year
    if rate is None or year is None:
        return ["Growth: unknown (no note has a date)", "In a year: unknown"]
    return [
        (f"Growth: {p.months} months with notes, {p.notes_per_month:.1f} notes "
         f"and about {round(rate):,} tokens per month (dated notes only)"),
        f"In a year: about {year:,} tokens, {share(year, MODEL_CONTEXT)}, {share(year, OLLAMA_DEFAULT_CONTEXT)}",
    ]


def report(p: Profile) -> list[str]:
    missing = ", ".join(f"{field} {count}" for field, count in p.missing.items())
    return [
        f"Notes: {p.notes}",
        (f"Length: {p.total_chars:,} characters, about {p.tokens:,} tokens "
         f"(average {estimate_tokens(round(p.avg_chars)):,}, longest {estimate_tokens(p.max_chars):,})"),
        (f"Fits now: {share(p.tokens, MODEL_CONTEXT)} (qwen2.5:3b), "
         f"{share(p.tokens, OLLAMA_DEFAULT_CONTEXT)} (Ollama default)"),
        *growth(p),
        f"Empty fields (of {p.notes} notes): {missing}",
        f"Body parts: {p.body_part_spellings} spellings, {p.body_parts} after lowercase and without left/right",
        f"Chunks: {p.chunks} ({p.chunks / p.notes if p.notes else 0:.1f} per note)",
        f"Tokens are estimated as characters / {CHARS_PER_TOKEN}.",
    ]


def load(user_id: str) -> Profile:
    with connect(with_vectors=False) as conn:
        rows = [NoteRow(*row) for row in conn.execute(NOTES, {"user_id": user_id}).fetchall()]
        found = conn.execute(CHUNKS, {"user_id": user_id}).fetchone()
    return profile(rows, chunks=found[0] if found else 0)


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure one user's notes.")
    parser.add_argument("--user", default=ONLY_USER, help="whose notes: demo (yours) or synthetic")
    for line in report(load(parser.parse_args().user)):
        print(line)


if __name__ == "__main__":
    main()
