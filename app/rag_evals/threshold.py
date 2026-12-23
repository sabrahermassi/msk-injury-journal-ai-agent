"""Threshold sweep: what a minimum score does to recall, and to questions the notes can't answer.

Top-k always returns k chunks, even when none is any good. A threshold drops weak ones, but one that is
too strict also drops right ones. This measures both sides for thresholds 0.2 to 0.8:
- recall@5 on the 80 golden questions (should stay high), and
- how many of the unanswerable questions (eval/ask_notes/unanswerable.json) still get a chunk
  (should go down: those chunks would reach the model and invite a made-up answer).

Each question is searched once; every threshold is then applied to the same ranked list.
Needs Postgres with the test notes saved, and Ollama.
Run: uv run --env-file .env.eval python -m app.rag_evals.threshold --mode vector
MiniLM scores are not 0 to 1, so give its thresholds yourself:
     uv run --env-file .env.eval python -m app.rag_evals.threshold --mode weighted-0.7+minilm --thresholds -9 -7 -5 -3 -1 0 1 3
"""

import argparse
import json
from dataclasses import dataclass
from pathlib import Path

from app.ask_notes.retrieve import RetrievedChunk
from app.core.database_guard import require_eval_database
from app.core.env import require_env
from app.rag_evals.golden import GoldenCase, load_golden, load_notes
from app.rag_evals.harness import resolve_note_ids
from app.rag_evals.metrics import score_case, summarize
from app.rag_evals.retriever import Retriever
from app.rag_evals.retrievers import make_retriever
from app.semantic_search.search import SearchFilters

UNANSWERABLE_PATH = Path("eval/ask_notes/unanswerable.json")
THRESHOLDS = [0.2, 0.3, 0.4, 0.5, 0.6, 0.65, 0.7, 0.8]  # 0.65 is Project 2's MIN_SCORE


class ThresholdRetriever:
    """Wraps any retriever and drops chunks scoring below min_score."""

    def __init__(self, inner: Retriever, min_score: float) -> None:
        self.inner = inner
        self.min_score = min_score
        self.name = f"{inner.name}>={min_score}"

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        return [c for c in self.inner.search(question, top_k, filters) if c.score >= self.min_score]


@dataclass(frozen=True)
class SweepRow:
    threshold: float
    recall: float
    hit_rate: float
    unanswerable_kept: int  # unanswerable questions that still get at least one chunk


def sweep(
    golden: list[tuple[GoldenCase, list[RetrievedChunk]]],
    unanswerable: list[list[RetrievedChunk]],
    note_ids: dict[str, int],
    thresholds: list[float],
    k: int = 5,
) -> list[SweepRow]:
    """Apply each threshold to lists already retrieved (no new searches). Pure function."""
    rows = []
    for t in thresholds:
        scores = [score_case([c for c in chunks if c.score >= t], case.relevant, note_ids, k) for case, chunks in golden]
        summary = summarize(scores)
        kept = sum(1 for chunks in unanswerable if any(c.score >= t for c in chunks[:k]))
        rows.append(SweepRow(threshold=t, recall=summary.recall, hit_rate=summary.hit_rate, unanswerable_kept=kept))
    return rows


def format_sweep(rows: list[SweepRow], unanswerable_total: int) -> str:
    """A table with a bar for recall, so the knee of the curve is visible without a plot."""
    lines = [f"{'min score':>9} {'recall@5':>9} {'hit@5':>6} {'unanswerable kept':>18}  recall"]
    for r in rows:
        bar = "#" * round(r.recall * 40)
        lines.append(
            f"{r.threshold:>9.2f} {r.recall:>9.0%} {r.hit_rate:>6.0%} {f'{r.unanswerable_kept}/{unanswerable_total}':>18}  {bar}"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Recall and unanswerable questions kept, per minimum score.")
    parser.add_argument("--mode", default="vector", help="a mode with scores from 0 to 1 (vector)")
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--thresholds", type=float, nargs="+", default=THRESHOLDS, help="minimum scores to try")
    args = parser.parse_args()
    require_eval_database()

    retriever = make_retriever(args.mode, require_env("EMBED_MODEL"))
    note_ids = resolve_note_ids(load_notes())
    golden = [(case, retriever.search(case.question, args.k)) for case in load_golden()]
    questions = json.loads(UNANSWERABLE_PATH.read_text(encoding="utf-8"))
    unanswerable = [retriever.search(q, args.k) for q in questions]
    print(format_sweep(sweep(golden, unanswerable, note_ids, args.thresholds, args.k), len(questions)))


if __name__ == "__main__":
    main()
