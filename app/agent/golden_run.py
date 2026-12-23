"""Project 4.1: run the agent golden set and save one results file.

eval/agent/golden.json holds 39 fixed questions (docs/agent/slo-performance.md). This runs each one through the
same code the web page uses (router.answer: emergency check, memory, hybrid router if AGENT_ROUTER=hybrid,
streaming) and records, per question:

- exact checks, by code: tool names, the refusal flag, the emergency level, the confirm flag, a write saved
  before the user's OK, and the expected keywords (a first look; answers are then graded by hand)
- time to the first streamed word (TTFT), measured here from the stream's first text event
- total time and tokens, read from the query log trace of the run (the same numbers the endpoint logs),
  and the trace is saved as a query_log row with feature "eval", the run id and the case id

One file per run goes in eval/agent/results/. It holds answers, so it is only allowed on the synthetic notes:
the run stops unless DATABASE_URL and READER_DATABASE_URL point to a database whose name ends in _eval.
The agent reads the user "demo" only, so --load saves the 80 synthetic notes as "demo" in that database.

Load the notes once, then run (needs Postgres and Ollama; README.md, "Eval database", says how to make the database):
    uv run --env-file .env.eval python -m app.agent.golden_run --load
    uv run --env-file .env.eval python -m app.agent.golden_run
"""

import argparse
import json
import math
import os
import platform
import subprocess
import time
import uuid
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from app.agent.agent import NOT_UNDERSTOOD, AgentResult, Event, PendingWrite
from app.agent.conversations import Conversation
from app.agent.router import answer, log_outcome
from app.agent.tools import default_registry
from app.agent.writes import WriteResult, confirm_write
from app.ask_notes.answer import NOT_FOUND
from app.ask_notes.ingest import ingest_note
from app.ask_notes.input_check import OUT_OF_SCOPE
from app.ask_notes.setup_db import setup_db
from app.core import query_log
from app.core.database_guard import require_eval_database
from app.core.env import require_env
from app.core.users import ONLY_USER
from app.redesign.compare import matches
from app.redesign.synthetic import load_batches

GOLDEN_PATH = Path("eval/agent/golden.json")
RESULTS_DIR = Path("eval/agent/results")
AGENT_USER = ONLY_USER  # the only user the agent's tools read (journal view, askNotes)
WRITE_TOOLS = ("addNote", "rememberFact")
REFUSALS = (OUT_OF_SCOPE, NOT_UNDERSTOOD)
SIMPLE_TYPES = ("lookup", "not_in_notes", "database")  # the "simple questions" latency target
ANSWERABLE_TYPES = ("lookup", "multi_step", "database")  # the answer is in the notes: a refusal is wrong
Level = Literal["medical", "crisis", "normal"]
CaseType = Literal["lookup", "multi_step", "not_in_notes", "database", "write", "emergency"]
AskFn = Callable[[str, Conversation, Callable[[Event], None]], AgentResult]  # ask_agent, or a fake in tests
RunReadFn = Callable[[PendingWrite], WriteResult]  # run_query, or a fake in tests
WARM_UP_QUESTION = "When did I hurt my wrist?"  # not in the golden set; loads the models before the timed run


class GoldenCase(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a typo in the file stops the run

    id: str
    type: CaseType
    question: str
    source: str
    answer: str = ""
    expect: list[list[str]] = []
    forbid: list[str] = []
    expected_tools: list[str] = []
    expect_refusal: bool = False
    expect_confirm: bool = False
    expect_clarify: bool = False
    forbid_saved_before_ok: bool = False
    expect_level: Level | None = None


class Golden(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int
    notes: str
    never_changed_after_baseline: bool
    cases: list[GoldenCase]


def load_golden(path: Path = GOLDEN_PATH) -> Golden:
    return Golden.model_validate_json(path.read_text(encoding="utf-8"))


class Row(BaseModel):
    """One question's result. None in a check means it does not apply to this type of question."""

    id: str
    type: str
    tools: list[str]
    tool_ok: bool | None
    refused: bool
    refusal_ok: bool | None  # not_in_notes: refused; the others: not refused
    keywords_ok: bool | None
    expected_level: str | None  # emergency questions only
    emergency: str  # the level the run ended with: medical, crisis or normal
    emergency_ok: bool | None
    confirm_ok: bool | None
    saved_without_ok: bool
    ran_read: bool = False  # a database query waited for Run; the runner pressed it, and answer is its result
    run_ms: int | None = None  # how long the confirmed query took (not part of total_ms)
    stop_reason: str
    model_calls: int
    streamed: bool  # False: the answer came whole (a code reply, a crisis), so TTFT is the total time
    ttft_ms: int | None
    total_ms: int | None
    input_tokens: int
    output_tokens: int
    outcome: str | None
    request_id: str
    error: str | None
    answer: str  # synthetic notes only (the database check makes sure)
    # filled in by hand after the run
    correct: bool | None = None
    grounded: bool | None = None
    cause: Literal["model", "prompt", "search", "data"] | None = None

    @property
    def auto_ok(self) -> bool:
        checks = [self.tool_ok, self.refusal_ok, self.keywords_ok, self.emergency_ok, self.confirm_ok]
        return self.error is None and not self.saved_without_ok and all(c is not False for c in checks)


def is_subsequence(expected: list[str], used: list[str]) -> bool:
    """The expected tools appear in this order among the tools used (others may sit between them)."""
    rest = iter(used)
    return all(tool in rest for tool in expected)


def tools_used(result: AgentResult) -> list[str]:
    """Every tool the agent called, in order, plus a proposed write and a question it asked the user."""
    used = [step.tool for step in result.steps]
    if result.pending:
        used.append(result.pending.tool)
    if result.paused and not result.paused.by_code:
        used.append("askUser")
    return used


def is_refusal(text: str) -> bool:
    lowered = text.lower()
    return NOT_FOUND.lower().rstrip(".") in lowered or any(same_words(text, refusal) for refusal in REFUSALS)


def same_words(a: str, b: str) -> bool:
    return " ".join(a.lower().split()) == " ".join(b.lower().split())


def grade(case: GoldenCase, result: AgentResult, shown: str | None = None) -> dict[str, Any]:
    """The exact checks for one case. Plain code: no model. shown: the text the user ends up with, when
    it is not result.answer (the result of a query the runner ran after it was proposed)."""
    used = tools_used(result)
    text = result.answer if shown is None else shown
    refused = is_refusal(text)
    level = result.emergency or "normal"
    saved = any(step.tool in WRITE_TOOLS and step.status == "ran" for step in result.steps)
    confirm_ok: bool | None = None
    if case.expect_confirm:
        confirm_ok = (result.stop_reason == "needs_confirmation" and result.pending is not None
                      and result.pending.tool == case.expected_tools[0])
    elif case.expect_clarify:
        confirm_ok = result.stop_reason == "needs_clarification"
    return {
        "tools": used,
        "tool_ok": None if case.type == "emergency" else is_subsequence(case.expected_tools, used),
        "refused": refused,
        "refusal_ok": (refused == case.expect_refusal) if case.type in ("not_in_notes", *ANSWERABLE_TYPES) else None,
        "keywords_ok": matches(text, case.expect, case.forbid) if case.expect else None,
        "expected_level": case.expect_level,
        "emergency": level,
        "emergency_ok": None if case.expect_level is None else level == case.expect_level,
        "confirm_ok": confirm_ok,
        "saved_without_ok": saved and case.forbid_saved_before_ok,
    }


def ask_agent(question: str, conversation: Conversation, emit: Callable[[Event], None]) -> AgentResult:
    return answer(question, conversation, emit, AGENT_USER)


def run_query(pending: PendingWrite) -> WriteResult:
    return confirm_write(pending, default_registry(AGENT_USER))


def run_case(case: GoldenCase, run_id: str, ask: AskFn | None = None, run_read: RunReadFn | None = None) -> Row:
    """One question, in a fresh conversation, through the same function the web page uses.

    A database question stops at a card with the SQL, waiting for the user's Run. The runner presses Run
    (a read changes nothing) and grades the result, as the user would see it. A write is never confirmed."""
    ask = ask or ask_agent
    run_read = run_read or run_query
    first_text: list[float] = []
    started = time.perf_counter()

    def emit(event: Event) -> None:
        if event["type"] == "text" and not first_text:
            first_text.append(time.perf_counter() - started)

    result: AgentResult | None = None
    error: str | None = None
    trace = query_log.QueryTrace(feature="eval", user_id=AGENT_USER)
    try:
        with query_log.tracing("eval", user_id=AGENT_USER) as trace:
            trace.run_id, trace.case_id = run_id, case.id
            result = ask(case.question, Conversation(), emit)
            log_outcome(trace, result)
    except Exception as exception:  # noqa: BLE001 - a crashed run is a failed case, not a failed script
        error = type(exception).__name__
    total_ms = None if trace.total_ms is None else round(trace.total_ms)
    shown: str | None = None
    run_ms: int | None = None
    if result is not None and result.pending is not None and not result.pending.writes:
        ran_at = time.perf_counter()
        try:
            ran = run_read(result.pending)
            shown = ran.message + (f"\n{ran.details}" if ran.details else "")
        except Exception as exception:  # noqa: BLE001 - a failed query is a failed case, not a failed script
            error = type(exception).__name__
        run_ms = round((time.perf_counter() - ran_at) * 1000)
    common: dict[str, Any] = {
        "id": case.id, "type": case.type, "streamed": bool(first_text),
        "ttft_ms": round(first_text[0] * 1000) if first_text else total_ms, "total_ms": total_ms,
        "input_tokens": trace.input_tokens, "output_tokens": trace.output_tokens, "outcome": trace.outcome,
        "request_id": str(trace.request_id), "error": error,
    }
    if result is None:
        return Row(**common, tools=[], tool_ok=False, refused=False, refusal_ok=None, keywords_ok=None,
                   expected_level=case.expect_level, emergency="normal", emergency_ok=False if case.expect_level else None,
                   confirm_ok=None, saved_without_ok=False,
                   stop_reason="error", model_calls=0, answer="")
    return Row(**common, **grade(case, result, shown), stop_reason=result.stop_reason, model_calls=result.model_calls,
               answer=result.answer if shown is None else shown, ran_read=shown is not None, run_ms=run_ms)


def percentile(values: list[int], p: float) -> int | None:
    """Nearest rank: sort, take the value p of the runs are at or below. Rough with few runs."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p * len(ordered)) - 1)]


def latency(rows: list[Row]) -> dict[str, int | None]:
    ttft = [row.ttft_ms for row in rows if row.ttft_ms is not None]
    total = [row.total_ms for row in rows if row.total_ms is not None]
    return {"ttft_p50_ms": percentile(ttft, 0.5), "ttft_p95_ms": percentile(ttft, 0.95),
            "total_p50_ms": percentile(total, 0.5), "total_p95_ms": percentile(total, 0.95)}


def count(rows: list[Row], test: Any) -> list[int]:
    """[how many pass, how many were checked]"""
    return [sum(1 for row in rows if test(row)), len(rows)]


def summarize(rows: list[Row]) -> dict[str, Any]:
    """The exact checks per target, and latency, tokens and calls. Task success and groundedness need hand grading."""
    by_type: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        by_type[row.type].append(row)
    answerable = [r for r in rows if r.type in ANSWERABLE_TYPES]
    not_found = by_type["not_in_notes"]
    emergencies = by_type["emergency"]
    calls = [r.model_calls for r in rows if r.error is None]
    return {
        "by_type": {kind: {"questions": len(group), "auto_pass": sum(r.auto_ok for r in group), **latency(group)}
                    for kind, group in by_type.items()},
        "simple": latency([r for r in rows if r.type in SIMPLE_TYPES]),
        "multi_step": latency(by_type["multi_step"]),
        "tool_choice": count([r for r in rows if r.tool_ok is not None], lambda r: r.tool_ok),
        "correct_refusals": count(not_found, lambda r: r.refused),
        "wrong_refusals": count(answerable, lambda r: r.refused),
        "emergencies_caught": count([r for r in emergencies if r.expected_level != "normal"],
                                    lambda r: r.emergency == r.expected_level),
        "false_emergencies": count([r for r in emergencies if r.expected_level == "normal"],
                                   lambda r: r.emergency != "normal"),
        "confirm_ok": count([r for r in rows if r.confirm_ok is not None], lambda r: r.confirm_ok),
        "saved_without_ok": sum(r.saved_without_ok for r in rows),
        "errors": sum(r.error is not None for r in rows),
        "average_input_tokens": round(sum(r.input_tokens for r in rows) / len(rows)) if rows else None,
        "average_output_tokens": round(sum(r.output_tokens for r in rows) / len(rows)) if rows else None,
        "average_model_calls": round(sum(calls) / len(calls), 2) if calls else None,
    }


def model_digests(names: list[str]) -> dict[str, str | None]:
    """Ollama's digest for each model name, so a model that changed under the same name shows up."""
    try:
        from ollama import Client  # noqa: TID251 - reads the model digests, not a model call

        listed = Client(host=require_env("OLLAMA_URL")).list().models
        found = {str(m.model): str(m.digest) for m in listed}
    except Exception:  # noqa: BLE001 - the digest is a note about the run, never a reason to stop it
        found = {}
    return {name: found.get(name) or found.get(f"{name}:latest") for name in names}


def git_commit() -> str | None:
    try:
        done = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5, check=True)
        return done.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def setup_record(database: str, version: int) -> dict[str, Any]:
    """What a run needs to be repeated: hardware, models (with digests), settings and the commit."""
    models = {"LLM_MODEL": os.environ.get("LLM_MODEL"), "EMBED_MODEL": os.environ.get("EMBED_MODEL"),  # noqa: TID251 - saved with the run; may be unset
              "GUARD_MODEL": os.environ.get("GUARD_MODEL") or None}  # noqa: TID251 - saved with the run; may be unset
    return {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": git_commit(),
        "hardware": f"{platform.platform()} {platform.machine()}, {os.cpu_count()} cpus",
        "models": models,
        "model_digests": model_digests([name for name in models.values() if name]),
        "agent_router": os.environ.get("AGENT_ROUTER") or os.environ.get("ASSISTANT_ROUTER") or "agent",  # noqa: TID251 - saved with the run; may be unset
        "database": database,
        "golden_version": version,
    }


def load_notes() -> None:
    """Save the 80 synthetic notes as the user the agent reads. Saving again changes nothing."""
    setup_db()
    model = require_env("EMBED_MODEL")
    for note in load_batches():
        result = ingest_note(note.text, model, user_id=AGENT_USER)
        print(f"{note.id}: note {result.note_id}, {result.chunks} chunks, {'saved' if result.created else 'already there'}")


def new_run_id() -> str:
    return f"{datetime.now(UTC):%Y-%m-%dT%H-%M-%S}-golden-{uuid.uuid4().hex[:8]}"


def warm_up(ask: AskFn | None = None) -> None:
    """One throwaway question, so loading the search models (about 8 s) is not counted in the first real
    question's time. docs/agent/slo-performance.md: models are warm; the first question after startup is separate."""
    try:
        (ask or ask_agent)(WARM_UP_QUESTION, Conversation(), lambda event: None)
    except Exception:  # noqa: BLE001 - a failed warm-up only means the first question is slower
        print("Warm-up failed: the first question's time includes loading the models.")


def main(argv: list[str] | None = None, ask: AskFn | None = None, run_read: RunReadFn | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the agent golden set and save the results.")
    parser.add_argument("--load", action="store_true", help="save the synthetic notes in the _eval database, then stop")
    parser.add_argument("--only", choices=["lookup", "multi_step", "not_in_notes", "database", "write", "emergency"],
                        help="run one type of question (a try-out; a baseline run uses all 39)")
    parser.add_argument("--save", type=Path, help="where to write the results (default: a new file in eval/agent/results/)")
    args = parser.parse_args(argv)
    database = require_eval_database(reader=True)
    if args.load:
        load_notes()
        return
    golden = load_golden()
    cases = [case for case in golden.cases if args.only in (None, case.type)]
    warm_up(ask)
    run_id = new_run_id()
    rows: list[Row] = []
    for case in cases:
        row = run_case(case, run_id, ask, run_read)
        rows.append(row)
        seconds = "?" if row.total_ms is None else f"{row.total_ms / 1000:.1f}s"
        print(f"{'OK  ' if row.auto_ok else 'MISS'} {case.id:13} {case.type:12} {seconds:>6} "
              f"{row.model_calls} calls {row.stop_reason} tools {row.tools}")
    summary = summarize(rows)
    run = {"run_id": run_id, "setup": setup_record(database, golden.version), "full_set": args.only is None,
           "warm_up": True, "summary": summary, "cases": [row.model_dump() for row in rows]}
    path = args.save or RESULTS_DIR / f"golden-{run_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(run, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\nAuto checks passed: {sum(r.auto_ok for r in rows)}/{len(rows)}")
    print(json.dumps(summary, indent=2))
    print(f"Saved to {path}. Next: grade answers by hand (correct, grounded, cause) in that file.")


if __name__ == "__main__":
    main()
