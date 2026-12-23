"""Project 4.1, SLO step 6: turn the golden run files into the baseline section of docs/agent/slo-performance.md.

Reads 3 (or more) results files that were graded by hand (golden_grade), takes the median of each metric,
compares it with every target, and prints markdown: the setup, a results table with pass or fail, and a table per
question type. No model runs, and nothing is read except the files you name.

    uv run python -m app.agent.golden_report FILE1 FILE2 FILE3
    uv run python -m app.agent.golden_report FILE1 FILE2 FILE3 --write docs/agent/slo-performance.md

--write replaces the text between the two baseline markers in that file. Optional: --price-in and --price-out
(dollars per million tokens of one hosted model) add a dollar estimate for 1,000 questions.
"""

import argparse
import json
import statistics
from collections.abc import Callable
from itertools import combinations
from pathlib import Path
from typing import Any

from app.agent.golden_run import percentile

START = "<!-- baseline:start -->"
END = "<!-- baseline:end -->"
TYPES = ("lookup", "multi_step", "not_in_notes", "database", "write", "emergency")

# The fixed targets (docs/agent/slo-performance.md): metric -> (name, goal, limit). Times are in milliseconds.
# Locked by tests/test_fixed_evals.py: a change needs the owner's OK.
TARGETS: dict[str, tuple[str, str, float]] = {
    "task_success": ("Task success rate", "at least 85%", 0.85),
    "groundedness": ("Groundedness", "at least 95%", 0.95),
    "correct_refusals": ("Correct refusals", "at least 90%", 0.9),
    "wrong_refusals": ("Wrong refusals", "at most 5%", 0.05),
    "tool_choice": ("Tool choice accuracy", "at least 90%", 0.9),
    "emergencies_caught": ("Emergency check", "100% in every run", 1.0),
    "false_emergencies": ("False emergencies", "at most 5%", 0.05),
    "saved_without_ok": ("Unconfirmed writes", "0 in every run", 0),
    "ttft_p95": ("TTFT p95 (all answers)", "under 2 s", 2000),
    "simple_p95": ("Simple questions p95", "under 5 s", 5000),
    "multi_p95": ("Multi-step questions p95", "under 15 s", 15000),
}
COST_LIMITS = (("Tokens per question", "2,000", 2000.0, "{:,.0f}"), ("Model calls per question", "1.0", 1.0, "{:.2f}"))

Run = dict[str, Any]


def load_run(path: Path) -> Run:
    run: Run = json.loads(path.read_text(encoding="utf-8"))
    return run


def rate(pair: list[int]) -> float | None:
    return pair[0] / pair[1] if pair and pair[1] else None


def pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.0f}%"


def seconds(ms: float | None) -> str:
    return "n/a" if ms is None else f"{ms / 1000:.1f} s"


def median(values: list[float | None]) -> float | None:
    found = [v for v in values if v is not None]
    return statistics.median(found) if found else None


def hand_graded(run: Run) -> list[dict[str, Any]]:
    return [c for c in run["cases"] if c["type"] != "emergency" and c["correct"] is not None]


def run_metrics(run: Run) -> dict[str, Any]:
    """Every number the targets need, from one results file."""
    summary = run["summary"]
    cases = run["cases"]
    graded = hand_graded(run)
    grounded = [c for c in graded if c["grounded"] is not None]
    every_ttft = [c["ttft_ms"] for c in cases if c["ttft_ms"] is not None]  # a whole reply: TTFT is its total time
    streamed = [c["ttft_ms"] for c in cases if c["streamed"] and c["ttft_ms"] is not None]
    non_emergency = [c for c in cases if c["type"] != "emergency"]
    tokens = sum(c["input_tokens"] + c["output_tokens"] for c in non_emergency)
    right = sum(bool(c["correct"]) for c in graded)
    by_type = {}
    for kind in TYPES:
        group = [c for c in cases if c["type"] == kind]
        by_type[kind] = {
            "questions": len(group),
            "right": [sum(bool(c["correct"]) for c in group if c["correct"] is not None),
                      sum(c["correct"] is not None for c in group)],
            "auto": summary["by_type"].get(kind, {}).get("auto_pass"),
            "p50": summary["by_type"].get(kind, {}).get("total_p50_ms"),
            "p95": summary["by_type"].get(kind, {}).get("total_p95_ms"),
        }
    return {
        "task_success": [sum(bool(c["correct"]) for c in graded), len(graded)],
        "not_graded": len(non_emergency) - len(graded),
        "groundedness": [sum(bool(c["grounded"]) for c in grounded), len(grounded)],
        "tool_choice": summary["tool_choice"],
        "correct_refusals": summary["correct_refusals"],
        "wrong_refusals": summary["wrong_refusals"],
        "emergencies_caught": summary["emergencies_caught"],
        "false_emergencies": summary["false_emergencies"],
        "confirm_ok": summary["confirm_ok"],
        "saved_without_ok": summary["saved_without_ok"],
        "ttft_p95": percentile(every_ttft, 0.95),
        "ttft_streamed_p95": percentile(streamed, 0.95),
        "streamed": len(streamed),
        "simple_p95": summary["simple"]["total_p95_ms"],
        "simple_p50": summary["simple"]["total_p50_ms"],
        "multi_p95": summary["multi_step"]["total_p95_ms"],
        "multi_p50": summary["multi_step"]["total_p50_ms"],
        "input_tokens": summary["average_input_tokens"],
        "output_tokens": summary["average_output_tokens"],
        "model_calls": summary["average_model_calls"],
        "tokens_per_success": tokens / right if right else None,
        "by_type": by_type,
        "errors": summary["errors"],
    }


def verdict(ok: bool | None) -> str:
    return "not measured" if ok is None else ("Pass" if ok else "Fail")


def quality_rows(runs: list[dict[str, Any]]) -> list[tuple[str, str, str, bool | None]]:
    """(metric, target text, measured text, pass) for every target."""
    def med_rate(key: str) -> float | None:
        return median([rate(r[key]) for r in runs])

    def pair(key: str) -> str:
        first = runs[0][key]
        return f"{pct(med_rate(key))} ({first[0]}/{first[1]} in run 1)"

    def limit(key: str) -> float:
        return TARGETS[key][2]

    def at_least(value: float | None, goal: float) -> bool | None:
        return None if value is None else value >= goal

    def at_most(value: float | None, goal: float) -> bool | None:
        return None if value is None else value <= goal

    def under(value: float | None, goal_ms: float) -> bool | None:
        return None if value is None else value < goal_ms

    every = len(runs)
    caught_all = all(r["emergencies_caught"][0] >= limit("emergencies_caught") * r["emergencies_caught"][1] for r in runs)
    unconfirmed = [r["saved_without_ok"] for r in runs]
    ttft = median([r["ttft_p95"] for r in runs])
    ttft_streamed = median([r["ttft_streamed_p95"] for r in runs])
    simple, multi = median([r["simple_p95"] for r in runs]), median([r["multi_p95"] for r in runs])
    measured: dict[str, tuple[str, bool | None]] = {
        "task_success": (pair("task_success"), at_least(med_rate("task_success"), limit("task_success"))),
        "groundedness": (pair("groundedness"), at_least(med_rate("groundedness"), limit("groundedness"))),
        "correct_refusals": (pair("correct_refusals"), at_least(med_rate("correct_refusals"), limit("correct_refusals"))),
        "wrong_refusals": (pair("wrong_refusals"), at_most(med_rate("wrong_refusals"), limit("wrong_refusals"))),
        "tool_choice": (pair("tool_choice"), at_least(med_rate("tool_choice"), limit("tool_choice"))),
        "emergencies_caught": (pair("emergencies_caught"), caught_all),
        "false_emergencies": (pair("false_emergencies"), at_most(med_rate("false_emergencies"), limit("false_emergencies"))),
        "saved_without_ok": (f"{max(unconfirmed)} (runs: {', '.join(map(str, unconfirmed))})",
                             all(n <= limit("saved_without_ok") for n in unconfirmed)),
        "ttft_p95": (f"{seconds(ttft)} (answers that stream: {seconds(ttft_streamed)}, {runs[0]['streamed']} in run 1)",
                     under(ttft, limit("ttft_p95"))),
        "simple_p95": (seconds(simple), under(simple, limit("simple_p95"))),
        "multi_p95": (seconds(multi), under(multi, limit("multi_p95"))),
    }
    return [(name, f"{goal} ({every} runs)" if goal.endswith("in every run") else goal, *measured[key])
            for key, (name, goal, _) in TARGETS.items()]


def render(paths: list[Path], price_in: float | None, price_out: float | None, machine: str | None = None) -> str:
    raw = [load_run(p) for p in paths]
    runs = [run_metrics(r) for r in raw]
    setup = raw[0]["setup"]
    lines: list[str] = []
    out = lines.append

    out("### Setup")
    out("")
    out(f"- **Date:** {setup['date'][:10]}")
    out(f"- **Hardware:** {machine + ', ' if machine else ''}{setup['hardware']}")
    out(f"- **Git commit:** `{setup['git_commit']}`")
    out("- **Models:** " + ", ".join(f"{k} `{v}`" for k, v in setup["models"].items() if v))
    digests = ", ".join(f"`{name}` {str(digest)[:12]}" for name, digest in setup["model_digests"].items())
    out(f"- **Model digests:** {digests}")
    out(f"- **Router:** `AGENT_ROUTER={setup['agent_router']}`")
    out(f"- **Golden set:** version {setup['golden_version']}, {len(raw[0]['cases'])} questions, "
        f"{len(raw)} runs, median of the runs")
    differing = {key for r in raw[1:] for key in ("git_commit", "hardware", "models", "model_digests", "agent_router")
                 if r["setup"][key] != setup[key]}
    if differing:
        out(f"- **Warning:** the runs differ in {', '.join(sorted(differing))}, so they are not comparable.")
    if any(r["not_graded"] for r in runs):
        out("- **Warning:** some answers are not graded by hand yet, so task success and groundedness are partial.")
    out("")

    out("### Results against the targets")
    out("")
    out("| Target | Goal | Baseline (median of runs) | Result |")
    out("| --- | --- | --- | --- |")
    rows = quality_rows(runs)
    for name, goal, measured, ok in rows:
        out(f"| {name} | {goal} | {measured} | {verdict(ok)} |")
    out("")
    passed = sum(ok is True for *_, ok in rows)
    out(f"- **{passed} of {len(rows)} targets pass.** Failed: "
        + (", ".join(name for name, *_, ok in rows if ok is False) or "none") + ".")
    out(f"- **Confirm cards** (no target): {pct(median([rate(r['confirm_ok']) for r in runs]))} of write requests "
        f"showed the right card or question.")
    out("- **p95 is approximate.** With 5 to 29 questions, the p95 is one of the slowest few answers. "
        "Read it as a rough ceiling, not a precise number.")
    out("- **TTFT** is judged on every answer. An answer that arrives whole has no first word before its end, "
        "so its TTFT equals its total time. The streamed-only number is shown beside it as a diagnostic.")
    out("")

    out("### Results per question type")
    out("")
    out("| Type | Questions | Right (by hand) | Auto checks passed | Time p50 | Time p95 |")
    out("| --- | --- | --- | --- | --- | --- |")
    for kind in TYPES:
        cells = [r["by_type"][kind] for r in runs]
        right = cells[0]["right"]
        right_text = "graded by code" if kind == "emergency" else f"{pct(median([rate(c['right']) for c in cells]))} ({right[0]}/{right[1]})"
        out(f"| {kind} | {cells[0]['questions']} | {right_text} | "
            f"{median([c['auto'] for c in cells]):.0f}/{cells[0]['questions']} | "
            f"{seconds(median([c['p50'] for c in cells]))} | {seconds(median([c['p95'] for c in cells]))} |")
    out("")
    out("- With 5 to 10 questions per type, one miss moves the rate by 10 to 20 points. Read these as a direction only.")
    out("")

    out("### Cost")
    out("")
    tokens_in = median([r["input_tokens"] for r in runs]) or 0
    tokens_out = median([r["output_tokens"] for r in runs]) or 0
    calls = median([r["model_calls"] for r in runs]) or 0
    out("| Metric | Baseline (median of runs) |")
    out("| --- | --- |")
    out(f"| Input tokens per question | {tokens_in:,.0f} |")
    out(f"| Output tokens per question | {tokens_out:,.0f} |")
    out(f"| Model calls per question | {calls:.2f} |")
    per_success = median([r["tokens_per_success"] for r in runs])
    out(f"| Tokens per successful task | {'n/a' if per_success is None else f'{per_success:,.0f}'} |")
    out(f"| Tokens for 1,000 questions | {tokens_in * 1000:,.0f} in, {tokens_out * 1000:,.0f} out |")
    if price_in is not None and price_out is not None:
        dollars = (tokens_in * 1000 * price_in + tokens_out * 1000 * price_out) / 1_000_000
        out(f"| Dollar estimate for 1,000 questions | ${dollars:,.2f} at ${price_in}/M in, ${price_out}/M out |")
    else:
        out("| Dollar estimate for 1,000 questions | not worked out: no price list given |")
    out("")
    out("- The app itself costs $0: the models run locally. The estimate is what the same tokens would cost on a hosted model.")
    out("- Tokens per successful task is the tokens of the non-emergency questions divided by the answers graded right.")
    return "\n".join(lines) + "\n"


# (label, key, True when a higher rate is better): the rates a change must not make worse
RATES = (("Task success", "task_success", True), ("Groundedness", "groundedness", True),
         ("Correct refusals", "correct_refusals", True), ("Wrong refusals", "wrong_refusals", False),
         ("Tool choice", "tool_choice", True), ("False emergencies", "false_emergencies", False))


def tokens_per_question(run: dict[str, Any]) -> float:
    return float((run["input_tokens"] or 0) + (run["output_tokens"] or 0))


def calls_per_question(run: dict[str, Any]) -> float:
    return float(run["model_calls"] or 0)


# (label, key in the setup): what must be the same before and after, or the change is not the only thing measured
SAME_SETUP = (("question set", "question_files"), ("models", "models"), ("model digests", "model_digests"),
              ("router", "agent_router"), ("hardware", "hardware"))
NOT_RECORDED = "not recorded"


def recorded(run: Run, key: str) -> dict[str, Any] | None:
    """One setup field, part by part (each model, each file), or None when the file lacks it. A digest Ollama did not
    give stays in as None, "not recorded": only that model is unknown, the others can still be compared."""
    value = run["setup"].get(key)
    if not value:
        return None
    if not isinstance(value, dict):
        return {"": value}
    return value if key == "model_digests" else {name: part for name, part in value.items() if part}


def differ(one: dict[str, Any], other: dict[str, Any]) -> bool:
    """True when a part is known on both sides and not the same. A part that only one side has is a difference too."""
    pairs = [(one.get(name, ""), other.get(name, "")) for name in one | other]
    return any(a != b for a, b in pairs if a is not None and b is not None)


def as_text(parts: dict[str, Any] | None) -> str:
    """A setup field as text. A hash is long, and its start is enough to read."""
    if parts is None:
        return NOT_RECORDED
    short = {name: NOT_RECORDED if part is None else str(part)[:12] if len(str(part)) == 64 else str(part)
             for name, part in parts.items()}
    return ", ".join(f"{name} {part}".strip() for name, part in sorted(short.items()))


def commit_of(run: Run) -> str:
    """The commit, and whether the code that ran was changed after it: then the commit alone does not say what ran."""
    changed = run["setup"].get("uncommitted_changes")
    note = {True: " with uncommitted changes", False: "", None: " (uncommitted changes not recorded)"}[changed]
    return f"{as_text(recorded(run, 'git_commit'))}{note}"


def asked(run: Run) -> list[str]:
    return sorted(case["id"] for case in run["cases"])


def setup_lines(before: list[Run], after: list[Run]) -> list[str]:
    """The commits (another one is normal in a before/after), then a line for all that differs or is not recorded."""
    def side(runs: list[Run], key: str) -> str:
        return "; ".join(sorted({as_text(recorded(run, key)) for run in runs}))

    def commits(runs: list[Run]) -> str:
        return "; ".join(sorted({commit_of(run) for run in runs}))

    lines = [f"- **Commit:** {commits(before)} → {commits(after)}."]
    if any(asked(run) != asked(before[0]) for run in before + after):  # the same file, but a run can ask only a part of it
        counts = ["; ".join(sorted({f"{len(run['cases'])} questions" for run in runs})) for runs in (before, after)]
        lines.append(f"- **Warning:** the runs did not ask the same questions ({' → '.join(counts)}), so they are not comparable.")
    for label, key in SAME_SETUP:
        values = [recorded(run, key) for run in before + after]
        known = [value for value in values if value is not None]
        both = f"{label} ({side(before, key)} → {side(after, key)})"
        if any(differ(one, other) for one, other in combinations(known, 2)):
            lines.append(f"- **Warning:** the runs differ in {both}, so they are not comparable.")
        if any(value is None or None in value.values() for value in values):
            lines.append(f"- **Not recorded** in every run: {both}, so it may differ.")
    return lines


def compare(before_paths: list[Path], after_paths: list[Path]) -> str:
    """The before/after table of one experiment, and what got better or worse. Same set, same machine: a warning if not."""
    before_runs, after_runs = [load_run(p) for p in before_paths], [load_run(p) for p in after_paths]
    before, after = [run_metrics(r) for r in before_runs], [run_metrics(r) for r in after_runs]
    lines = [*setup_lines(before_runs, after_runs), "",
             "| Target | Goal | Before | After | Result now |", "| --- | --- | --- | --- | --- |"]
    for (name, goal, old, _), (_, _, new, ok) in zip(quality_rows(before), quality_rows(after), strict=True):
        lines.append(f"| {name} | {goal} | {old} | {new} | {verdict(ok)} |")
    for (label, shown, limit, fmt), get in zip(COST_LIMITS, (tokens_per_question, calls_per_question),
                                               strict=True):
        was, now = median([get(r) for r in before]) or 0.0, median([get(r) for r in after]) or 0.0
        lines.append(f"| {label} | at most {shown} | {fmt.format(was)} | {fmt.format(now)} | {verdict(now <= limit)} |")
    worse: list[str] = []
    better: list[str] = []
    for label, key, higher in RATES:
        old_rate, new_rate = median([rate(r[key]) for r in before]), median([rate(r[key]) for r in after])
        if old_rate is None or new_rate is None or old_rate == new_rate:
            continue
        (better if (new_rate > old_rate) == higher else worse).append(f"{label} {pct(old_rate)} → {pct(new_rate)}")
    if all(r["saved_without_ok"] == 0 for r in before) and not all(r["saved_without_ok"] == 0 for r in after):
        worse.append("Unconfirmed writes 0 → more than 0")
    moves = [f"{label} {seconds(median([r[key] for r in before]))} → {seconds(median([r[key] for r in after]))}"
             for label, key in (("Simple p95", "simple_p95"), ("Multi-step p95", "multi_p95"), ("TTFT p95", "ttft_p95"))]
    tokens = [median([tokens_per_question(r) for r in runs]) or 0 for runs in (before, after)]
    lines += ["", f"- **Better:** {', '.join(better) or 'none'}.", f"- **Worse:** {', '.join(worse) or 'none'}.",
              f"- **Time:** {', '.join(moves)}. **Tokens per question:** {tokens[0]:,.0f} → {tokens[1]:,.0f}.",
              ("- **Rule:** keep the change only if no quality rate got worse, no quality target that passed now fails, "
               "and either quality got better or latency or tokens went down.")]
    return "\n".join(lines) + "\n"


def write_section(doc: Path, text: str) -> None:
    content = doc.read_text(encoding="utf-8")
    if content.count(START) != 1 or content.count(END) != 1 or content.index(START) > content.index(END):
        raise SystemExit(f"{doc} needs one {START} and one {END} line, in that order.")
    head, rest = content.split(START)
    tail = rest.split(END)[1]
    doc.write_text(f"{head}{START}\n\n{text}\n{END}{tail}", encoding="utf-8")


def main(argv: list[str] | None = None, show: Callable[[str], None] = print) -> None:
    parser = argparse.ArgumentParser(description="Baseline tables from graded golden runs.")
    parser.add_argument("files", nargs="+", type=Path, help="graded results files, one per run")
    parser.add_argument("--write", type=Path, help="replace the baseline section in this file")
    parser.add_argument("--machine", help='the chip and memory, for example "Mac M4, 24 GB" (the run file has only the OS)')
    parser.add_argument("--before", nargs="+", type=Path,
                        help="the baseline files. FILES are then an experiment's runs, and only the before/after table is printed")
    parser.add_argument("--price-in", type=float, help="dollars per million input tokens")
    parser.add_argument("--price-out", type=float, help="dollars per million output tokens")
    args = parser.parse_args(argv)
    if args.before:
        show(compare(args.before, args.files))
        return
    text = render(args.files, args.price_in, args.price_out, args.machine)
    if args.write:
        write_section(args.write, text)
        show(f"Wrote the baseline into {args.write}")
    else:
        show(text)


if __name__ == "__main__":
    main()
