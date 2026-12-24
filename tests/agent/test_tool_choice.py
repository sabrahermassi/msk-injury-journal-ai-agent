"""The tool-choice test set is well formed, and the scoring is right. The real run needs Ollama."""

import json
from collections import Counter
from pathlib import Path

import pytest

from app.agent import tool_choice
from app.agent.agent import AgentResult, PausedRun, PendingWrite, ToolStep
from app.agent.hybrid import Decision, HybridResult
from app.agent.tool_choice import Case, Row, comparison, is_right, load_cases, results, run_case, summarize, tools_used
from app.agent.tools import ToolRegistry, default_registry


def test_forty_one_cases_with_unique_ids() -> None:
    cases = load_cases()
    assert len(cases) == 41
    assert len({case.id for case in cases}) == 41


def test_every_expected_tool_exists() -> None:
    names = set(default_registry("test-user").names())
    assert all(set(case.expected) <= names for case in load_cases())


def test_cases_need_none_one_or_several_tools() -> None:
    kinds = Counter(case.id.split("-")[0] for case in load_cases())
    assert kinds == {"none": 5, "calc": 6, "search": 7, "ask": 7, "multi": 5, "write": 4, "db": 4, "clarify": 3}
    assert all(len(case.expected) >= 2 for case in load_cases() if case.id.startswith("multi-"))
    assert all(case.expected == [] for case in load_cases() if case.id.startswith("none-"))


def step(tool: str) -> ToolStep:
    return ToolStep(tool=tool, arguments={}, result="", status="ran", seconds=0.0)


def test_right_means_exactly_the_expected_set_of_tools() -> None:
    case = Case(id="multi-x", question="q", expected=["searchNotes", "askNotes"])
    result = AgentResult(answer="", stop_reason="answered", model_calls=3, steps=[step("askNotes"), step("searchNotes"), step("askNotes")])
    assert tools_used(result) == {"searchNotes", "askNotes"}
    assert is_right(case, tools_used(result))  # order and repeats do not matter
    assert not is_right(case, {"searchNotes"})  # one missing
    assert not is_right(case, {"searchNotes", "askNotes", "calculator"})  # one extra
    assert is_right(Case(id="none-x", question="hi", expected=[]), set())


@pytest.mark.parametrize("stop_reason", ["max_steps", "time_budget", "empty_reply"])
def test_the_right_tool_without_an_answer_is_a_miss(stop_reason: str) -> None:
    """search-3 used searchNotes, never fixed its arguments and stopped at max_steps."""
    case = Case(id="search-x", question="q", expected=["searchNotes"])
    assert is_right(case, {"searchNotes"}, "answered")
    assert not is_right(case, {"searchNotes"}, stop_reason)


def test_run_case_counts_a_run_that_gave_up_as_a_miss(monkeypatch: pytest.MonkeyPatch) -> None:
    def gave_up(question: str, registry: ToolRegistry) -> AgentResult:
        return AgentResult(answer="", stop_reason="max_steps", model_calls=6, steps=[step("searchNotes")] * 6)

    monkeypatch.setattr(tool_choice, "run_agent", gave_up)
    row = run_case(Case(id="search-x", question="q", expected=["searchNotes"]))
    assert (row.right, row.stop_reason) == (False, "max_steps")


def fake_agent(question: str, registry: ToolRegistry) -> AgentResult:
    """Uses searchNotes for questions about notes, crashes on 'crash', otherwise no tool."""
    if question == "crash":
        raise ValueError("bad arguments")
    steps = [step("searchNotes")] if "notes" in question else []
    return AgentResult(answer="ok", stop_reason="answered", model_calls=len(steps) + 1, steps=steps)


def test_run_case_records_a_finished_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tool_choice, "run_agent", fake_agent)
    row = run_case(Case(id="search-x", question="show my notes", expected=["searchNotes"]))
    assert (row.right, row.used, row.model_calls, row.stop_reason) == (True, {"searchNotes"}, 2, "answered")


def test_a_crashed_run_is_a_miss_with_unknown_model_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tool_choice, "run_agent", fake_agent)
    row = run_case(Case(id="calc-x", question="crash", expected=["calculator"]))
    assert row.right is False
    assert row.used == {"error: ValueError"}
    assert row.model_calls is None  # unknown, not 0
    assert row.stop_reason == "error"


def test_summary_leaves_crashed_runs_out_of_the_model_call_average() -> None:
    case = Case(id="x", question="q", expected=[])
    rows = [
        Row(case, set(), True, 1.0, 1, "answered"),
        Row(case, set(), True, 3.0, 3, "answered"),
        Row(case, {"error: ValueError"}, False, 2.0, None, "error"),
    ]
    summary = summarize(rows)
    assert (summary.right, summary.total, summary.errors) == (2, 3, 1)
    assert summary.average_seconds == 2.0
    assert summary.average_model_calls == 2.0  # (1 + 3) / 2, not (1 + 3 + 0) / 3


def test_main_prints_the_totals(eval_database: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    cases = [
        Case(id="search-1", question="show my notes", expected=["searchNotes"]),
        Case(id="none-1", question="hi", expected=[]),
        Case(id="calc-1", question="crash", expected=["calculator"]),
    ]
    monkeypatch.setattr(tool_choice, "run_agent", fake_agent)
    monkeypatch.setattr(tool_choice, "load_cases", lambda: cases)
    tool_choice.main([])
    out = capsys.readouterr().out
    assert "Right tools: 2/3 (67%)" in out
    assert "Crashed runs (model calls unknown): 1" in out
    assert "Average model calls (finished runs only): 1.5" in out
    assert "MISS calc-1" in out and "? calls error" in out


def test_save_writes_ids_tools_and_numbers_only(eval_database: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cases = [
        Case(id="search-1", question="show my knee notes", expected=["searchNotes"]),
        Case(id="none-1", question="hi", expected=[]),
    ]
    monkeypatch.setattr(tool_choice, "run_agent", fake_agent)
    monkeypatch.setattr(tool_choice, "load_cases", lambda: cases)
    monkeypatch.setenv("LLM_MODEL", "qwen2.5:3b")
    saved = tmp_path / "results" / "baseline.json"
    tool_choice.main(["--save", str(saved)])

    data = json.loads(saved.read_text(encoding="utf-8"))
    assert (data["model"], data["right"], data["total"], data["right_percent"]) == ("qwen2.5:3b", 2, 2, 100.0)
    assert data["groups"] == {"none": [1, 1], "search": [1, 1]}
    assert [case["id"] for case in data["cases"]] == ["search-1", "none-1"]
    assert "knee" not in saved.read_text(encoding="utf-8")  # no question text


def test_a_proposed_write_counts_as_a_used_tool() -> None:
    pending = PendingWrite("rememberFact", {"fact": "I am right-handed."}, "k")
    result = AgentResult("I can remember this.", "needs_confirmation", 1, pending=pending)
    case = Case(id="write-1", question="Remember that I am right-handed.", expected=["rememberFact"])
    assert tools_used(result) == {"rememberFact"}
    assert is_right(case, tools_used(result), result.stop_reason)
    assert not is_right(Case(id="write-3", question="What is my name?", expected=[]), tools_used(result), "needs_confirmation")


def test_a_clarifying_question_counts_as_ask_user() -> None:
    result = AgentResult("Which injury do you mean?", "needs_clarification", 1, paused=PausedRun("How bad?", [], 1))
    case = Case(id="clarify-1", question="How bad was it?", expected=["askUser"])
    assert tools_used(result) == {"askUser"}
    assert is_right(case, tools_used(result), result.stop_reason)


def test_a_question_our_code_asked_is_not_counted_as_the_models_choice() -> None:
    refused = ToolStep("addNote", {"text": "I hurt my ankle."}, "addNote was not run", "error", 0.0)
    by_code = AgentResult("What should the note say?", "needs_clarification", 1, [refused],
                          paused=PausedRun("Save a note.", [], 1, by_code=True))
    by_model = AgentResult("Which injury?", "needs_clarification", 1, paused=PausedRun("How bad?", [], 1))
    assert tools_used(by_code) == {"addNote"}
    assert tools_used(by_model) == {"askUser"}


# ---------- the hybrid mode and the comparison ----------

def test_hybrid_mode_records_the_route(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_hybrid(question: str, router: None, registry: ToolRegistry) -> HybridResult:
        result = AgentResult("Found 1 notes", "answered", 0, [step("searchNotes")])
        return HybridResult(result, Decision("searchNotes", "searchNotes 0.9"))

    monkeypatch.setattr(tool_choice, "run_hybrid", fake_hybrid)
    monkeypatch.setattr(tool_choice, "run_agent", lambda question, registry: pytest.fail("the router answered"))
    row = run_case(Case(id="search-x", question="show my notes", expected=["searchNotes"]), hybrid=True)
    assert (row.right, row.model_calls, row.route) == (True, 0, "searchNotes")
    saved = results([row], summarize([row]), "hybrid")
    assert (saved["mode"], saved["direct_routes"]) == ("hybrid", 1)


def test_a_route_whose_tool_failed_is_the_agents_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    fallback = HybridResult(AgentResult("4 notes", "answered", 2, [step("askDatabase")]), Decision("searchNotes", "searchNotes 0.9"),
                            notes=["searchNotes failed, sent to the agent"])
    monkeypatch.setattr(tool_choice, "run_hybrid", lambda question, router, registry: fallback)
    row = run_case(Case(id="db-x", question="how many notes?", expected=["askDatabase"]), hybrid=True)
    assert (row.right, row.route, tool_choice.wrong_routes([row])) == (True, "agent", [])


def test_a_wrong_route_is_a_direct_answer_by_another_tool_than_the_expected_one() -> None:
    def row(name: str, expected: list[str], route: str) -> tool_choice.Row:
        return tool_choice.Row(Case(id=name, question="?", expected=expected), set(), False, 1.0, 0, "answered", route)

    rows = [row("search-1", ["searchNotes"], "searchNotes"), row("ask-1", ["askNotes"], "searchNotes"),
            row("multi-1", ["askNotes", "searchNotes"], "askNotes"), row("db-1", ["askDatabase"], "agent")]
    assert tool_choice.wrong_routes(rows) == ["ask-1", "multi-1"]
    assert tool_choice.results(rows, tool_choice.summarize(rows), "hybrid")["wrong_routes"] == ["ask-1", "multi-1"]


def test_comparison_shows_both_runs_and_the_cases_that_changed() -> None:
    saved = {"mode": "agent", "right_percent": 78.0, "average_seconds": 2.62, "average_model_calls": 1.98,
             "cases": [{"id": "search-1", "right": True}, {"id": "multi-1", "right": False}]}
    now = {"mode": "hybrid", "right_percent": 80.5, "average_seconds": 1.5, "average_model_calls": 1.2,
           "direct_routes": 12,
           "cases": [{"id": "search-1", "right": False, "route": "searchNotes"},
                     {"id": "multi-1", "right": True, "route": "agent"}]}
    lines = comparison(saved, now)
    assert "agent" in lines[0] and "hybrid" in lines[0]
    assert any(line.startswith("average model calls") and "1.98" in line and "1.2" in line for line in lines)
    assert any("direct routes" in line and "n/a" in line and "12" in line for line in lines)
    assert "  search-1   now MISSED (route searchNotes)" in lines
    assert "  multi-1    now right (route agent)" in lines
