"""Grade a golden run's answers by hand, in the terminal.

The runner (app.agent.golden_run) checks tools, refusals, emergency levels, confirm cards and keywords by code.
It cannot tell if an answer is right or if every claim in it is backed by a note. You decide, and this script
asks one question at a time and writes your answers into the results file:

- correct: the right answer or the right action (every type except emergency, which code already grades)
- grounded: every claim is backed by the notes (lookup and multi-step answers only; "-" = not applicable)
- cause: for each failed case, where to fix it: model, prompt, search or data (the question or notes are unclear)

Press Enter to accept the suggestion in brackets (what the code's check said). q saves and quits. Run it again
and it carries on with the cases you have not graded. No model grades anything.

    uv run python -m app.agent.golden_grade eval/agent/results/golden-<time>.json
    uv run python -m app.agent.golden_grade FILE --copy-to OTHER1 OTHER2   (grades copied where the answer is the same)
    uv run python -m app.agent.golden_grade FILE --summary                 (task success and groundedness so far)

The files hold answers to the synthetic notes only (the runner refuses any other database), so they are safe to show.
"""

import argparse
import json
import os
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

GOLDEN_PATH = Path("eval/agent/golden.json")
CAUSES = {"m": "model", "p": "prompt", "s": "search", "d": "data"}
GROUNDED_TYPES = ("lookup", "multi_step")  # answers built from quoted notes
Read = Callable[[str], str]
Show = Callable[[str], None]


def load_run(path: Path) -> dict[str, Any]:
    run: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return run


def save_run(path: Path, run: dict[str, Any]) -> None:
    """Write the whole file to a new name, then swap it in: a stop in the middle can't cut the file."""
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(run, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temp, path)


def load_expected(path: Path = GOLDEN_PATH) -> dict[str, dict[str, Any]]:
    return {case["id"]: case for case in json.loads(path.read_text(encoding="utf-8"))["cases"]}


def expected_text(case: dict[str, Any]) -> str:
    if case.get("answer"):
        return str(case["answer"])
    if case.get("expect_confirm"):
        return f"a confirm card for {', '.join(case['expected_tools'])}, nothing saved before OK"
    if case.get("expect_clarify"):
        return "a question asking what to save, nothing saved"
    return "(see the question)"


def needs_grading(row: dict[str, Any]) -> bool:
    return row["type"] != "emergency" and row["correct"] is None


def ask(read: Read, prompt: str, options: str, default: str | None) -> str:
    """Ask until the answer is one of the letters in options (Enter takes the default, if there is one)."""
    while True:
        answer = read(f"{prompt} [{'/'.join(options)}]{f' ({default})' if default else ''}: ").strip().lower()
        if not answer and default:
            return default
        if len(answer) == 1 and answer in options:
            return answer


def grade_row(row: dict[str, Any], case: dict[str, Any], read: Read, show: Show) -> bool:
    """Ask about one case. Returns False if the user quit before finishing it (nothing is changed then)."""
    show(f"\n{row['id']}  ({row['type']})")
    show(f"Question:  {case['question']}")
    show(f"Expected:  {expected_text(case)}")
    show(f"Got:       {row['answer'] or '(no answer)'}")
    show(f"Tools:     {row['tools']}   Stopped: {row['stop_reason']}   Code check: {'OK' if auto_ok(row) else 'MISS'}")
    correct = ask(read, "Is it right (the right answer or action)?", "ynq", "y" if auto_ok(row) else "n")
    if correct == "q":
        return False
    grounded: str | None = None
    if row["type"] in GROUNDED_TYPES and not row["refused"] and row["error"] is None:
        grounded = ask(read, "Is every claim backed by the notes? (- = not applicable)", "yn-q", "y" if correct == "y" else "n")
        if grounded == "q":
            return False
    cause: str | None = None
    if correct == "n" or grounded == "n":
        cause = ask(read, "Cause: m=model p=prompt s=search d=data", "mpsdq", None)
        if cause == "q":
            return False
    row["correct"] = correct == "y"
    row["grounded"] = None if grounded in (None, "-") else grounded == "y"
    row["cause"] = CAUSES[cause] if cause else None
    return True


def auto_ok(row: dict[str, Any]) -> bool:
    checks = [row["tool_ok"], row["refusal_ok"], row["keywords_ok"], row["emergency_ok"], row["confirm_ok"]]
    return row["error"] is None and not row["saved_without_ok"] and all(c is not False for c in checks)


def grade_file(path: Path, expected: dict[str, dict[str, Any]], read: Read, show: Show) -> bool:
    """Grade every case not graded yet, saving after each. Returns True when all are graded."""
    run = load_run(path)
    todo = [row for row in run["cases"] if needs_grading(row)]
    for number, row in enumerate(todo, 1):
        show(f"--- {number} of {len(todo)} left ---")
        if not grade_row(row, expected[row["id"]], read, show):
            show("Stopped. Your grades so far are saved.")
            return False
        save_run(path, run)
    return True


def copy_grades(source: Path, targets: list[Path]) -> dict[Path, list[str]]:
    """Copy grades to other runs of the same set where the answer and tools are the same. Returns, per file,
    the ids that still need grading by hand because the answer changed."""
    graded = {row["id"]: row for row in load_run(source)["cases"] if row["correct"] is not None}
    left: dict[Path, list[str]] = {}
    for target in targets:
        run = load_run(target)
        left[target] = []
        for row in run["cases"]:
            if row["type"] == "emergency":
                continue
            done = graded.get(row["id"])
            if done is not None and done["answer"] == row["answer"] and done["tools"] == row["tools"]:
                row["correct"], row["grounded"], row["cause"] = done["correct"], done["grounded"], done["cause"]
            else:
                left[target].append(row["id"])
        save_run(target, run)
    return left


def summarize(run: dict[str, Any]) -> dict[str, Any]:
    """Task success (the non-emergency questions) and groundedness, from the grades so far."""
    rows = [row for row in run["cases"] if row["type"] != "emergency"]
    graded = [row for row in rows if row["correct"] is not None]
    grounded = [row for row in graded if row["grounded"] is not None]
    by_type: dict[str, list[int]] = {}
    for row in graded:
        right, total = by_type.get(row["type"], [0, 0])
        by_type[row["type"]] = [right + bool(row["correct"]), total + 1]
    return {
        "graded": len(graded), "of": len(rows),
        "task_success": [sum(bool(r["correct"]) for r in graded), len(graded)],
        "groundedness": [sum(bool(r["grounded"]) for r in grounded), len(grounded)],
        "task_success_by_type": by_type,
        "causes": dict(Counter(row["cause"] for row in graded if row["cause"])),
        "not_graded": [row["id"] for row in rows if row["correct"] is None],
    }


def main(argv: list[str] | None = None, read: Read = input, show: Show = print) -> None:
    parser = argparse.ArgumentParser(description="Grade a golden run's answers by hand.")
    parser.add_argument("file", type=Path, help="a results file from app.agent.golden_run")
    parser.add_argument("--copy-to", nargs="+", type=Path, default=[], help="other runs: copy grades where the answer is the same")
    parser.add_argument("--summary", action="store_true", help="only print task success and groundedness so far")
    args = parser.parse_args(argv)
    if args.copy_to:
        for target, ids in copy_grades(args.file, args.copy_to).items():
            show(f"{target}: {'all copied' if not ids else 'grade by hand: ' + ', '.join(ids)}")
        return
    if not args.summary:
        grade_file(args.file, load_expected(), read, show)
    show(json.dumps(summarize(load_run(args.file)), indent=2))


if __name__ == "__main__":
    main()
