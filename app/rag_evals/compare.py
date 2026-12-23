"""Run several search modes on the golden set and compare them in one table.

Each mode is one harness run (logged in query_log). The scores are also saved as JSON in
eval/rag_evals/results/, ids and numbers only, for the comparison UI and the chart.

Needs Postgres with the test notes saved (python -m app.rag_evals.load_notes) and Ollama.
Run: uv run --env-file .env.eval python -m app.rag_evals.compare --modes bm25 vector --k 5 --save baselines
"""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from app.core.database_guard import require_eval_database
from app.core.env import require_env
from app.core.run_record import run_record
from app.rag_evals.cross_encoder import MODELS as RERANKERS
from app.rag_evals.golden import GOLDEN_PATH, NOTES_PATH, GoldenCase, load_golden, load_notes
from app.rag_evals.harness import (
    CaseResult,
    new_run_id,
    resolve_note_ids,
    run_eval,
    summary_of,
)
from app.rag_evals.results import CaseNumbers, ModeResult, Results, load_results
from app.rag_evals.retrievers import MODES, make_retriever

__all__ = ["CaseNumbers", "ModeResult", "Results", "compare", "format_table", "load_results", "save"]

RESULTS_DIR = Path("eval/rag_evals/results")
KINDS = ("keyword", "paraphrase", "multi", "filtered")


def mode_result(run_id: str, results: list[CaseResult]) -> ModeResult:
    summary = summary_of(results)
    by_kind = {}
    for kind in KINDS:
        group = [r for r in results if r.case.kind == kind]
        if group:
            by_kind[kind] = summary_of(group).hit_rate
    return ModeResult(
        run_id=run_id, hit_rate=summary.hit_rate, recall=summary.recall, mrr=summary.mrr,
        avg_ms=sum(r.ms for r in results) / len(results) if results else 0.0,
        hit_rate_by_kind=by_kind,
        cases={
            r.case.id: CaseNumbers(hit=r.score.hit, recall=r.score.recall, reciprocal_rank=r.score.reciprocal_rank, ms=r.ms)
            for r in results
        },
    )


def compare(
    modes: list[str], cases: list[GoldenCase], note_ids: dict[str, int], embed_model: str, k: int, filters: bool,
    user_id: str | None = None,
) -> Results:
    """Run each mode once over all the questions."""
    out = {}
    for mode in modes:
        retriever = make_retriever(mode, embed_model, user_id) if user_id else make_retriever(mode, embed_model)
        run_id = new_run_id(mode + ("+filters" if filters else ""))
        out[mode] = mode_result(run_id, run_eval(retriever, cases, note_ids, k, run_id, filters))
    return Results(created=datetime.now(timezone.utc).isoformat(timespec="seconds"), k=k, filters=filters, modes=out)


def by_kind_cell(hit_rate: float | None) -> str:
    """'-' when no question of that kind was run, so "not measured" never looks like 0%."""
    return "-" if hit_rate is None else f"{hit_rate:.0%}"


def format_table(results: Results) -> str:
    k = results.k
    head = f"{'mode':<22} {'hit@' + str(k):>6} {'recall@' + str(k):>9} {'MRR':>6} {'avg ms':>7}"
    head += "".join(f" {kind[:10]:>10}" for kind in KINDS)
    lines = [head]
    for mode, r in results.modes.items():
        line = f"{mode:<22} {r.hit_rate:>6.0%} {r.recall:>9.0%} {r.mrr:>6.2f} {r.avg_ms:>7.0f}"
        line += "".join(f" {by_kind_cell(r.hit_rate_by_kind.get(kind)):>10}" for kind in KINDS)
        lines.append(line)
    lines.append("(the last four columns: hit rate per kind of question)")
    return "\n".join(lines)


def save(results: Results, name: str) -> Path:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"{name}.json"
    # Write a temporary file next to it, then swap it in: a crash mid-write never leaves half a file.
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(results.model_dump(), indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare search modes on the golden set.")
    parser.add_argument("--modes", nargs="+", default=["bm25", "vector"], choices=MODES)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--filters", action="store_true", help="use the golden filters on filtered questions")
    parser.add_argument("--save", metavar="NAME", help="also save to eval/rag_evals/results/NAME.json")
    parser.add_argument("--cases", nargs="+", metavar="ID", help="only these golden questions, e.g. g031 g037")
    args = parser.parse_args()
    require_eval_database()

    cases = load_golden()
    if args.cases:
        unknown = set(args.cases) - {c.id for c in cases}
        if unknown:
            parser.error(f"unknown golden ids: {sorted(unknown)}")
        cases = [c for c in cases if c.id in set(args.cases)]
    used = [model for name, model in RERANKERS.items() if any(mode.endswith(f"+{name}") for mode in args.modes)]
    made_with = run_record([GOLDEN_PATH, NOTES_PATH], rerankers=used) if args.save else None
    results = compare(args.modes, cases, resolve_note_ids(load_notes()), require_env("EMBED_MODEL"), args.k, args.filters)
    print(format_table(results))
    if args.save:
        results.made_with = made_with
        print(f"\nSaved {save(results, args.save)}")


if __name__ == "__main__":
    main()
