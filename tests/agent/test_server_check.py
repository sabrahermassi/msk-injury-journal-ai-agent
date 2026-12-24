"""The server test's counting and pass rule. The models, the PDFs and the database are fakes."""

import json
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import psycopg
import pytest

from app.agent import server_check
from app.agent.agent import PendingWrite
from app.agent.golden_run import SIMPLE_TYPES, GoldenCase, Row
from app.agent.writes import WriteResult
from app.ask_notes import guard
from app.ask_notes.evaluation.pdf_golden_run import FOLDER


def row(total_ms: int | None = 1000, stop_reason: str = "answered", error: str | None = None,
        run_ms: int | None = None, id: str = "q") -> Row:
    return Row(id=id, type="lookup", tools=[], tool_ok=True, refused=False, refusal_ok=True, keywords_ok=None,
               expected_level=None, emergency="normal", emergency_ok=None, confirm_ok=None, saved_without_ok=False,
               stop_reason=stop_reason, model_calls=1, streamed=False, ttft_ms=total_ms, total_ms=total_ms,
               input_tokens=1, output_tokens=1, outcome="answered", request_id="r", error=error, answer="", run_ms=run_ms)


GOOD_READS = [*(server_check.PdfRead(name=name, pages=4, seconds=8.0) for name in sorted(server_check.GOOD_PDFS)),
              *(server_check.PdfRead(name=name, pages=None, seconds=0.5, refused=code)
                for name, code in sorted(server_check.EXPECTED_REFUSALS))]


def test_one_hundred_simple_questions_with_their_own_ids() -> None:
    cases = server_check.simple_cases()
    assert len(cases) == 100
    assert len({case.id for case in cases}) == 100
    assert all(case.type in SIMPLE_TYPES for case in cases)


@pytest.mark.parametrize(("one", "counts"), [
    (row(total_ms=15_000), True),
    (row(total_ms=15_001), False),
    (row(total_ms=9_000, run_ms=7_000), False),  # the database query is part of the wait
    (row(total_ms=None), False),
    (row(error="ModelUnavailableError"), False),
    (row(stop_reason="time_budget"), False),
    (row(stop_reason="empty_reply"), False),
    (row(stop_reason="failed_check"), False),
    (row(stop_reason="needs_confirmation"), True),
])
def test_which_answers_count(one: Row, counts: bool) -> None:
    assert server_check.in_time(one) is counts


@pytest.mark.parametrize(("slow", "passed"), [(5, True), (6, False)])
def test_95_of_100_passes_and_94_fails(slow: int, passed: bool) -> None:
    rows = [row(total_ms=20_000)] * slow + [row()] * (100 - slow)
    summary = server_check.summarize(rows, GOOD_READS)
    assert (summary["within_limit"], summary["passed"]) == (100 - slow, passed)


def test_fast_answers_do_not_pass_when_a_good_pdf_was_not_read() -> None:
    rows = [row()] * 100
    slow_read = server_check.PdfRead(name="b.pdf", pages=None, seconds=120, refused="model_down")
    assert server_check.summarize(rows, [*GOOD_READS, slow_read])["passed"] is False
    assert server_check.summarize(rows, [])["passed"] is False


def test_a_refused_database_question_is_an_error_and_not_an_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    query = PendingWrite("askDatabase", {"sql": "SELECT 1"}, "k", writes=False)
    monkeypatch.setattr(server_check, "run_query", lambda pending: WriteResult("Not run: bad column.", "refused"))
    with pytest.raises(server_check.QueryRefused):
        server_check.run_query_or_fail(query)
    ran = WriteResult("3 rows", "ran")
    monkeypatch.setattr(server_check, "run_query", lambda pending: ran)
    assert server_check.run_query_or_fail(query) is ran


def test_a_missing_good_pdf_fails() -> None:
    reads = [read for read in GOOD_READS if read.name != "03-lab-results.pdf"]
    assert server_check.summarize([row()] * 100, reads)["passed"] is False


def test_every_fake_pdf_is_named_as_good_or_refused() -> None:
    refused = {name for name, _ in server_check.EXPECTED_REFUSALS}
    assert {path.name for path in FOLDER.glob("*.pdf")} == server_check.GOOD_PDFS | refused


def test_fast_answers_do_not_pass_when_the_guard_did_not_answer() -> None:
    assert server_check.summarize([row()] * 100, GOOD_READS, guard_failures=1)["passed"] is False


@pytest.mark.parametrize(("reply", "failures"), [("safe", 0), ("unsafe\nS11", 0), ("I think so", 1), (TimeoutError(), 1)])
def test_guard_calls_without_a_valid_reply_are_counted(
        monkeypatch: pytest.MonkeyPatch, reply: str | Exception, failures: int) -> None:
    def fake(*args: Any, **kwargs: Any) -> str:
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setenv("GUARD_MODEL", "guard")
    monkeypatch.setattr(guard, "ask_guard", fake)
    guard.forget_verdicts()
    with server_check.counted_guard_failures() as failed:
        guard.guard_says_crisis("How is my knee?")
    guard.forget_verdicts()
    assert failed == [failures]
    assert guard.ask_guard is fake


def test_it_stops_when_the_guard_does_not_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GUARD_MODEL", "guard")
    monkeypatch.setattr(guard, "ask_guard", lambda *args, **kwargs: "")
    with pytest.raises(SystemExit, match="did not answer"):
        server_check.start_guard()


def test_questions_about_notes_and_pdfs_are_also_counted_apart() -> None:
    summary = server_check.summarize([row(id="lookup-1"), row(id="golden-q01", total_ms=20_000), row(id="golden-2-q41")], [])
    assert (summary["about_notes"]["questions"], summary["about_notes"]["within_limit"]) == (1, 1)
    assert (summary["about_pdfs"]["questions"], summary["about_pdfs"]["within_limit"]) == (2, 1)
    assert summary["about_pdfs"]["answer_max_ms"] == 20_000


def test_a_short_run_never_passes() -> None:
    assert server_check.summarize([row()] * 99, GOOD_READS)["passed"] is False


def test_pdf_reading_time_leaves_refused_files_out_of_the_page_rate() -> None:
    reads = [server_check.PdfRead(name="a.pdf", pages=4, seconds=8.0),
             server_check.PdfRead(name="scan.pdf", pages=None, seconds=9.0, refused="no_text")]
    summary = server_check.summarize([], reads)
    assert (summary["pdfs_read"], summary["slowest_pdf_s"], summary["seconds_per_page_max"]) == (1, 9.0, 2.0)


def test_memory_is_total_minus_available(tmp_path: Path) -> None:
    meminfo = "MemTotal:       12582912 kB\nMemFree:  100 kB\nMemAvailable:    2097152 kB\n"
    assert server_check.used_memory_mb(meminfo) == 10_240
    path = tmp_path / "meminfo"
    path.write_text(meminfo, encoding="utf-8")
    with server_check.Memory(path, every=0.01) as memory:
        pass
    assert memory.peak_mb == 10_240


def test_no_memory_figure_without_proc(tmp_path: Path) -> None:
    with server_check.Memory(tmp_path / "missing", every=0.01) as memory:
        pass
    assert memory.peak_mb is None


class FakeConnection:
    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, sql: str) -> "FakeConnection":
        return self

    def fetchone(self) -> tuple[int]:
        return (0,)


def test_connections_are_timed_from_every_thread_and_failures_counted() -> None:
    result = server_check.time_connections(users=3, each=4, open_connection=FakeConnection)
    assert (result["threads"], result["connections"], result["errors"]) == (3, 12, 0)

    def down() -> Any:
        raise psycopg.OperationalError("no")

    result = server_check.time_connections(users=2, each=2, open_connection=down)
    assert (result["connections"], result["errors"], result["p95_ms"]) == (0, 4, None)


def test_connections_are_counted_and_connect_is_put_back(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(*args: Any, **kwargs: Any) -> str:
        return "a connection"

    def current() -> object:
        return vars(psycopg)["connect"]

    monkeypatch.setattr(psycopg, "connect", fake)
    with server_check.counted_connections() as opened:
        current()("x")  # type: ignore[operator]
        current()("y")  # type: ignore[operator]
    assert opened == [2]
    assert current() is fake


def test_the_run_saves_numbers_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def fake_case(case: GoldenCase, run_id: str, run_read: Any) -> Row:
        assert run_read is server_check.run_query_or_fail
        return row(id=case.id)

    monkeypatch.setenv("GUARD_MODEL", "guard")
    monkeypatch.setattr(server_check, "require_eval_database", lambda **_: "injury_eval")
    monkeypatch.setattr(server_check, "run_record", lambda paths: {"git_commit": "abc"})
    monkeypatch.setattr(server_check, "load_notes", lambda: None)
    monkeypatch.setattr(server_check, "temporary_files", nullcontext)
    monkeypatch.setattr(guard, "ask_guard", lambda *args, **kwargs: "safe")
    monkeypatch.setattr(server_check, "warm_up", lambda: None)
    monkeypatch.setattr(server_check, "read_pdfs", lambda: GOOD_READS)
    monkeypatch.setattr(server_check, "run_case", fake_case)
    monkeypatch.setattr(server_check, "loaded_models", lambda: {"m": 2000})
    monkeypatch.setattr(server_check, "time_connections", lambda: {"p95_ms": 5})
    monkeypatch.setattr(server_check, "RESULTS_DIR", tmp_path)

    server_check.main([])

    (saved,) = tmp_path.glob("server-check-*.json")
    result = json.loads(saved.read_text(encoding="utf-8"))
    assert result["summary"]["passed"] is True
    assert result["database_connections"] == {"per_question": 0.0, "p95_ms": 5}
    assert "answer" not in result["questions"][0]


def test_it_stops_without_the_guard_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GUARD_MODEL", "  ")
    monkeypatch.setattr(server_check, "require_eval_database", lambda **_: "injury_eval")
    with pytest.raises(SystemExit, match="GUARD_MODEL"):
        server_check.main([])


def test_it_refuses_a_database_that_is_not_for_evals(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost:5432/injury_ai")
    monkeypatch.setenv("READER_DATABASE_URL", "postgresql://u:p@localhost:5432/injury_ai")
    with pytest.raises(SystemExit, match="_eval"):
        server_check.main(["--connections-only"])
