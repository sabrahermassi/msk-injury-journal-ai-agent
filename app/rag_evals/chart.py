"""The results chart: four scores for each search mode, in one grouped bar chart.

Scores: hit rate@5 and MRR (from a saved compare run) and faithfulness and answer relevance
(from the judge's files, eval/rag_evals/results/judge-<mode>-<judge model>.json).
Modes: BM25 and vector (the baselines), hybrid (RRF), and the chosen pipeline: weighted 0.7 + MiniLM.

Run, after saving the inputs:
    uv run --env-file .env.eval python -m app.rag_evals.compare --modes bm25 vector hybrid weighted-0.7+minilm --save final
    uv run --env-file .env.eval python -m app.rag_evals.judge --mode bm25 --limit 20     (and vector, hybrid, weighted-0.7+minilm)
    uv run python -m app.rag_evals.chart --results final
"""

import argparse
from dataclasses import dataclass
from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # draw to a file; no window needed

import matplotlib.pyplot as plt
from matplotlib.figure import Figure

from app.rag_evals.judge import JudgeSummary
from app.rag_evals.results import load_results

ROOT = Path(__file__).resolve().parents[2]
RESULTS_DIR = ROOT / "eval" / "rag_evals" / "results"
CHART_PATH = ROOT / "docs" / "rag-evals" / "results.png"

MODES = ["bm25", "vector", "hybrid", "weighted-0.7+minilm"]
MODE_LABELS = {"bm25": "BM25", "vector": "Vector", "hybrid": "Hybrid (RRF)", "weighted-0.7+minilm": "Weighted 0.7 + MiniLM"}
DEFAULT_JUDGE_MODEL = "qwen2.5:3b"
SCORES = ["Hit rate@5", "MRR", "Faithfulness", "Answer relevance"]
# One fixed color per mode (never by rank), checked for colorblind separation and contrast.
COLORS = {"bm25": "#257de0", "vector": "#f47230", "hybrid": "#00b894", "weighted-0.7+minilm": "#f2a600"}
TEXT, MUTED, GRID = "#191919", "#666666", "#e6e6e6"


@dataclass(frozen=True)
class ModeScores:
    mode: str
    hit_rate: float | None
    mrr: float | None
    faithfulness: float | None
    answer_relevance: float | None
    judged: int | None = None  # how many questions the judge saw (it can run on fewer, e.g. --limit 20)

    def values(self) -> list[float | None]:
        return [self.hit_rate, self.mrr, self.faithfulness, self.answer_relevance]


def judge_path(mode: str, judge_model: str, results_dir: Path = RESULTS_DIR) -> Path:
    """The file judge.py writes for one mode and one judge model (":" is not allowed in file names)."""
    return results_dir / f"judge-{mode}-{judge_model.replace(':', '-')}.json"


def collect(
    results_name: str, results_dir: Path = RESULTS_DIR, judge_model: str = DEFAULT_JUDGE_MODEL
) -> list[ModeScores]:
    """The four scores per mode. A score that hasn't been measured yet is None (no bar)."""
    results = load_results(results_dir / f"{results_name}.json")
    if results.k != 5:
        raise ValueError(
            f"{results_name}.json was saved with k={results.k}, but the chart shows top-5 scores. "
            "Save it again without --k (the default is 5)."
        )
    rows = []
    for mode in MODES:
        retrieval = results.modes.get(mode)
        path = judge_path(mode, judge_model, results_dir)
        judged = JudgeSummary.model_validate_json(path.read_text(encoding="utf-8")) if path.exists() else None
        if retrieval is None and judged is None:
            continue
        rows.append(ModeScores(
            mode=mode,
            hit_rate=retrieval.hit_rate if retrieval else None,
            mrr=retrieval.mrr if retrieval else None,
            faithfulness=measured_faithfulness(judged),
            answer_relevance=judged.answer_relevance if judged else None,
            judged=judged.questions if judged else None,
        ))
    return rows


def measured_faithfulness(judged: JudgeSummary | None) -> float | None:
    """The judge saves 0.0 when no answer got a valid verdict; that is "not measured", not 0%."""
    if judged is None or not any(c.answered and c.faithful is not None for c in judged.cases):
        return None
    return judged.faithfulness


def draw(rows: list[ModeScores]) -> Figure:
    """Grouped bars: one group per score, one bar per mode, with its value on top."""
    fig, ax = plt.subplots(figsize=(10, 5.2), dpi=150)
    fig.patch.set_facecolor("white")
    width = 0.8 / max(len(rows), 1)
    for i, row in enumerate(rows):
        in_legend = False
        for j, value in enumerate(row.values()):
            if value is None:
                continue
            x = j - 0.4 + width * (i + 0.5)
            ax.bar(x, value, width, color=COLORS[row.mode], edgecolor="white", linewidth=2,
                   label=None if in_legend else MODE_LABELS[row.mode])
            in_legend = True
            ax.text(x, value + 0.015, f"{value:.2f}", ha="center", va="bottom", fontsize=8, color=TEXT)
    ax.set_xticks(range(len(SCORES)), SCORES, fontsize=11, color=TEXT)
    ax.set_ylim(0, 1.08)
    ax.set_yticks([0, 0.25, 0.5, 0.75, 1.0], ["0", "0.25", "0.50", "0.75", "1"], color=MUTED)
    ax.yaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(MUTED)
    ax.tick_params(axis="both", length=0)
    ax.set_title("Retrieval and answer quality by search mode (golden questions, top 5)",
                 loc="left", fontsize=12, color=TEXT, pad=28)
    ax.legend(loc="upper left", bbox_to_anchor=(0, 1.08), ncol=len(rows), frameon=False, fontsize=10)
    fig.text(0.01, 0.01, footnote(rows), fontsize=8, color=MUTED)
    fig.tight_layout()
    return fig


def footnote(rows: list[ModeScores]) -> str:
    """Says how many questions the judge saw, and which bars are missing, so the chart can't overclaim."""
    judged = sorted({r.judged for r in rows if r.judged is not None})
    parts = []
    if judged:
        parts.append("Faithfulness and answer relevance: " + " / ".join(map(str, judged)) + " questions judged.")
    missing = [MODE_LABELS[r.mode] for r in rows if None in r.values()]
    if missing:
        parts.append("No bar = not measured yet: " + ", ".join(missing) + ".")
    return "  ".join(parts)


def format_table(rows: list[ModeScores]) -> str:
    """The same numbers as a table, for the README (and for readers who can't see the colors)."""
    lines = ["| Mode | " + " | ".join(SCORES) + " |", "| --- | " + " | ".join("---" for _ in SCORES) + " |"]
    for row in rows:
        cells = ["–" if v is None else f"{v:.2f}" for v in row.values()]
        lines.append(f"| {MODE_LABELS[row.mode]} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Draw the results chart.")
    parser.add_argument("--results", default="final", help="saved compare run (eval/rag_evals/results/NAME.json)")
    parser.add_argument("--judge-model", default=DEFAULT_JUDGE_MODEL, help="whose judge files to read")
    parser.add_argument("--out", type=Path, default=CHART_PATH)
    args = parser.parse_args()
    try:
        rows = collect(args.results, judge_model=args.judge_model)
    except ValueError as error:
        parser.error(str(error))
    draw(rows).savefig(args.out)
    print(f"Saved {args.out}\n")
    print(format_table(rows))


if __name__ == "__main__":
    main()
