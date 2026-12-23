import os
import uuid
from datetime import date
from typing import Self

import psycopg
import pytest

from app.agent.database import UnsafeQueryError
from app.ask_notes.retrieve import RetrievedChunk
from app.redesign import compare
from app.redesign.compare import (
    GoldenCase,
    Outcome,
    cag_context,
    context_size,
    load_golden,
    matches,
    only_journal,
    report,
    run_cag,
    run_case,
    run_sql,
    strip_fences,
)


@pytest.mark.parametrize(
    ("answer", "expect", "ok"),
    [
        ("You hurt your lower back 3 times.", [["3", "three"]], True),
        ("Three times.", [["3", "three"]], True),
        ("It was 13 times.", [["3"]], False),  # whole words only
        ("On April 3, 2022.", [["april", "-04-"], ["3", "03"]], True),
        ("On 2022-04-03.", [["april", "-04-"], ["3", "03"]], True),
        ("In April.", [["april"], ["3"]], False),  # every group must match
        ("A volar plate sprain.", [["volar plate"]], True),
        ("Time: 1:52:40", [["1:52"]], True),
    ],
)
def test_matches(answer: str, expect: list[list[str]], ok: bool) -> None:
    assert matches(answer, expect) is ok


def test_forbidden_words_make_an_answer_wrong() -> None:
    answer = "You saw Dr. Okafor three times for the Achilles and once for a finger."
    assert matches(answer, [["3", "three"]])
    assert not matches(answer, [["3", "three"]], ["and once", "four"])


def test_every_right_answer_scores_as_right() -> None:
    for case in load_golden():
        assert matches(case.answer, case.expect, case.forbid), case.id


def test_the_golden_set_is_well_formed() -> None:
    cases = load_golden()
    assert len(cases) >= 60
    assert len({c.id for c in cases}) == len(cases)
    for case in cases:
        assert all(group and all(word.strip() for word in group) for group in case.expect), case.id


def test_context_size_fits_the_prompt() -> None:
    assert context_size(100) == 4_096
    assert context_size(7_000) == 8_192
    assert context_size(100_000) == 32_768


def test_strip_fences() -> None:
    assert strip_fences("```sql\nSELECT 1\n```") == "SELECT 1"
    assert strip_fences("SELECT 1") == "SELECT 1"


@pytest.mark.parametrize(
    "query",
    ["SELECT text FROM notes", "SELECT * FROM public.journal", "SELECT * FROM pg_user", "SELECT * FROM chunks"],
)
def test_only_journal_refuses_other_tables(query: str) -> None:
    with pytest.raises(UnsafeQueryError):
        only_journal(query)


def test_only_journal_ignores_words_in_quotes() -> None:
    query = "SELECT count(*) FROM journal WHERE text ILIKE '%notes%'"
    assert only_journal(query) == query


def test_cag_sends_every_note_in_order() -> None:
    sent: list[list[dict[str, str]]] = []

    def fake_call(messages: list[dict[str, str]]) -> str:
        sent.append(messages)
        return "Twice."

    outcome = run_cag("How many?", ["first note", "second note"], fake_call)
    system = sent[0][0]["content"]
    assert system.index("Note 1:\nfirst note") < system.index("Note 2:\nsecond note")
    assert sent[0][1] == {"role": "user", "content": "How many?"}
    assert (outcome.answer, outcome.calls) == ("Twice.", 1)
    assert outcome.context_tokens > 0
    assert cag_context(["a"]) == "Note 1:\na"


def test_sql_retries_once_then_answers_from_the_rows() -> None:
    replies = iter(["SELECT broken", "```sql\nSELECT count(*) AS n FROM journal\n```", "You wrote 40 notes."])
    sent: list[list[dict[str, str]]] = []

    def fake_call(messages: list[dict[str, str]]) -> str:
        sent.append(list(messages))
        return next(replies)

    def fake_select(query: str) -> tuple[list[str], list[tuple[object, ...]]]:
        if "broken" in query:
            raise UnsafeQueryError("bad")
        return ["n"], [(40,)]

    outcome = run_sql("How many notes?", fake_call, fake_select)
    assert outcome.answer == "You wrote 40 notes."
    assert outcome.calls == 3
    assert outcome.sql == ["SELECT broken", "SELECT count(*) AS n FROM journal"]
    assert outcome.error is None
    assert "40" in sent[2][0]["content"]


def test_sql_gives_up_after_two_failures() -> None:
    def fake_select(query: str) -> tuple[list[str], list[tuple[object, ...]]]:
        raise UnsafeQueryError("bad")

    outcome = run_sql("How many?", lambda messages: "SELECT x", fake_select)
    assert (outcome.calls, outcome.error) == (2, "UnsafeQueryError")


def test_a_crash_is_a_wrong_answer_and_the_report_adds_up() -> None:
    case = GoldenCase(id="q1", kind="count", question="How many?", answer="3", expect=[["3"]])

    def crash(question: str, outcome: Outcome) -> Outcome:
        raise RuntimeError("model down")

    bad = run_case(case, "rag", crash)
    good = run_case(case, "cag", lambda q, o: Outcome(answer="3 times", calls=1, context_tokens=500))
    assert (bad.correct, bad.error) == (False, "RuntimeError")
    assert good.correct
    lines = report([bad, good])
    assert lines[0].startswith("rag: 0 of 1 right (0%)")
    assert lines[2].startswith("cag: 1 of 1 right (100%)")
    assert "about 500 tokens sent per question" in lines[2]


@pytest.mark.parametrize(("argv", "user"), [([], "synthetic"), (["--user", "synthetic-truth"], "synthetic-truth")])
def test_main_reads_the_chosen_users_notes(eval_database: None, monkeypatch: pytest.MonkeyPatch, argv: list[str], user: str) -> None:
    asked: list[str] = []

    def no_notes(user_id: str = "synthetic") -> list[str]:
        asked.append(user_id)
        return []

    monkeypatch.setattr(compare, "all_notes", no_notes)
    monkeypatch.setattr("sys.argv", ["compare", *argv])
    with pytest.raises(SystemExit):
        compare.main()
    assert asked == [user]


def test_the_sql_prompt_has_no_example_values() -> None:
    assert "right knee" not in compare.WRITE_SQL
    assert "'%ankle%'" not in compare.WRITE_SQL


def test_ollama_call_uses_the_chosen_model(monkeypatch: pytest.MonkeyPatch) -> None:
    used: list[dict[str, object]] = []

    class FakeMessage:
        content = "ok"

    class FakeResponse:
        message = FakeMessage()

    class FakeClient:
        def __init__(self, host: str, timeout: float) -> None:
            pass

        def chat(self, **kwargs: object) -> FakeResponse:
            used.append(kwargs)
            return FakeResponse()

    monkeypatch.setattr(compare, "Client", FakeClient)
    monkeypatch.setenv("OLLAMA_URL", "http://fake")
    monkeypatch.setenv("LLM_MODEL", "qwen2.5:3b")
    assert compare.ollama_call([{"role": "user", "content": "hi"}], "qwen2.5:7b") == "ok"
    assert compare.ollama_call([{"role": "user", "content": "hi"}]) == "ok"
    assert [u["model"] for u in used] == ["qwen2.5:7b", "qwen2.5:3b"]


def test_ollama_call_caps_the_reply_and_the_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    class FakeMessage:
        content = "ok"

    class FakeResponse:
        message = FakeMessage()

    class FakeClient:
        def __init__(self, host: str, timeout: float) -> None:
            seen["timeout"] = timeout

        def chat(self, **kwargs: object) -> FakeResponse:
            seen["options"] = kwargs["options"]
            return FakeResponse()

    monkeypatch.setattr(compare, "Client", FakeClient)
    monkeypatch.setenv("OLLAMA_URL", "http://fake")
    monkeypatch.setenv("LLM_MODEL", "qwen2.5:3b")
    compare.ollama_call([{"role": "user", "content": "hi"}])
    assert seen["options"]["num_predict"] == compare.MAX_REPLY_TOKENS  # type: ignore[index]
    assert seen["timeout"] == compare.TIMEOUT_SECONDS


def test_a_timed_out_call_counts_as_wrong_and_the_run_goes_on() -> None:
    case = compare.GoldenCase(id="q99", kind="count", question="How many?", answer="3", expect=[["3"]])

    def stuck(question: str, outcome: compare.Outcome) -> compare.Outcome:
        raise TimeoutError

    result = compare.run_case(case, "sql", stuck)
    assert not result.correct
    assert result.error == "TimeoutError"


def test_injuries_split_one_body_part_by_the_gap_between_notes() -> None:
    rows = [(date(2021, 4, 10), "lower back", 7), (date(2021, 4, 25), "lower back", 1),
            (date(2022, 3, 19), "lower back", 4), (date(2021, 4, 12), "right wrist", None),
            (None, "lower back", 5), (date(2021, 5, 1), None, 2)]
    found = compare.injuries(rows)
    assert [(i.body_part, len(i.pains)) for i in found] == [("lower back", 2), ("right wrist", 1), ("lower back", 1)]


def test_summary_counts_and_averages_in_code() -> None:
    rows = [(date(2021, 4, 10), "lower back", 7), (date(2021, 4, 12), "lower back", 6),
            (date(2021, 4, 17), "lower back", 3), (date(2021, 4, 25), "lower back", 1),
            (date(2022, 3, 19), "lower back", 4), (date(2022, 3, 20), None, None), (None, None, None)]
    summary = compare.build_summary(rows)
    assert "1. lower back, 2021-04-10 to 2021-04-25, 4 notes, worst 7, average 4.25." in summary
    assert "2. lower back, 2022-03-19 to 2022-03-19, 1 note, worst 4, average 4." in summary
    assert "Notes per year: 2021: 4, 2022: 2" in summary
    assert "Notes per month: 2021-04: 4, 2022-03: 2" in summary
    assert "Average pain in 2021, over the 4 notes that give one: 4.25" in summary
    assert "Notes without a date: 1" in summary


def test_summary_strategy_sends_the_summary_and_every_note() -> None:
    sent: list[list[dict[str, str]]] = []

    def call(messages: list[dict[str, str]]) -> str:
        sent.append(messages)
        return "3 times"

    outcome = compare.run_summary("How many times?", ["first note", "second note"], "1. lower back", call)
    system = sent[0][0]["content"]
    assert outcome.answer == "3 times"
    assert outcome.calls == 1
    assert system.index("1. lower back") < system.index("Note 1:\nfirst note") < system.index("Note 2:\nsecond note")


def passage(number: int) -> RetrievedChunk:
    return RetrievedChunk(chunk_id=number, note_id=number, position=0, start=0, end=1, text=f"passage {number}",
                          score=0.01, body_part=None, severity=None, note_date=None)


def test_rag_best_sends_the_top_5_with_no_cutoff() -> None:
    sent: list[str] = []
    asked: list[int] = []

    class FakeSearch:
        def search(self, question: str, top_k: int) -> list[RetrievedChunk]:
            asked.append(top_k)
            return [passage(n) for n in range(1, top_k + 1)]

    def call(messages: list[dict[str, str]]) -> str:
        sent.append(messages[0]["content"])
        return "ok"

    outcome = compare.run_rag_best("Where?", call, FakeSearch())
    assert asked == [compare.TOP_K]
    assert outcome.answer == "ok"
    assert "passage 1" in sent[0] and f"passage {compare.TOP_K}" in sent[0]  # low scores still go in


def test_rag_best_with_nothing_found_makes_no_model_call() -> None:
    class EmptySearch:
        def search(self, question: str, top_k: int) -> list[RetrievedChunk]:
            return []

    def call(messages: list[dict[str, str]]) -> str:
        raise AssertionError("no call expected")

    assert compare.run_rag_best("Where?", call, EmptySearch()).answer == "I could not find that in your notes."


@pytest.mark.parametrize(("reply", "route"), [
    ("read_all", "cag"), ("Read all.", "cag"), ("search", "rag-best"), ("I am not sure", "rag-best"),
])
def test_pick_route(reply: str, route: str) -> None:
    assert compare.pick_route(reply) == route


class OnePassage:
    def search(self, question: str, top_k: int) -> list[RetrievedChunk]:
        return [passage(1)]


def test_combo_routes_to_cag_and_counts_both_calls() -> None:
    replies = iter(["read_all", "Ines said rest."])
    sent: list[str] = []

    def call(messages: list[dict[str, str]]) -> str:
        sent.append(messages[0]["content"])
        return next(replies)

    outcome = compare.run_combo("What did Ines say?", call, OnePassage(), ["note one"])
    assert (outcome.route, outcome.calls, outcome.answer) == ("cag", 2, "Ines said rest.")
    assert "Note 1:\nnote one" in sent[1]


def test_combo_routes_to_search() -> None:
    replies = iter(["search", "Twice."])

    def call(messages: list[dict[str, str]]) -> str:
        return next(replies)

    outcome = compare.run_combo("How many times?", call, OnePassage(), ["note one"])
    assert (outcome.route, outcome.calls, outcome.answer) == ("rag-best", 2, "Twice.")


def test_report_counts_the_routes() -> None:
    def result(route: str) -> compare.CaseResult:
        return compare.CaseResult("q01", "count", "combo", True, 1.0, 2, 10, "a", None, [], route)

    lines = compare.report([result("cag"), result("rag-best"), result("rag-best")])
    assert lines[-1] == "  routes: cag 1, rag-best 2"


@pytest.mark.parametrize(("answer", "ok"), [
    ("It was on September 19, 2021.", True),
    ("It was on September 19th, 2021.", True),
    ("It was on September 1st, 2021.", False),
    ("It was on September 119, 2021.", False),
])
def test_ordinal_dates_match_without_loosening_numbers(answer: str, ok: bool) -> None:
    assert compare.matches(answer, [["September 19"], ["2021"]]) is ok


def test_a_failed_answer_keeps_the_sql_calls_and_tokens() -> None:
    case = compare.GoldenCase(id="q1", kind="count", question="How many?", answer="3", expect=[["3"]])
    replies = iter(["SELECT count(*) FROM journal"])

    def call(messages: list[dict[str, str]]) -> str:
        reply = next(replies, None)
        if reply is None:
            raise TimeoutError  # the answer call times out
        return reply

    def run(question: str, outcome: compare.Outcome) -> compare.Outcome:
        return compare.run_sql(question, call, lambda query: (["count"], [(3,)]), outcome)

    result = compare.run_case(case, "sql", run)
    assert (result.correct, result.error, result.calls) == (False, "TimeoutError", 1)
    assert result.context_tokens > 0 and result.sql == ["SELECT count(*) FROM journal"]


def test_a_failed_combo_answer_keeps_the_routing_call() -> None:
    case = compare.GoldenCase(id="q1", kind="advice", question="What helped?", answer="ice", expect=[["ice"]])

    def call(messages: list[dict[str, str]]) -> str:
        if messages[0]["content"] == compare.ROUTE:
            return "read_all"
        raise TimeoutError

    def run(question: str, outcome: compare.Outcome) -> compare.Outcome:
        return compare.run_combo(question, call, OnePassage(), ["note"], outcome)

    result = compare.run_case(case, "combo", run)
    assert (result.error, result.calls, result.route) == ("TimeoutError", 1, "cag")


class FakeCursor:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.description = [type("Column", (), {"name": "text"})()]

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


class FakeConn:
    """Records every statement and its parameters; returns the given rows."""

    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.sent: list[tuple[str, object]] = []
        self.read_only = False

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def execute(self, query: object, params: object = None) -> FakeCursor:
        text = query if isinstance(query, str) else query.as_string(None)  # type: ignore[attr-defined]
        self.sent.append((text, params))
        return FakeCursor(self.rows)

    def commit(self) -> None:
        self.sent.append(("COMMIT", None))

    def transaction(self, force_rollback: bool = False) -> "FakeConn":
        assert force_rollback  # nothing the eval does may stay in the database
        return self


def test_all_notes_and_summary_rows_read_only_the_chosen_user(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = FakeConn([("a note",)])
    monkeypatch.setattr(compare, "connect", lambda **kwargs: conn)
    assert compare.all_notes("synthetic-truth") == ["a note"]
    conn.rows = [(date(2021, 4, 10), "lower back", 7)]
    assert compare.summary_rows("synthetic-truth") == [(date(2021, 4, 10), "lower back", 7)]
    assert [params for _, params in conn.sent] == [("synthetic-truth",), ("synthetic-truth",)]
    assert all("WHERE user_id = %s" in sql for sql, _ in conn.sent)


def test_run_rag_keeps_chunks_above_the_cutoff_and_asks_for_top_k(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[object, ...]] = []
    strong, weak = passage(1).model_copy(update={"score": 0.9}), passage(2).model_copy(update={"score": 0.3})

    def fake_retrieve(*args: object, user_id: str) -> list[RetrievedChunk]:
        asked.append((*args, user_id))
        return [strong, weak]

    sent: list[str] = []

    def call(messages: list[dict[str, str]]) -> str:
        sent.append(messages[0]["content"])
        return "ok"

    monkeypatch.setattr(compare, "retrieve", fake_retrieve)
    monkeypatch.setenv("EMBED_MODEL", "nomic-embed-text")
    assert compare.run_rag("Where?", call, "synthetic-truth").answer == "ok"
    assert asked == [("Where?", "nomic-embed-text", None, compare.TOP_K, "synthetic-truth")]
    assert "passage 1" in sent[0] and "passage 2" not in sent[0]


def test_run_select_copies_one_user_and_switches_role_before_the_model_sql(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = FakeConn([("a note",)])
    monkeypatch.setattr(compare, "connect", lambda **kwargs: conn)
    columns, rows = compare.run_select("SELECT text FROM journal", "synthetic-truth")
    assert (columns, rows) == (["text"], [("a note",)])
    statements = [sql for sql, _ in conn.sent]
    copy = next(i for i, sql in enumerate(statements) if sql.startswith("CREATE TEMP TABLE journal"))
    role = statements.index('SET LOCAL ROLE "redesign_eval"')
    model = next(i for i, sql in enumerate(statements) if "SELECT text FROM journal" in sql)
    assert conn.sent[copy][1] == ("synthetic-truth",)
    assert copy < role < model


@pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)")
def test_run_select_cannot_read_other_users_however_notes_is_spelled() -> None:
    from app.ask_notes.setup_db import setup_db
    from app.core.db import connect

    setup_db()
    mine, other = f"test-{uuid.uuid4()}", f"test-{uuid.uuid4()}"
    with connect(with_vectors=False) as conn:
        for user, text in ((mine, "mine"), (other, "not mine")):
            conn.execute("INSERT INTO notes (user_id, content_hash, text) VALUES (%s, %s, %s)", (user, str(uuid.uuid4()), text))
    try:
        assert compare.run_select("SELECT text FROM journal", mine)[1] == [("mine",)]
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            compare.run_select('SELECT text FROM U&"not\\0065s"', mine)
    finally:
        with connect(with_vectors=False) as conn:
            conn.execute("DELETE FROM notes WHERE user_id = ANY(%s)", ([mine, other],))
