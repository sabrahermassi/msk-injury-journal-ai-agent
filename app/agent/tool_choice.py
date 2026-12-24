"""The tool-choice test set: 41 questions, each labeled with the tools it needs.

The 3 clarify cases check askUser is used when the request is missing something.
The 4 db cases check askDatabase is used to count and rank.
The 4 write cases check the model proposes addNote or rememberFact only when asked.
A proposed write counts as a used tool; nothing is saved, the run stops at "needs_confirmation".

Used three times in Project 4: here to check the tools are chosen well, in the Trace UI
step for the baseline numbers, and in the Hybrid router step to compare against.

A case is right when the agent used exactly the expected set of tools (order and repeats ignored)
and ended with an answer, or with a write proposal waiting for the user's confirm.
Prints ids, tool names and numbers only: never answers or note text.
It runs on the 80 synthetic notes of the _eval database (load them with app.agent.golden_run --load). baseline.json and
hybrid.json are from before that rule, on other notes: don't compare a new run with them.

    uv run --env-file .env.eval python -m app.agent.tool_choice
    uv run --env-file .env.eval python -m app.agent.tool_choice --save eval/agent/results/baseline-eval-db.json
    uv run --env-file .env.eval python -m app.agent.tool_choice --hybrid --save eval/agent/results/hybrid-eval-db.json \
        --compare eval/agent/results/baseline-eval-db.json

--hybrid sends each case through the hybrid router first: a confident searchNotes or askNotes
match runs the tool directly with 0 model calls, everything else goes to the agent as before.
--compare prints this run next to a saved one: right tools, seconds and model calls.

--save also writes the run to a JSON file (the baseline): ids, tools and numbers only, like
the printout, so later steps (the hybrid router) can be compared against it.
"""

import argparse
import json
import os
import time
from datetime import date
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, TypeAdapter

from app.agent.agent import AgentResult, run_agent
from app.agent.hybrid import run_hybrid
from app.agent.golden_run import AGENT_USER
from app.agent.tools import default_registry
from app.core.database_guard import require_eval_database

CASES_PATH = Path(__file__).with_name("tool_choice_cases.json")


class Case(BaseModel):
    id: str
    question: str
    expected: list[str]  # [] means no tool, more than one means "agent needed"


def load_cases(path: Path = CASES_PATH) -> list[Case]:
    return TypeAdapter(list[Case]).validate_json(path.read_text(encoding="utf-8"))


def tools_used(result: AgentResult) -> set[str]:
    """Every tool the model called, including a write it proposed and one refused for not being asked."""
    used = {step.tool for step in result.steps}
    if result.paused and not result.paused.by_code:
        used.add("askUser")  # the model asked a clarifying question; a question our code asks is not its choice
    return used | {result.pending.tool} if result.pending else used


def is_right(case: Case, used: set[str], stop_reason: str = "answered") -> bool:
    """Right = exactly the expected tools (order and repeats ignored) AND the run ended with an answer
    (or a proposed write, waiting for the user's confirm).

    A run that used the right tool but gave up (max_steps, time_budget, empty_reply) is a miss:
    the user got no answer.
    """
    finished = ("answered", "needs_confirmation", "needs_clarification", "failed_check")  # tools chosen, run ended
    return stop_reason in finished and used == set(case.expected)


@dataclass
class Row:
    case: Case
    used: set[str]
    right: bool
    seconds: float
    model_calls: int | None  # None when the run crashed: the count is unknown, not zero
    stop_reason: str
    route: str = "agent"  # "searchNotes" or "askNotes" when the router answered without the agent


def run_case(case: Case, hybrid: bool = False) -> Row:
    started = time.monotonic()
    route = "agent"
    registry = default_registry(AGENT_USER)  # the synthetic notes are saved as this user (golden_run --load)
    try:
        if hybrid:
            routed = run_hybrid(case.question, None, registry)
            result = routed.result
            route = routed.decision.route if routed.direct else "agent"  # its tool may have failed: then the agent answered
        else:
            result = run_agent(case.question, registry)
    except Exception as error:  # noqa: BLE001 - a crashed run counts as a wrong choice, and the eval goes on
        return Row(case, {f"error: {type(error).__name__}"}, False, time.monotonic() - started, None, "error")
    used = tools_used(result)
    return Row(case, used, is_right(case, used, result.stop_reason), time.monotonic() - started, result.model_calls,
               result.stop_reason, route)


@dataclass
class Summary:
    right: int
    total: int
    errors: int
    average_seconds: float
    average_model_calls: float | None  # over the runs that finished; None if none did


def wrong_routes(rows: list[Row]) -> list[str]:
    """The cases the router answered directly with a tool that is not the expected one."""
    return [row.case.id for row in rows if row.route != "agent" and row.case.expected != [row.route]]


def summarize(rows: list[Row]) -> Summary:
    counted = [row.model_calls for row in rows if row.model_calls is not None]
    return Summary(
        right=sum(row.right for row in rows),
        total=len(rows),
        errors=len(rows) - len(counted),
        average_seconds=sum(row.seconds for row in rows) / len(rows),
        average_model_calls=sum(counted) / len(counted) if counted else None,
    )


GROUPS = ("none", "calc", "search", "ask", "multi", "write", "db", "clarify")


def results(rows: list[Row], summary: Summary, mode: str = "agent") -> dict[str, object]:
    """The run as JSON: no question text, no answers, nothing from the notes."""
    return {
        "date": date.today().isoformat(),
        "model": os.environ.get("LLM_MODEL"),  # noqa: TID251 - saved with the results; may be unset
        "mode": mode,
        "direct_routes": sum(row.route != "agent" for row in rows),
        "wrong_routes": wrong_routes(rows),
        "right": summary.right,
        "total": summary.total,
        "right_percent": round(100 * summary.right / summary.total, 1),
        "average_seconds": round(summary.average_seconds, 2),
        "average_model_calls": None if summary.average_model_calls is None else round(summary.average_model_calls, 2),
        "crashed_runs": summary.errors,
        "groups": {kind: [sum(r.right for r in group), len(group)]
                   for kind in GROUPS if (group := [r for r in rows if r.case.id.startswith(kind + "-")])},
        "cases": [
            {"id": row.case.id, "expected": sorted(row.case.expected), "used": sorted(row.used), "right": row.right,
             "seconds": round(row.seconds, 2), "model_calls": row.model_calls, "stop_reason": row.stop_reason,
             "route": row.route}
            for row in rows
        ],
    }


def comparison(saved: dict[str, Any], now: dict[str, Any]) -> list[str]:
    """Two runs side by side, then the cases whose result changed. Ids and numbers only."""
    def show(run: dict[str, Any], key: str) -> str:
        return "n/a" if run.get(key) is None else str(run[key])

    lines = [f"{'':22}{show(saved, 'mode'):>12}{show(now, 'mode'):>12}"]
    for label, key in (("right tools %", "right_percent"), ("average seconds", "average_seconds"),
                       ("average model calls", "average_model_calls"), ("direct routes", "direct_routes")):
        lines.append(f"{label:22}{show(saved, key):>12}{show(now, key):>12}")
    before = {case["id"]: case for case in saved.get("cases", [])}
    for case in now.get("cases", []):
        old = before.get(case["id"])
        if old is not None and old["right"] != case["right"]:
            change = "now right" if case["right"] else "now MISSED"
            lines.append(f"  {case['id']:10} {change} (route {case.get('route', 'agent')})")
    return lines


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the 41 tool-choice cases through the agent.")
    parser.add_argument("--save", type=Path, help="also write the results to this JSON file")
    parser.add_argument("--hybrid", action="store_true", help="step 14: route each case through the hybrid router first")
    parser.add_argument("--compare", type=Path, help="print this run next to a saved one (for example the baseline)")
    args = parser.parse_args(argv)
    require_eval_database(reader=True)
    rows = []
    for case in load_cases():
        row = run_case(case, hybrid=args.hybrid)
        rows.append(row)
        mark = "OK  " if row.right else "MISS"
        calls = "?" if row.model_calls is None else row.model_calls
        print(
            f"{mark} {case.id:9} expected {sorted(case.expected)!s:28} got {sorted(row.used)!s:28} "
            f"{row.seconds:5.1f}s {calls} calls {row.stop_reason} route {row.route}"
        )
    summary = summarize(rows)
    right = summary.right
    print(f"\nRight tools: {right}/{summary.total} ({100 * right / summary.total:.0f}%)")
    print(f"Crashed runs (model calls unknown): {summary.errors}")
    if args.hybrid:
        print(f"Wrong direct routes: {len(wrong_routes(rows))} {wrong_routes(rows)}")
    print(f"Average seconds: {summary.average_seconds:.1f}")
    calls = "n/a" if summary.average_model_calls is None else f"{summary.average_model_calls:.1f}"
    print(f"Average model calls (finished runs only): {calls}")
    for kind in GROUPS:
        group = [row for row in rows if row.case.id.startswith(kind + "-")]
        print(f"  {kind:7} {sum(row.right for row in group)}/{len(group)}")
    print("\n" + json.dumps({"right": right, "total": len(rows)}))
    run = results(rows, summary, "hybrid" if args.hybrid else "agent")
    if args.save:
        args.save.parent.mkdir(parents=True, exist_ok=True)
        args.save.write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")
        print(f"Saved to {args.save}")
    if args.compare:
        saved = json.loads(args.compare.read_text(encoding="utf-8"))
        saved.setdefault("mode", "agent")  # the baseline was saved before modes existed
        print("\n" + "\n".join(comparison(saved, run)))


if __name__ == "__main__":
    main()
