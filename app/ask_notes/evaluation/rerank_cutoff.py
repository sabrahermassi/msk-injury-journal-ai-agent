"""Pick the score cutoff for the best search (MiniLM over 20 candidates, 5 kept), like Project 1's threshold experiment.

MiniLM scores are not 0 to 1, so the old 0.65 cannot be used. A chunk scoring under the cutoff is dropped; when no chunk is left
the agent says "I could not find that in your notes." and no model is called.

Good questions (they have an answer): the 80 golden note questions and the 16 answerable PDF questions. For each, the number that
counts is the best MiniLM score among the relevant chunks in the top 5; a question that finds none is a miss at any cutoff.
Bad questions (nothing to find): the 8 unanswerable note questions and the 5 unanswerable PDF questions. For each, the number
is the best score of its top 5: the cutoff refuses it when that is under the cutoff.
Rule (the same as Project 1): the highest cutoff that keeps every good question that was found.

Needs: DATABASE_URL on a database that ends in _eval, the test notes saved (python -m app.rag_evals.load_notes), Ollama, MiniLM.
Run: uv run --env-file .env.eval python -m app.ask_notes.evaluation.rerank_cutoff
"""

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from functools import partial

from pydantic import BaseModel, ConfigDict, TypeAdapter

from app.ask_notes.evaluation.chunk_size import answerable_questions, caching, score
from app.ask_notes.evaluation.pdf_search import DEPTH, MODEL, as_ranking, delete_documents, load_documents
from app.ask_notes.evaluation.table_chunks import DOCUMENTS, RESULTS, TOP, DocumentQuestion
from app.ask_notes.exact_path import with_exact_filters
from app.ask_notes.retrieve import RetrievedChunk
from app.core.database_guard import require_eval_database
from app.core.embed import embed_documents
from app.core.env import require_env
from app.rag_evals.golden import load_golden, load_notes
from app.rag_evals.harness import resolve_note_ids
from app.rag_evals.metrics import is_relevant
from app.rag_evals.retriever import Retriever
from app.rag_evals.retrievers import EVAL_USER, make_retriever
from app.rag_evals.threshold import UNANSWERABLE_PATH

CUTOFFS = [x / 2 for x in range(-24, 9)]  # -12.0 to 4.0 in steps of 0.5: MiniLM's scores for this data sit between about -12 and 4


@dataclass(frozen=True)
class Row:
    cutoff: float
    good_kept: int  # good questions that found their chunk and still do with this cutoff
    bad_refused: int  # bad questions the cutoff refuses


@dataclass(frozen=True)
class Scores:
    good: list[float]  # per found good question: the best score of a relevant chunk in the top 5
    missed: int  # good questions that found no relevant chunk in the top 5 at all
    bad: list[float]  # per bad question: the best score of its top 5 (-inf when nothing came back)


def sweep(scores: Scores, cutoffs: list[float]) -> list[Row]:
    """What each cutoff does to the same scores. Pure function."""
    return [Row(c, sum(1 for s in scores.good if s >= c), sum(1 for s in scores.bad if s < c)) for c in cutoffs]


def keeps_every_good(rows: list[Row], found: int) -> Row:
    """The highest cutoff that keeps every good question that was found (the lowest cutoff always does). It is Project 1's rule,
    not the cutoff the app uses: when the scores overlap it can refuse nothing."""
    return max((row for row in rows if row.good_kept == found), key=lambda row: row.cutoff)


class QuestionFlag(BaseModel):
    """The two fields the split reads. Strict: the string "false" is an error, not a truthy value."""

    model_config = ConfigDict(strict=True)
    answerable: bool
    question: str


def split_pdf_questions(raw: list[dict[str, object]]) -> tuple[list[DocumentQuestion], list[str]]:
    """The PDF questions with an answer, and the text of the ones without. Every record is checked before it is sorted."""
    flags = [QuestionFlag.model_validate(item) for item in raw]
    return answerable_questions(raw), [flag.question for flag in flags if not flag.answerable]


def note_bad_questions(text: str) -> list[str]:
    """The unanswerable note questions: a JSON list of strings, or an error."""
    return TypeAdapter(list[str]).validate_json(text)


def best_relevant_score(chunks: list[RetrievedChunk], relevant: list[bool]) -> float | None:
    """The best score among the relevant chunks of the top 5; None when none of them is relevant."""
    kept = [c.score for c, ok in zip(chunks[:TOP], relevant[:TOP], strict=False) if ok]
    return max(kept) if kept else None


def best_score(chunks: list[RetrievedChunk]) -> float:
    return max((c.score for c in chunks[:TOP]), default=float("-inf"))


def collect(retriever: Retriever, notes_ids: dict[str, int], pdf_questions: list[DocumentQuestion], pdf_bad: list[str]) -> Scores:
    good: list[float] = []
    missed = 0
    for case in load_golden():
        chunks = retriever.search(case.question, TOP, case.filters)
        best = best_relevant_score(chunks, [any(is_relevant(c, p, notes_ids) for p in case.relevant) for c in chunks])
        if best is None:
            missed += 1
        else:
            good.append(best)
    for question in pdf_questions:
        filters = with_exact_filters(question.question, None, EVAL_USER, MODEL)  # the answer narrows by doctor and date first
        chunks = retriever.search(question.question, TOP, filters)
        relevant_flags = [score(question, as_ranking([c]))[0].hit for c in chunks]  # one chunk at a time: is it a right one?
        best = best_relevant_score(chunks, relevant_flags)
        if best is None:
            missed += 1
        else:
            good.append(best)
    bad_questions = note_bad_questions(UNANSWERABLE_PATH.read_text(encoding="utf-8")) + pdf_bad
    return Scores(good, missed, [best_score(retriever.search(q, TOP)) for q in bad_questions])


def main() -> None:
    require_eval_database()
    if require_env("EMBED_MODEL") != MODEL:
        raise SystemExit(f"EMBED_MODEL must be {MODEL}: the PDFs are saved with it.")
    raw = json.loads((DOCUMENTS / "questions.json").read_text(encoding="utf-8"))["questions"]
    pdf_questions, pdf_bad = split_pdf_questions(raw)
    note_ids = resolve_note_ids(load_notes())
    delete_documents(EVAL_USER)  # only this synthetic user's documents; the test notes stay
    try:
        load_documents(EVAL_USER, caching(partial(embed_documents, model=MODEL)))
        scores = collect(make_retriever("weighted-0.7+minilm", MODEL, EVAL_USER, documents=True), note_ids, pdf_questions, pdf_bad)
    finally:
        delete_documents(EVAL_USER)
    rows = sweep(scores, CUTOFFS)
    every_good = keeps_every_good(rows, len(scores.good))
    print(f"good questions: {len(scores.good)} found their chunk, {scores.missed} did not; bad questions: {len(scores.bad)}; top {TOP} of {DEPTH}")
    print(f"{'cutoff':>7} {'good kept':>10} {'bad refused':>12}")
    for row in rows:
        print(f"{row.cutoff:>7.1f} {row.good_kept:>5}/{len(scores.good):<4} {row.bad_refused:>7}/{len(scores.bad):<4}{'  <- the highest that keeps every good question' if row is every_good else ''}")
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"rerank-cutoff-{datetime.now():%Y%m%d-%H%M}.json"
    payload = {"keeps_every_good": every_good.cutoff, "good_found": len(scores.good), "good_missed": scores.missed, "bad": len(scores.bad),
               "lowest_good": min(scores.good), "highest_bad": max(scores.bad), "rows": [asdict(r) for r in rows]}
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"written to {path}")


if __name__ == "__main__":
    main()
