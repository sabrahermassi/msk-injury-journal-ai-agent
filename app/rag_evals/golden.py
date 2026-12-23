"""The golden set: questions with the exact passages that should be retrieved for them.

A passage is identified by its test note (n01..n20 in eval/ask_notes/notes.json) and a short piece of
text copied word for word from that note. Not by chunk id: chunk ids are numbers Postgres gives out,
and they change every time the notes are saved again. A retrieved chunk counts as relevant when it
belongs to that note and contains the passage.

Check the set: uv run python -m app.rag_evals.golden
"""

from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, TypeAdapter, model_validator

from app.ask_notes.chunker import chunk_note
from app.core.search_filters import SearchFilters

GOLDEN_PATH = Path("eval/rag_evals/golden.json")
NOTES_PATH = Path("eval/ask_notes/notes.json")

# keyword: exact words, names or numbers from the note (BM25 should be strong)
# paraphrase: the question says it in other words (vectors should be strong)
# multi: the answer needs passages from two notes (recall matters)
# filtered: vague on its own; a date filter picks the right note
Kind = Literal["keyword", "paraphrase", "multi", "filtered"]


class RelevantPassage(BaseModel):
    note: str = Field(pattern=r"^n\d{2}$")  # a test note id, e.g. n06
    passage: str = Field(min_length=5)  # copied word for word from that note


class GoldenCase(BaseModel):
    id: str = Field(pattern=r"^g\d{3}$")
    question: str = Field(min_length=5)
    kind: Kind
    relevant: list[RelevantPassage] = Field(min_length=1)
    filters: SearchFilters | None = None

    @model_validator(mode="after")
    def filtered_cases_have_filters(self) -> "GoldenCase":
        if (self.kind == "filtered") != (self.filters is not None):
            raise ValueError("filtered cases need filters, and only filtered cases have them")
        return self


class NoteRecord(BaseModel):
    id: str = Field(pattern=r"^n\d{2}$")
    text: str = Field(min_length=1)


def normalize(text: str) -> str:
    """Collapse spaces and line breaks, like the quote check does."""
    return " ".join(text.split())


def load_golden(path: Path = GOLDEN_PATH) -> list[GoldenCase]:
    """Read and validate the golden set. Fails on a bad field or a repeated id."""
    cases = TypeAdapter(list[GoldenCase]).validate_json(path.read_text(encoding="utf-8"))
    repeated = [case_id for case_id, count in Counter(c.id for c in cases).items() if count > 1]
    if repeated:
        raise ValueError(f"repeated golden ids: {repeated}")
    return cases


def load_notes(path: Path = NOTES_PATH) -> dict[str, str]:
    """The test notes by id: {"n01": "March 3, 2026 ..."}."""
    notes = TypeAdapter(list[NoteRecord]).validate_json(path.read_text(encoding="utf-8"))
    return {n.id: n.text for n in notes}


def problems(cases: list[GoldenCase], notes: dict[str, str]) -> list[str]:
    """Every passage must be in its note, and inside one chunk, or no retriever could ever find it whole."""
    found = []
    for case in cases:
        for rel in case.relevant:
            text = notes.get(rel.note)
            if text is None:
                found.append(f"{case.id}: unknown note {rel.note}")
            elif normalize(rel.passage) not in normalize(text):
                found.append(f"{case.id}: passage not in {rel.note}: {rel.passage!r}")
            elif not any(normalize(rel.passage) in normalize(c.text) for c in chunk_note(0, text)):
                found.append(f"{case.id}: passage split across two chunks in {rel.note}: {rel.passage!r}")
    return found


def main(golden_path: Path = GOLDEN_PATH, notes_path: Path = NOTES_PATH) -> int:
    """Print a summary and any problems. Returns 1 if a passage is broken, so CI and scripts notice."""
    cases = load_golden(golden_path)
    notes = load_notes(notes_path)
    kinds = Counter(c.kind for c in cases)
    print(f"{len(cases)} golden questions: " + ", ".join(f"{count} {kind}" for kind, count in sorted(kinds.items())))
    print(f"{sum(len(c.relevant) for c in cases)} relevant passages across {len({r.note for c in cases for r in c.relevant})} notes")
    found = problems(cases, notes)
    if found:
        print("\n".join(found))
        return 1
    print("All passages found in their note and inside one chunk.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
