"""One table of every compare run, rebuilt from the saved results.

Each run of app.redesign.compare saves one JSON file in eval/redesign/results/. This reads them all,
checks every row, keeps the full runs (each golden question exactly once; --limit tries are left out) and writes
docs/redesign/benchmark-results.md, so the numbers in the docs always come from the saved files.
Fake data only, so the table can go in git.

Run: uv run python -m app.redesign.benchmark
"""

import re
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, StrictBool, TypeAdapter

from app.redesign.compare import RESULTS_DIR, load_golden

OUT = Path("docs/redesign/benchmark-results.md")
KINDS = ("count", "date", "value", "advice", "trend", "quote", "none", "aggregate")
UNNAMED_MODEL = "qwen2.5-3b"  # files saved before --model existed always used LLM_MODEL from .env, which was 3B

# Three formats, oldest first: compare-80-notes-<time>, compare-80-notes-<model>-<time>, compare-<user>-80-notes-<model>-<time>.
# <time> is 20261210-2351 or 20261210-235107-a1b2c3. Files without a user were all on the extracted fields.
NAME = re.compile(
    r"compare-(?:(?P<user>synthetic(?:-truth)?)-)?(?P<notes>\d+)-notes-(?:(?P<model>.+)-)?"
    r"(?P<stamp>\d{8}-\d{4}(?:\d{2}-[0-9a-f]{6})?)\.json"
)


class SavedRow(BaseModel):
    """One answered question as compare saved it. A bad file stops the report instead of skewing it."""

    model_config = ConfigDict(extra="ignore")

    case_id: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    strategy: str = Field(min_length=1)
    correct: StrictBool  # "false" as text would otherwise count as right
    seconds: float = Field(ge=0, allow_inf_nan=False)
    calls: int = Field(ge=0)
    context_tokens: int = Field(ge=0)
    route: str | None = None


ROWS = TypeAdapter(list[SavedRow])


@dataclass
class Run:
    stamp: str
    strategy: str
    model: str
    fields: str  # "extracted" or "true"
    notes: int
    rows: list[SavedRow]


def load_runs(folder: Path | None = None, questions: list[str] | None = None) -> list[Run]:
    """One Run per strategy per file, oldest first. Only runs that answered each golden question once."""
    golden = sorted(questions if questions is not None else [case.id for case in load_golden()])
    runs = []
    for path in sorted((folder or RESULTS_DIR).glob("compare-*.json")):
        name = NAME.fullmatch(path.name)
        if not name:
            continue
        try:
            rows = ROWS.validate_json(path.read_bytes())
        except ValueError as error:
            raise SystemExit(f"{path.name} is not a valid results file: {error}") from error
        for strategy in dict.fromkeys(r.strategy for r in rows):  # keeps the order they ran in
            mine = [r for r in rows if r.strategy == strategy]
            if sorted(r.case_id for r in mine) != golden:  # a --limit try, or a question asked twice
                continue
            runs.append(Run(
                stamp=name["stamp"], strategy=strategy, model=name["model"] or UNNAMED_MODEL,
                fields="true" if name["user"] == "synthetic-truth" else "extracted",
                notes=int(name["notes"]), rows=mine,
            ))
    return sorted(runs, key=lambda r: r.stamp)


def when(stamp: str) -> str:
    """'20261210-2351' or '20261210-235107-a1b2c3' -> '2026-12-10 23:51'."""
    return f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]} {stamp[9:11]}:{stamp[11:13]}"


def kind_score(rows: list[SavedRow], kind: str) -> str:
    mine = [r for r in rows if r.kind == kind]
    return f"{sum(r.correct for r in mine)}/{len(mine)}" if mine else "-"


def tables(runs: list[Run]) -> list[str]:
    lines = [
        "| # | Run at | Option | Model | Fields | Right | % | Avg time | Model calls | Tokens per question |",
        "| - | ------ | ------ | ----- | ------ | ----- | - | -------- | ----------- | ------------------- |",
    ]
    for number, run in enumerate(runs, start=1):
        n = len(run.rows)
        right = sum(r.correct for r in run.rows)
        seconds = sum(r.seconds for r in run.rows) / n
        calls = sum(r.calls for r in run.rows) / n
        tokens = round(sum(r.context_tokens for r in run.rows) / n)
        lines.append(f"| {number} | {when(run.stamp)} | {run.strategy} | {run.model} | {run.fields} | "
                     f"{right}/{n} | {round(100 * right / n)}% | {seconds:.1f} s | {calls:.1f} | {tokens:,} |")
    lines += ["", "By kind of question (right / asked):", ""]
    lines.append("| # | Option | " + " | ".join(KINDS) + " |")
    lines.append("| - | ------ | " + " | ".join("-" * len(k) for k in KINDS) + " |")
    for number, run in enumerate(runs, start=1):
        lines.append(f"| {number} | {run.strategy} | " + " | ".join(kind_score(run.rows, k) for k in KINDS) + " |")
    routed = [(number, run) for number, run in enumerate(runs, start=1) if any(r.route for r in run.rows)]
    if routed:
        lines += ["", "Where the combination sent each question:", ""]
        for number, run in routed:
            routes = sorted({r.route for r in run.rows if r.route})
            counts = ", ".join(f"{route} {sum(r.route == route for r in run.rows)}" for route in routes)
            lines.append(f"- Run {number}: {counts}")
    return lines


def main() -> None:
    runs = load_runs()
    if not runs:
        raise SystemExit(f"No full runs in {RESULTS_DIR}: run app.redesign.compare first.")
    text = "\n".join([
        "# Benchmark results (generated)",
        "",
        ("Written by `uv run python -m app.redesign.benchmark` from the files in `eval/redesign/results/`. "
         "Don't edit by hand: run it again after a new compare run. What the runs mean: [benchmark.md](benchmark.md)."),
        "",
        *tables(runs),
        "",
    ])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(text)
    print(f"Saved {OUT}")


if __name__ == "__main__":
    main()
