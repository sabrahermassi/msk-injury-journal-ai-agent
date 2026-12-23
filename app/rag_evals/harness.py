"""The eval harness: run every golden question through one retriever and score the results.

Prints hit rate@k, recall@k and MRR (overall and per kind of question), and writes one query log row
per question (feature "eval", with the run id, case id and search mode), so runs can be compared in SQL.

Needs Postgres with the test notes saved (python -m app.rag_evals.load_notes) and Ollama.
Run: uv run --env-file .env.eval python -m app.rag_evals.harness --mode vector --k 5
"""

import argparse
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from app.ask_notes.ingest import content_hash
from app.core import query_log
from app.core.database_guard import require_eval_database
from app.core.db import connect
from app.core.env import require_env
from app.rag_evals.golden import GoldenCase, load_golden, load_notes
from app.rag_evals.metrics import CaseScore, Summary, score_case, summarize
from app.rag_evals.retriever import Retriever
from app.rag_evals.retrievers import EVAL_USER, MODES, make_retriever


@dataclass(frozen=True)
class CaseResult:
    case: GoldenCase
    score: CaseScore
    chunk_ids: list[int]
    ms: float


def resolve_note_ids(notes: dict[str, str], user_id: str = EVAL_USER) -> dict[str, int]:
    """Test note key -> its database id, found by the note's text fingerprint. Fails if a note is missing."""
    hashes = {key: content_hash(text) for key, text in notes.items()}
    with connect(with_vectors=False) as conn:
        rows = conn.execute(
            "SELECT content_hash, id FROM notes WHERE user_id = %s AND content_hash = ANY(%s)",
            (user_id, list(hashes.values())),
        ).fetchall()
    by_hash = {row[0]: int(row[1]) for row in rows}
    missing = sorted(key for key, h in hashes.items() if h not in by_hash)
    if missing:
        raise RuntimeError(
            f"{len(missing)} test notes are not saved for user {user_id!r} ({', '.join(missing[:5])}...). "
            "Run: uv run --env-file .env.eval python -m app.rag_evals.load_notes"
        )
    return {key: by_hash[h] for key, h in hashes.items()}


def new_run_id(label: str) -> str:
    """A readable, unique id: 2026-12-07T14-03-22-vector-3f9a1c2e.

    The random ending keeps two runs started in the same second apart, so SQL never mixes their scores.
    """
    return f"{datetime.now(timezone.utc):%Y-%m-%dT%H-%M-%S}-{label}-{uuid.uuid4().hex[:8]}"


def run_eval(
    retriever: Retriever,
    cases: list[GoldenCase],
    note_ids: dict[str, int],
    k: int = 5,
    run_id: str | None = None,
    use_filters: bool = False,
) -> list[CaseResult]:
    """Search every question once and score it. Each question is one query log row."""
    run_id = run_id or new_run_id(retriever.name)
    results = []
    for case in cases:
        with query_log.tracing("eval", user_id=EVAL_USER) as trace:
            trace.run_id, trace.case_id, trace.search_mode, trace.k = run_id, case.id, retriever.name, k
            with query_log.timed("retrieval_ms"):
                chunks = retriever.search(case.question, k, case.filters if use_filters else None)
            score = score_case(chunks, case.relevant, note_ids, k)
            trace.chunk_ids = [c.chunk_id for c in chunks]
            trace.scores = [c.score for c in chunks]
            trace.hit, trace.recall, trace.reciprocal_rank = score.hit, score.recall, score.reciprocal_rank
        results.append(CaseResult(case, score, trace.chunk_ids, trace.retrieval_ms or 0.0))
    return results


def summary_of(results: list[CaseResult]) -> Summary:
    return summarize([r.score for r in results])


def format_report(name: str, results: list[CaseResult], k: int) -> str:
    """Overall scores, scores per kind of question, and the questions it missed."""
    lines = [f"{'':<12} {'questions':>9} {'hit@' + str(k):>7} {'recall@' + str(k):>9} {'MRR':>6} {'avg ms':>7}"]

    def line(label: str, group: list[CaseResult]) -> str:
        s = summary_of(group)
        ms = sum(r.ms for r in group) / len(group) if group else 0.0
        return f"{label:<12} {s.questions:>9} {s.hit_rate:>7.0%} {s.recall:>9.0%} {s.mrr:>6.2f} {ms:>7.0f}"

    lines.append(line(name, results))
    for kind in ("keyword", "paraphrase", "multi", "filtered"):
        group = [r for r in results if r.case.kind == kind]
        if group:
            lines.append(line(f"  {kind}", group))
    missed = [r.case.id for r in results if not r.score.hit]
    lines.append(f"Missed ({len(missed)}): {', '.join(missed) if missed else 'none'}")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Score one search mode on the golden set.")
    parser.add_argument("--mode", default="vector", choices=MODES)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--filters", action="store_true", help="use the golden filters on filtered questions")
    args = parser.parse_args()
    require_eval_database()

    retriever = make_retriever(args.mode, require_env("EMBED_MODEL"))
    run_id = new_run_id(args.mode + ("+filters" if args.filters else ""))
    results = run_eval(retriever, load_golden(), resolve_note_ids(load_notes()), args.k, run_id, args.filters)
    print(f"Run {run_id}\n")
    print(format_report(args.mode, results, args.k))


if __name__ == "__main__":
    main()
