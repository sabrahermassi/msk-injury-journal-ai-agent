"""Fake notes that stand in for years of journal entries, saved under the user "synthetic".

The notes are written by hand in eval/redesign/notes/batch_*.json, 20 per file, in date order.
Each note keeps its truth (date, body part, injury, pain level), so later evals can check answers exactly.
They are fake, so unlike your real notes they are safe to commit and to share.

Save them (needs Postgres and Ollama; saving again changes nothing):
    uv run --env-file .env.eval python -m app.redesign.synthetic
Check what extraction saved against the truth (prints fake values, never anything of yours):
    uv run --env-file .env.eval python -m app.redesign.synthetic --check
Read the fields again with the model and compare them with the truth (needs Ollama; reads and writes no rows):
    uv run --env-file .env.eval python -m app.redesign.synthetic --reread --runs 3
The golden set's notes (user golden, in the _eval database):
    uv run --env-file .env.eval python -m app.redesign.synthetic --check --user golden
Save them a second time with their TRUE fields, under the user "synthetic-truth" (no models, a few seconds).
This is extraction at its best: SQL on these rows shows how far fixing extraction can take SQL.
    uv run --env-file .env.eval python -m app.redesign.synthetic --truth
Delete them all, both users (your real notes are not touched):
    uv run --env-file .env.eval python -m app.redesign.synthetic --delete
"""

import argparse
import json
import re
from datetime import date
from pathlib import Path

from pydantic import BaseModel, Field

from app.ask_notes.ingest import content_hash, ingest_note, parse_date, read_fields
from app.ask_notes.setup_db import setup_db
from app.core.database_guard import require_eval_database
from app.core.db import connect
from app.core.env import require_env
from app.semantic_search.evaluation.extraction_benchmark import positive_int

SYNTHETIC_USER = "synthetic"
TRUTH_USER = "synthetic-truth"  # the same notes with their true fields, as if extraction were perfect
NOTES_DIR = Path("eval/redesign/notes")


class Truth(BaseModel):
    date: date
    body_part: str | None  # lowercase, side written out ("left knee"); None: a note where nothing hurts
    injury: str | None
    severity: int | None = Field(default=None, ge=0, le=10)  # None: the note gives no number


class SyntheticNote(BaseModel):
    id: str
    text: str = Field(min_length=1)
    truth: Truth


def load_batches(folder: Path = NOTES_DIR) -> list[SyntheticNote]:
    notes: list[SyntheticNote] = []
    for path in sorted(folder.glob("batch_*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        notes.extend(SyntheticNote.model_validate(item) for item in raw)
    return notes


def save_all(notes: list[SyntheticNote]) -> None:
    setup_db()
    model = require_env("EMBED_MODEL")
    for note in notes:
        result = ingest_note(note.text, model, user_id=SYNTHETIC_USER)
        print(f"{note.id}: note {result.note_id}, {result.chunks} chunks, "
              f"{'saved' if result.created else 'already there'}")


class Saved(BaseModel):
    """What extraction stored for one note."""
    note_date: date | None
    body_part: str | None
    severity: int | None


SIDES = {"left": "left", "l": "left", "right": "right", "r": "right"}


def split_side(body_part: str) -> tuple[str | None, str]:
    """'R. Knee' -> ('right', 'knee')."""
    words = body_part.lower().replace(".", " ").split()
    side = next((SIDES[w] for w in words if w in SIDES), None)
    return side, " ".join(w for w in words if w not in SIDES)


def same_body_part(saved: str | None, truth: str | None) -> bool:
    """Same body part, and the same side when the truth has one. 'knee' inside 'left knee joint' counts."""
    if truth is None:
        return not saved or not saved.strip()
    if not saved:
        return False
    saved_side, saved_part = split_side(saved)
    truth_side, truth_part = split_side(truth)
    part_ok = bool(saved_part) and (saved_part in truth_part or truth_part in saved_part)
    return part_ok and (truth_side is None or saved_side == truth_side)


DATE_LINE = re.compile(r"^(?:[A-Z][a-z]+ \d{1,2}(?:st|nd|rd|th)?,? \d{4}|\d{1,2}/\d{1,2}/\d{4})\s*\n")


def side_named(text: str, side: str) -> bool:
    """'left' is named as 'left' (any case) or as a capital 'L' on its own, like 'L hip'."""
    return bool(re.search(rf"\b{side}\b", text, re.IGNORECASE) or re.search(rf"\b{side[0].upper()}\b", text))


def extractable(note: SyntheticNote) -> tuple[date | None, str | None]:
    """What extraction can find in this note alone, without the notes before it.

    The truth tells the whole story ("Tuesday evening" was January 19); extraction only sees one note.
    So the date counts only when the note starts with a date line, and the side only when the text names it.
    """
    day = note.truth.date if DATE_LINE.match(note.text) else None
    part = note.truth.body_part
    if part:
        side, rest = split_side(part)
        if side and not side_named(note.text, side):
            part = rest
    return day, part


def compare(notes: list[SyntheticNote], saved: dict[str, Saved]) -> list[str]:
    """One line per field (how many extraction got right), then one line per wrong value."""
    right = {"date": 0, "pain level": 0, "body part": 0}
    wrong: list[str] = []
    missing = 0
    for n in notes:
        got = saved.get(content_hash(n.text))
        if got is None:
            missing += 1
            continue
        day, part = extractable(n)
        checks = [
            ("date", got.note_date == day, got.note_date, day),
            ("pain level", got.severity == n.truth.severity, got.severity, n.truth.severity),
            ("body part", same_body_part(got.body_part, part), got.body_part, part),
        ]
        for field, ok, value, truth in checks:
            if ok:
                right[field] += 1
            else:
                wrong.append(f"  {n.id} {field}: saved {value}, expected {truth}")
    checked = len(notes) - missing
    lines = [f"Extraction against the truth ({checked} notes saved, {missing} not saved yet):"]
    lines += [f"  {field}: {count} of {checked} right" for field, count in right.items()]
    return lines + (["Wrong:"] + wrong if wrong else [])


def load_saved(user_id: str = SYNTHETIC_USER) -> dict[str, Saved]:
    with connect(with_vectors=False) as conn:
        rows = conn.execute(
            "SELECT content_hash, note_date, body_part, severity FROM notes WHERE user_id = %s", (user_id,)
        ).fetchall()
    return {row[0]: Saved(note_date=row[1], body_part=row[2], severity=row[3]) for row in rows}


def reread(notes: list[SyntheticNote]) -> dict[str, Saved]:
    """What saving each note would store today. Prints one line per note, so two runs can be diffed."""
    found: dict[str, Saved] = {}
    for n in notes:
        fields = read_fields(n.text)
        got = Saved(note_date=parse_date(fields.date), body_part=fields.body_part, severity=fields.severity)
        print(f"{n.id}: date {got.note_date}, body part {got.body_part}, pain level {got.severity}")
        found[content_hash(n.text)] = got
    return found


SAVE_TRUTH = """
INSERT INTO notes (user_id, content_hash, text, injury, body_part, severity, cause, note_date)
VALUES (%(user_id)s, %(hash)s, %(text)s, %(injury)s, %(body_part)s, %(severity)s, NULL, %(date)s)
ON CONFLICT (user_id, content_hash) DO UPDATE
SET injury = EXCLUDED.injury, body_part = EXCLUDED.body_part, severity = EXCLUDED.severity,
    note_date = EXCLUDED.note_date
"""


def save_truth(notes: list[SyntheticNote]) -> None:
    """Save each note with its true date, body part, injury and pain level. No extraction, no chunks."""
    setup_db()
    with connect(with_vectors=False) as conn:
        for note in notes:
            conn.execute(SAVE_TRUTH, {
                "user_id": TRUTH_USER, "hash": content_hash(note.text), "text": note.text,
                "injury": note.truth.injury, "body_part": note.truth.body_part,
                "severity": note.truth.severity, "date": note.truth.date,
            })


def delete_all() -> int:
    """Delete every synthetic note of both users; their chunks go with them (ON DELETE CASCADE)."""
    with connect(with_vectors=False) as conn:
        return conn.execute(
            "DELETE FROM notes WHERE user_id = ANY(%s)", ([SYNTHETIC_USER, TRUTH_USER],)
        ).rowcount


def main() -> None:
    parser = argparse.ArgumentParser(description="Save or delete the synthetic notes.")
    parser.add_argument("--delete", action="store_true", help="delete every synthetic note")
    parser.add_argument("--check", action="store_true", help="compare the saved fields with the truth")
    parser.add_argument("--truth", action="store_true", help="save the notes with their true fields")
    parser.add_argument("--reread", action="store_true", help="read the fields again and compare them with the truth")
    parser.add_argument("--runs", type=positive_int, default=1, help="with --reread: how many times to read them all")
    parser.add_argument("--user", default=SYNTHETIC_USER,
                        help="with --check: whose saved notes to compare (the golden set: golden)")
    args = parser.parse_args()
    require_eval_database()
    if args.delete:
        print(f"Deleted {delete_all()} synthetic notes.")
        return
    notes = load_batches()
    if args.reread:
        model = require_env("LLM_MODEL")
        for run in range(1, args.runs + 1):
            print(f"{model}, run {run}")
            print("\n".join(compare(notes, reread(notes))))
        return
    if args.check:
        print("\n".join(compare(notes, load_saved(args.user))))
        return
    if args.truth:
        save_truth(notes)
        print(f"Saved {len(notes)} notes with their true fields under the user {TRUTH_USER}.")
        return
    save_all(notes)
    print(f"{len(notes)} synthetic notes from {notes[0].truth.date} to {notes[-1].truth.date}." if notes else "No notes.")


if __name__ == "__main__":
    main()
