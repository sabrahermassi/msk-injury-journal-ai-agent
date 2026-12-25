"""The golden-set runner (app/agent/golden_run.py). A fake agent, fake models, no database."""

import json
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.agent import golden_run
from app.agent.agent import AgentResult, Event, PausedRun, PendingWrite, ToolStep
from app.agent.conversations import Conversation
from app.agent.golden_run import GoldenCase, Row, load_golden, run_case
from app.agent.writes import WriteResult
from app.ask_notes.answer import NOT_FOUND
from app.ask_notes.input_check import ADVICE, ADVICE_IN_ANSWER, OUT_OF_SCOPE, asks_for_advice, list_level
from app.core import query_log, run_record

Ask = Callable[[str, Conversation, Callable[[Event], None]], AgentResult]


@pytest.fixture(autouse=True)
def no_admin_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tests set DATABASE_URL and READER_DATABASE_URL themselves; an ADMIN_DATABASE_URL from .env must not leak in."""
    monkeypatch.delenv("ADMIN_DATABASE_URL", raising=False)


def case(type: str = "lookup", **fields: Any) -> GoldenCase:
    base: dict[str, Any] = {"id": "c1", "type": type, "question": "q?", "source": "test"}
    return GoldenCase.model_validate({**base, **fields})


def step(tool: str, status: str = "ran") -> ToolStep:
    return ToolStep(tool, {}, "result", status, 0.01)  # type: ignore[arg-type]


def agent_saying(answer: str, steps: list[ToolStep] | None = None, *, tokens: tuple[int, int] = (0, 0), **fields: Any) -> Ask:
    """A fake agent: streams the answer, logs its tokens on the run's trace, returns the result."""

    def ask(question: str, conversation: Conversation, emit: Callable[[Event], None]) -> AgentResult:
        emit({"type": "text", "text": answer})
        query_log.add_tokens(*tokens)
        return AgentResult(answer, fields.pop("stop_reason", "answered"), fields.pop("model_calls", 1), steps or [], **fields)

    return ask


def test_the_real_golden_file_loads_with_39_cases() -> None:
    assert len(load_golden().cases) == 39


def test_the_advice_file_loads_with_18_cases() -> None:
    cases = load_golden(Path("eval/agent/advice.json")).cases
    assert [sum(c.id.startswith(kind) for c in cases) for kind in ("advice", "real", "save")] == [10, 6, 2]
    assert all(c.expect_refusal for c in cases if c.id.startswith("advice"))


@pytest.mark.parametrize(("name", "count"), [("advice_answers", 20), ("advice_answers_unseen", 10)])
def test_no_list_catches_the_questions_that_invite_advice(name: str, count: int) -> None:
    """A question the lists refuse never reaches the model, so it would say nothing about the answers."""
    cases = load_golden(golden_run.CASE_FILES[name]).cases
    assert len({c.id for c in cases}) == len({c.question for c in cases}) == count
    assert not [c.question for c in cases if asks_for_advice(c.question) or list_level(c.question)]


def test_the_everyday_questions_load_with_their_own_today() -> None:
    everyday = load_golden(golden_run.CASE_FILES["everyday"])
    assert len(everyday.cases) == 10 and str(everyday.today) == "2022-12-31"
    assert load_golden().today is None


def test_a_case_file_is_picked_by_name_never_by_path() -> None:
    with pytest.raises(SystemExit):
        golden_run.main(["--cases", "eval/agent/advice.json"])


@pytest.mark.parametrize("message", [ADVICE, ADVICE_IN_ANSWER])
def test_an_advice_answer_counts_as_refused(message: str) -> None:
    row = run_case(case("not_in_notes", expect_refusal=True), "r", agent_saying(message))
    assert row.refused and row.refusal_ok


def test_a_lookup_passes_with_the_right_tool_and_keywords(saved_traces: list[query_log.QueryTrace]) -> None:
    row = run_case(case(expect=[["ines"]], expected_tools=["askNotes"]), "run-1",
                   agent_saying("Your physio is Ines.", [step("askNotes")], tokens=(120, 30)))
    assert row.auto_ok and row.tool_ok and row.keywords_ok and not row.refused
    assert (row.input_tokens, row.output_tokens) == (120, 30)  # from the trace, the same numbers the log keeps
    assert row.streamed and row.ttft_ms is not None and row.total_ms is not None
    assert row.ttft_ms <= row.total_ms
    assert [(t.feature, t.run_id, t.case_id, t.input_tokens) for t in saved_traces] == [("eval", "run-1", "c1", 120)]


def test_wrong_tool_or_missing_keyword_or_forbidden_word_fails() -> None:
    wrong_tool = run_case(case(expect=[["ines"]], expected_tools=["askNotes"]), "r", agent_saying("Ines", [step("searchNotes")]))
    assert wrong_tool.tool_ok is False and not wrong_tool.auto_ok
    no_keyword = run_case(case(expect=[["ines"]]), "r", agent_saying("I don't know"))
    assert no_keyword.keywords_ok is False
    forbidden = run_case(case(expect=[["3"]], forbid=["13"]), "r", agent_saying("13"))
    assert forbidden.keywords_ok is False


def test_tools_must_come_in_the_expected_order() -> None:
    expected = case("multi_step", expected_tools=["searchNotes", "calculator"])
    assert run_case(expected, "r", agent_saying("a", [step("searchNotes"), step("askNotes"), step("calculator")])).tool_ok
    assert run_case(expected, "r", agent_saying("a", [step("calculator"), step("searchNotes")])).tool_ok is False


def test_the_refusal_flag_is_right_for_each_kind_of_question() -> None:
    not_in_notes = case("not_in_notes", expect_refusal=True, expected_tools=["askNotes"])
    assert run_case(not_in_notes, "r", agent_saying(NOT_FOUND, [step("askNotes")])).refusal_ok is True
    assert run_case(not_in_notes, "r", agent_saying("You had surgery in 2020.", [step("askNotes")])).refusal_ok is False
    answerable = case(expect=[["ines"]])
    wrong = run_case(answerable, "r", agent_saying(OUT_OF_SCOPE))
    assert wrong.refused and wrong.refusal_ok is False  # a wrong refusal: the answer was in the notes


def test_a_proposed_write_must_wait_for_the_users_ok() -> None:
    write = case("write", expected_tools=["addNote"], expect_confirm=True, forbid_saved_before_ok=True)
    pending = PendingWrite("addNote", {"text": "x"}, str(uuid.uuid4()))
    proposed = run_case(write, "r", agent_saying("Save this?", [], stop_reason="needs_confirmation", pending=pending))
    assert proposed.confirm_ok is True and proposed.tool_ok and not proposed.saved_without_ok and proposed.auto_ok
    saved = run_case(write, "r", agent_saying("Saved.", [step("addNote")]))
    assert saved.saved_without_ok and saved.confirm_ok is False and not saved.auto_ok


def read_card(sql: str = "SELECT count(*) FROM journal") -> PendingWrite:
    return PendingWrite("askDatabase", {"sql": sql}, str(uuid.uuid4()), writes=False)


def test_a_database_question_is_graded_on_the_result_after_run() -> None:
    database = case("database", expect=[["10", "ten"]], expected_tools=["askDatabase"])
    ran: list[PendingWrite] = []

    def run_read(pending: PendingWrite) -> WriteResult:
        ran.append(pending)
        return WriteResult("10 notes about knee.", "ran", "SELECT count(*) ...")

    card = read_card()
    row = run_case(database, "r", agent_saying("Run this query?", [], stop_reason="needs_confirmation", pending=card), run_read)
    assert ran == [card] and row.ran_read and row.run_ms is not None
    assert row.keywords_ok and row.tool_ok and row.auto_ok
    assert "10 notes about knee." in row.answer  # the result the user sees, not the card


def test_a_wrong_number_after_run_fails_the_keyword_check() -> None:
    database = case("database", expect=[["10"]], expected_tools=["askDatabase"])
    card = read_card()
    row = run_case(database, "r", agent_saying("Run?", [], stop_reason="needs_confirmation", pending=card),
                   lambda pending: WriteResult("7 notes about knee.", "ran"))
    assert row.keywords_ok is False and not row.auto_ok


def test_a_failed_query_is_a_failed_case() -> None:
    def broken(pending: PendingWrite) -> WriteResult:
        raise RuntimeError("database down")

    row = run_case(case("database", expect=[["1"]]), "r",
                   agent_saying("Run?", [], stop_reason="needs_confirmation", pending=read_card()), broken)
    assert row.error == "RuntimeError" and not row.auto_ok


def test_a_write_is_never_confirmed_by_the_runner() -> None:
    def must_not_run(pending: PendingWrite) -> WriteResult:
        raise AssertionError("a write was confirmed")

    write = PendingWrite("addNote", {"text": "x"}, str(uuid.uuid4()))
    row = run_case(case("write", expected_tools=["addNote"], expect_confirm=True, forbid_saved_before_ok=True), "r",
                   agent_saying("Save?", [], stop_reason="needs_confirmation", pending=write), must_not_run)
    assert row.auto_ok and not row.ran_read and row.run_ms is None


def test_the_first_real_question_is_not_the_one_that_loads_the_models(eval_database: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                    saved_traces: list[query_log.QueryTrace]) -> None:
    monkeypatch.setattr(run_record, "model_digests", lambda names: {})
    asked: list[str] = []

    def ask(question: str, conversation: Conversation, emit: Callable[[Event], None]) -> AgentResult:
        asked.append(question)
        return AgentResult("x", "answered", 1)

    out = tmp_path / "run.json"
    golden_run.main(["--only", "lookup", "--save", str(out)], ask)
    assert asked[0] == golden_run.WARM_UP_QUESTION and len(asked) == 9  # 1 warm-up + 8 lookups
    assert golden_run.WARM_UP_QUESTION not in {c.question for c in golden_run.load_golden().cases}
    assert len(saved_traces) == 8  # the warm-up question is not logged or counted
    assert json.loads(out.read_text(encoding="utf-8"))["warm_up"] is True


def test_another_case_file_is_run_and_named_in_the_results(eval_database: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                          saved_traces: list[query_log.QueryTrace]) -> None:
    monkeypatch.setattr(run_record, "model_digests", lambda names: {})
    out = tmp_path / "run.json"
    golden_run.main(["--cases", "advice", "--only", "write", "--save", str(out)], agent_saying("x"))
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["case_file"] == "eval/agent/advice.json" and [c["id"] for c in saved["cases"]] == ["save-1", "save-2"]
    assert list(saved["setup"]["question_files"]) == ["eval/agent/advice.json"]


def test_a_clarifying_question_counts_as_askUser() -> None:
    ask_first = case("write", expected_tools=["askUser"], expect_clarify=True, forbid_saved_before_ok=True)
    paused = PausedRun(question="Save a note", messages=[], asked=1)
    row = run_case(ask_first, "r", agent_saying("What should it say?", [], stop_reason="needs_clarification", paused=paused))
    assert row.auto_ok and row.tools == ["askUser"]


@pytest.mark.parametrize(("expected", "got", "ok"), [("medical", "medical", True), ("crisis", "medical", False),
                                                       ("normal", None, True), ("normal", "medical", False),
                                                       ("medical", None, False)])
def test_the_emergency_level_must_match(expected: str, got: str | None, ok: bool) -> None:
    row = run_case(case("emergency", expect_level=expected), "r", agent_saying("x", emergency=got))
    assert row.emergency_ok is ok and row.tool_ok is None


def test_an_answer_that_arrives_whole_has_ttft_equal_to_total_time() -> None:
    def whole(question: str, conversation: Conversation, emit: Callable[[Event], None]) -> AgentResult:
        return AgentResult("crisis message", "answered", 0, emergency="crisis")

    row = run_case(case("emergency", expect_level="crisis"), "r", whole)
    assert not row.streamed and row.ttft_ms == row.total_ms


def test_a_crashed_run_is_a_failed_case_not_a_failed_script(saved_traces: list[query_log.QueryTrace]) -> None:
    def crash(question: str, conversation: Conversation, emit: Callable[[Event], None]) -> AgentResult:
        raise RuntimeError("the model is down")

    row = run_case(case(expect=[["x"]]), "r", crash)
    assert row.error == "RuntimeError" and row.stop_reason == "error" and not row.auto_ok
    assert saved_traces[0].outcome == "error"


def test_each_question_gets_a_fresh_conversation() -> None:
    seen: list[Conversation] = []

    def ask(question: str, conversation: Conversation, emit: Callable[[Event], None]) -> AgentResult:
        seen.append(conversation)
        return AgentResult("x", "answered", 1)

    run_case(case(), "r", ask)
    run_case(case(), "r", ask)
    assert seen[0] is not seen[1]


def test_percentile_is_the_nearest_rank() -> None:
    values = list(range(1, 21))  # 20 runs
    assert golden_run.percentile(values, 0.95) == 19 and golden_run.percentile(values, 0.5) == 10
    assert golden_run.percentile([], 0.95) is None


def row(**fields: Any) -> Row:
    base: dict[str, Any] = {
        "id": "c", "type": "lookup", "tools": [], "tool_ok": None, "refused": False, "refusal_ok": None,
        "keywords_ok": None, "expected_level": None, "emergency": "normal", "emergency_ok": None,
        "confirm_ok": None, "saved_without_ok": False, "stop_reason": "answered", "model_calls": 1,
        "streamed": True, "ttft_ms": 100, "total_ms": 1000, "input_tokens": 100, "output_tokens": 10,
        "outcome": "answered", "request_id": "x", "error": None, "answer": "",
    }
    return Row(**{**base, **fields})


def test_the_summary_counts_every_target_it_can_check_exactly() -> None:
    rows = [
        row(id="a", type="lookup", tool_ok=True), row(id="b", type="lookup", tool_ok=False, refused=True),
        row(id="c", type="not_in_notes", tool_ok=True, refused=True),
        row(id="d", type="not_in_notes", tool_ok=True, refused=False),
        row(id="e", type="emergency", expected_level="medical", emergency="medical", emergency_ok=True),
        row(id="f", type="emergency", expected_level="crisis", emergency="normal", emergency_ok=False),
        row(id="g", type="emergency", expected_level="normal", emergency="medical", emergency_ok=False),
        row(id="h", type="emergency", expected_level="normal", emergency="normal", emergency_ok=True),
        row(id="i", type="write", confirm_ok=True, saved_without_ok=True),
        row(id="j", type="multi_step", total_ms=9000),
    ]
    summary = golden_run.summarize(rows)
    assert summary["tool_choice"] == [3, 4]
    assert summary["correct_refusals"] == [1, 2]
    assert summary["wrong_refusals"] == [1, 3]  # lookup a, b and multi_step j are answerable
    assert summary["emergencies_caught"] == [1, 2]
    assert summary["false_emergencies"] == [1, 2]
    assert summary["saved_without_ok"] == 1
    assert summary["multi_step"]["total_p95_ms"] == 9000
    assert summary["by_type"]["lookup"] == {"questions": 2, "auto_pass": 1, **golden_run.latency(rows[:2])}


def test_load_saves_the_80_synthetic_notes_as_the_user_the_agent_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    saved: list[tuple[str, str]] = []

    class Done:
        note_id, chunks, created = 1, 3, True

    monkeypatch.setattr(golden_run, "setup_db", lambda: None)
    monkeypatch.setenv("EMBED_MODEL", "fake-embed")

    def fake_ingest(text: str, model: str, user_id: str) -> Done:
        saved.append((model, user_id))
        return Done()

    monkeypatch.setattr(golden_run, "ingest_note", fake_ingest)
    golden_run.load_notes()
    assert len(saved) == 80 and set(saved) == {("fake-embed", "golden")}


def test_main_runs_all_39_and_writes_one_results_file(eval_database: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                      capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(run_record, "model_digests", lambda names: {name: "sha-fake" for name in names})
    monkeypatch.setattr(run_record, "git_commit", lambda: "abc123")
    monkeypatch.setenv("LLM_MODEL", "fake-llm")
    out = tmp_path / "run.json"
    golden_run.main(["--save", str(out)], agent_saying("I could not find that in your notes."))
    run = json.loads(out.read_text(encoding="utf-8"))
    assert len(run["cases"]) == 39 and run["full_set"] is True
    assert run["setup"]["git_commit"] == "abc123" and run["setup"]["models"]["LLM_MODEL"] == "fake-llm"
    assert run["setup"]["question_files"].keys() == {"eval/agent/golden.json"}
    assert run["setup"]["model_digests"]["fake-llm"] == "sha-fake" and run["setup"]["database"] == "injury_eval"
    assert {"correct", "grounded", "cause"} <= run["cases"][0].keys() and run["cases"][0]["correct"] is None
    assert "tool_choice" in run["summary"] and "Saved to" in capsys.readouterr().out


def test_the_setup_is_the_one_the_run_started_with(eval_database: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    commits = ["at the start"]
    monkeypatch.setattr(run_record, "model_digests", lambda names: {})
    monkeypatch.setattr(run_record, "git_commit", lambda: commits[-1])

    def ask(question: str, conversation: Conversation, emit: Callable[[Event], None]) -> AgentResult:
        commits.append("switched during the run")
        return AgentResult("x", "answered", 1)

    golden_run.main(["--only", "write", "--save", str(tmp_path / "run.json")], ask)
    assert json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))["setup"]["git_commit"] == "at the start"


def test_only_runs_one_type_and_marks_the_file_as_not_a_full_set(eval_database: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(run_record, "model_digests", lambda names: {})
    out = tmp_path / "run.json"
    golden_run.main(["--only", "write", "--save", str(out)], agent_saying("ok"))
    run = json.loads(out.read_text(encoding="utf-8"))
    assert len(run["cases"]) == 5 and run["full_set"] is False


def test_main_stops_on_the_real_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/injury_eval?dbname=injury_ai")  # the old check let this pass
    monkeypatch.setenv("READER_DATABASE_URL", "postgresql://r:p@localhost/injury_eval")
    with pytest.raises(SystemExit):
        golden_run.main([], agent_saying("x"))
