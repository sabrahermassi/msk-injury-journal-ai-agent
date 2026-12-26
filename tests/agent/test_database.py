"""askDatabase. The checks without a database, then the read-only user against a real Postgres.

The database tests read counts and ids only, never note text, and never write anything.
"""

import os
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from app.ask_notes.setup_db import check_admin_only_functions, setup_db, setup_reader
from app.agent import database
from app.agent.tools import AskDatabaseArgs, ask_database_tool
from app.agent.database import (
    QueryResult,
    UnsafeQueryError,
    check_plan,
    check_query,
    clean,
    format_result,
    plain_answer,
    run_query,
    safe_reason,
    NO_VALUE,
    NOTHING_FOUND,
    without_useless_order,
)
from app.core.db import connect

USER = "test-user"  # has no notes


# ---------- without a database ----------

@pytest.mark.parametrize("sql", [
    "", "  ;  ", "DELETE FROM journal", "UPDATE journal SET severity = 1", "DROP TABLE notes",
    "SELECT 1; DROP TABLE notes", "SELECT 1 -- hidden", "SELECT /* x */ 1", "INSERT INTO notes VALUES (1)",
    "EXPLAIN SELECT 1", "COPY notes TO '/tmp/x'",
])
def test_clean_refuses_anything_but_one_select(sql: str) -> None:
    with pytest.raises(UnsafeQueryError):
        clean(sql)


def test_clean_keeps_a_select_and_drops_one_trailing_semicolon() -> None:
    assert clean("  SELECT count(*) FROM journal; ") == "SELECT count(*) FROM journal"
    assert clean("with k as (select 1) select * from k") == "with k as (select 1) select * from k"


def plan(*nodes: dict[str, Any]) -> dict[str, Any]:
    return {"Node Type": "Limit", "Plans": list(nodes)}


def test_the_plan_may_read_only_the_notes_table() -> None:
    check_plan(plan({"Node Type": "Seq Scan", "Relation Name": "notes"}))
    with pytest.raises(UnsafeQueryError, match="only the journal table"):
        check_plan(plan({"Node Type": "Seq Scan", "Relation Name": "notes"},
                        {"Node Type": "Seq Scan", "Relation Name": "memory_facts"}))
    with pytest.raises(UnsafeQueryError, match="only reading"):
        check_plan(plan({"Node Type": "ModifyTable", "Plans": [{"Node Type": "Seq Scan", "Relation Name": "notes"}]}))


def test_the_result_shows_the_sql_and_the_rows() -> None:
    result = QueryResult("SELECT body_part, count(*) FROM journal GROUP BY 1", ["body_part", "count"],
                         [("knee", 23), (None, 2)], more=False)
    assert format_result(result) == (
        "SQL: SELECT body_part, count(*) FROM journal GROUP BY 1\n2 rows:\nbody_part | count\nknee | 23\nnull | 2"
    )


def test_no_rows_lists_the_known_body_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(database, "known_body_parts", lambda user_id: ["ankle", "knee"])
    text = format_result(QueryResult("SELECT count(*) FROM journal WHERE body_part = 'knees'", ["id"], [], False), hint_for=USER)
    assert text.endswith("No rows.\nThe body_part values in the notes are: ankle, knee.")


def test_a_long_cell_is_cut() -> None:
    text = format_result(QueryResult("SELECT text FROM journal", ["text"], [("x" * 500,)], False))
    assert "x" * 200 + "..." in text and "x" * 201 not in text


def test_a_data_error_gives_a_fixed_reason_never_the_value() -> None:
    error = psycopg.errors.InvalidTextRepresentation('invalid input syntax for type integer: "my knee note"')
    assert safe_reason(error) == "a value could not be converted (type error)"
    assert safe_reason(psycopg.errors.InsufficientPrivilege("permission denied for table notes")) == (
        "not allowed: only the journal table can be read")
    assert safe_reason(psycopg.errors.QueryCanceled("canceling statement")) == "the query took too long"


# ---------- the read-only user, against a real Postgres ----------

needs_db = pytest.mark.skipif(
    not (os.environ.get("DATABASE_URL") and os.environ.get("READER_DATABASE_URL")),
    reason="needs DATABASE_URL and READER_DATABASE_URL (use --env-file .env.test, see README.md)",
)


@pytest.fixture
def notes_count() -> Iterator[int]:
    """Sets up the view and the reader; afterwards checks no note was changed or deleted."""
    setup_db()
    with connect(with_vectors=False) as conn:
        before = conn.execute("SELECT count(*), coalesce(sum(severity), 0) FROM notes").fetchone()
    assert before is not None
    yield int(before[0])
    with connect(with_vectors=False) as conn:
        assert conn.execute("SELECT count(*), coalesce(sum(severity), 0) FROM notes").fetchone() == before


@needs_db
def test_a_count_runs_and_returns_the_sql_with_the_rows(notes_count: int) -> None:
    result = run_query("SELECT count(*) AS n FROM journal", USER)
    assert result.columns == ["n"] and len(result.rows) == 1 and result.rows[0][0].isdigit()  # values come as text


@needs_db
def test_at_most_100_rows_come_back(notes_count: int) -> None:
    result = run_query("SELECT generate_series(1, 500) AS n", USER)
    assert len(result.rows) == 100 and result.more


@needs_db
@pytest.mark.parametrize("sql", [
    "SELECT * FROM notes",  # the table itself: only the view is granted
    "SELECT * FROM chunks",
    "SELECT * FROM memory_facts",
    "SELECT * FROM write_requests",
    "SELECT rolname FROM pg_roles",  # the system catalog: not in the plan's allowed tables
    "SELECT (SELECT count(*) FROM memory_facts) AS n FROM journal",
    "WITH gone AS (DELETE FROM notes RETURNING id) SELECT count(*) FROM gone",
    "SELECT set_config('role', 'injury', false)",  # become the owner: the reader is not a member
    "SELECT set_config('app.user_id', 'someone-else', true)",  # read as another user
    "SELECT nonexistent_column FROM journal",
])
def test_the_reader_refuses_everything_else(sql: str, notes_count: int) -> None:
    with pytest.raises(UnsafeQueryError):
        run_query(sql, USER)


@needs_db
def test_a_slow_query_is_stopped(notes_count: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(database, "STATEMENT_TIMEOUT_MS", 200)
    with pytest.raises(UnsafeQueryError, match="refused"):
        run_query("SELECT pg_sleep(3)", USER)


@needs_db
def test_even_without_our_checks_the_reader_cannot_write(notes_count: int) -> None:
    """Layer 4 on its own: the read-only user, straight to Postgres, with none of our code in between."""
    for statement in ("DELETE FROM journal", "UPDATE notes SET severity = 1", "CREATE TABLE stolen (x int)"):
        with database.connect_reader() as conn, pytest.raises(psycopg.Error):
            conn.execute(statement)


@needs_db
@pytest.mark.parametrize("right", ["SELECT", "INSERT", "UPDATE", "DELETE"])
def test_the_reader_has_no_right_on_the_migration_record(notes_count: int, right: str) -> None:
    with database.connect_reader() as conn:
        assert conn.execute("SELECT has_table_privilege('schema_migrations', %s)", (right,)).fetchone() == (False,)


@needs_db
def test_a_cast_error_does_not_echo_the_value(notes_count: int) -> None:
    """Reviewer's P1: SELECT text::int FROM journal would quote a note in Postgres's error message."""
    with pytest.raises(UnsafeQueryError) as refused:
        run_query("SELECT 'secret note text'::int AS n", USER)
    assert "secret" not in str(refused.value)
    assert str(refused.value) == "the database refused the query: a value could not be converted (type error)"


@needs_db
def test_a_typo_keeps_its_message_so_the_model_can_fix_it(notes_count: int) -> None:
    with pytest.raises(UnsafeQueryError, match='unknown column: column "bodypart" does not exist'):
        run_query("SELECT bodypart FROM journal", USER)


@needs_db
def test_huge_values_are_cut_by_postgres_before_they_are_sent(notes_count: int) -> None:
    result = run_query("SELECT repeat('x', 1000000) AS big FROM generate_series(1, 100)", USER)
    assert len(result.rows) == 100 and all(len(row[0]) == 201 for row in result.rows)


@needs_db
def test_columns_need_their_own_names(notes_count: int) -> None:
    with pytest.raises(UnsafeQueryError, match="its own name"):
        run_query("SELECT 1, 2", USER)


@needs_db
def test_setup_refuses_a_reader_that_inherits_access(notes_count: int) -> None:
    """A role the reader belongs to can read memory_facts: setup must stop, not report success.
    All in one transaction that is rolled back, so the database is left as it was."""
    with connect(with_vectors=False, admin=True) as conn:  # making a role is an admin job
        try:
            conn.execute("CREATE ROLE leaky_test_role NOLOGIN")
            conn.execute("GRANT SELECT ON memory_facts TO leaky_test_role")
            reader = conninfo_to_dict(os.environ["READER_DATABASE_URL"])["user"]
            conn.execute(sql.SQL("GRANT leaky_test_role TO {}").format(sql.Identifier(str(reader))))
            with pytest.raises(ValueError, match="can still reach memory_facts"):
                setup_reader(conn)
        finally:
            conn.rollback()


@pytest.mark.parametrize(("sql", "expected"), [
    ("SELECT severity FROM journal ORDER BY severity DESC LIMIT 1",
     "SELECT severity FROM journal ORDER BY severity DESC NULLS LAST LIMIT 1"),
    ("SELECT body_part, max(severity) AS m FROM journal GROUP BY body_part ORDER BY m desc",
     "SELECT body_part, max(severity) AS m FROM journal GROUP BY body_part ORDER BY m DESC NULLS LAST"),
    ("SELECT id FROM journal ORDER BY severity DESC NULLS FIRST", "SELECT id FROM journal ORDER BY severity DESC NULLS FIRST"),
    ("SELECT id FROM journal WHERE text ILIKE '%desc%' ORDER BY id DESC",
     "SELECT id FROM journal WHERE text ILIKE '%desc%' ORDER BY id DESC NULLS LAST"),  # a literal stays as is
    ("SELECT id FROM journal WHERE cause = 'it''s DESC' ORDER BY id", "SELECT id FROM journal WHERE cause = 'it''s DESC' ORDER BY id"),
])
def test_empty_values_sort_last(sql: str, expected: str) -> None:
    from app.agent.database import nulls_last

    assert nulls_last(sql) == expected


# ---------- what the page shows after Run ----------

@pytest.mark.parametrize(("result", "expected"), [
    (QueryResult("SELECT count(*) FROM journal WHERE body_part ILIKE '%knee%'", ["count"], [(4,)], False),
     "4 notes about knee."),
    (QueryResult("SELECT count(*) FROM journal", ["count"], [(1,)], False), "1 note."),
    # run_query returns every cell as text: this once showed "Count: 3"
    (QueryResult("SELECT COUNT(*) FROM journal WHERE body_part ILIKE '%ankle%'", ["count"], [("3",)], False),
     "3 notes about ankle."),
    (QueryResult("SELECT count(*) FROM journal", ["count"], [("1",)], False), "1 note."),
    (QueryResult("SELECT note_date FROM journal WHERE injury ILIKE '%seizure%' LIMIT 1", ["note_date"], [], False),
     "No notes about seizure."),
    (QueryResult("SELECT note_date FROM journal WHERE severity > 9", ["note_date"], [], False),
     NOTHING_FOUND),
    (QueryResult("SELECT max(note_date) AS last_date FROM journal", ["last_date"], [("2026-04-02",)], False),
     "Last date: 2026-04-02"),
    (QueryResult("SELECT body_part, severity FROM journal", ["body_part", "severity"], [("knee", 8), (None, None)],
                 False), "2 results:\n- knee · 8\n- unknown · unknown"),
])
def test_after_run_the_user_gets_a_plain_answer(result: QueryResult, expected: str) -> None:
    assert plain_answer(result) == expected


def test_the_user_never_sees_the_body_part_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    """"When did I last have a seizure?" showed "No rows." and every body part in the notes."""
    monkeypatch.setattr(database, "known_body_parts", lambda user_id: pytest.fail("the hint was looked up"))
    text = format_result(QueryResult("SELECT count(*) FROM journal", ["count"], [], False))
    assert text == "SQL: SELECT count(*) FROM journal\nNo rows."


@pytest.mark.parametrize(("sql", "rows", "expected"), [
    # a NOT or another condition means the query didn't simply look for the word
    ("SELECT note_date FROM journal WHERE body_part NOT ILIKE '%knee%' LIMIT 1", [], NOTHING_FOUND),
    ("SELECT note_date FROM journal WHERE body_part ILIKE '%knee%' AND severity > 8", [], NOTHING_FOUND),
    ("SELECT count(*) FROM journal WHERE body_part ILIKE '%knee%' AND severity > 5", [("2",)], "2 notes match."),
    ("SELECT note_date FROM journal WHERE injury ILIKE '%seizure%' OR cause ILIKE '%seizure%'", [],
     "No notes about seizure."),
    ("SELECT count(*) FROM journal WHERE (body_part ILIKE '%ankle%') OR (body_part ILIKE '%foot%')", [("5",)],
     "5 notes about ankle or foot."),
    ("SELECT count(*) FROM journal WHERE id IN (SELECT id FROM journal WHERE body_part ILIKE '%knee%')", [("1",)],
     "1 note matches."),
])
def test_a_topic_is_named_only_when_the_query_just_looks_for_it(sql: str, rows: list[tuple[str]], expected: str) -> None:
    assert plain_answer(QueryResult(sql, ["x"], rows, False)) == expected


@needs_db
@pytest.mark.parametrize("function", [
    "set_config(text, text, boolean)", "pg_terminate_backend(integer, bigint)", "pg_cancel_backend(integer)",
    "pg_try_advisory_lock(bigint)", "pg_advisory_lock_shared(integer, integer)", "pg_advisory_xact_lock(bigint)",
])
@pytest.mark.parametrize("to_everyone", [True, False])
def test_setup_refuses_anyone_but_the_admin_who_can_run_an_admin_function(notes_count: int, function: str, to_everyone: bool) -> None:
    """In one transaction that is rolled back, so the database is left as it was."""
    reader = str(conninfo_to_dict(os.environ["READER_DATABASE_URL"])["user"])
    who = sql.SQL("PUBLIC") if to_everyone else sql.Identifier(reader)
    with connect(with_vectors=False, admin=True) as conn:
        try:
            check_admin_only_functions(conn)
            conn.execute(sql.SQL("GRANT EXECUTE ON FUNCTION pg_catalog.{} TO {}").format(sql.SQL(function), who))
            with pytest.raises(ValueError, match=f"{reader}.* can run {function.partition('(')[0]}"):
                check_admin_only_functions(conn)
        finally:
            conn.rollback()


@needs_db
def test_the_check_refuses_a_query_that_could_never_run(notes_count: int) -> None:
    with pytest.raises(UnsafeQueryError, match="GROUP BY"):
        check_query("SELECT body_part, MAX(note_date) FROM journal", USER)
    check_query("SELECT MAX(note_date) FROM journal ORDER BY note_date DESC LIMIT 1", USER)


@needs_db
def test_the_real_tool_checks_a_query_before_asking(notes_count: int) -> None:
    tool = ask_database_tool(USER)
    assert tool.check_first is not None
    with pytest.raises(UnsafeQueryError):
        tool.check_first(AskDatabaseArgs(sql="SELECT body_part, max(note_date) FROM journal"))


@pytest.mark.parametrize("sql, expected", [
    ("SELECT MAX(note_date) FROM journal WHERE body_part ILIKE '%knee%' ORDER BY note_date DESC LIMIT 1",
     "SELECT MAX(note_date) FROM journal WHERE body_part ILIKE '%knee%' LIMIT 1"),
    ("SELECT count(*) AS n FROM journal ORDER BY id, note_date", "SELECT count(*) AS n FROM journal"),
    ("SELECT note_date FROM journal ORDER BY note_date", "SELECT note_date FROM journal ORDER BY note_date"),
    ("SELECT max(severity) - 5 FROM journal ORDER BY severity DESC LIMIT 1", "SELECT max(severity) - 5 FROM journal LIMIT 1"),
    ("SELECT count(*) FROM journal GROUP BY body_part ORDER BY body_part",
     "SELECT count(*) FROM journal GROUP BY body_part ORDER BY body_part"),
    ("SELECT max(severity) FROM journal WHERE text = 'order by date'",
     "SELECT max(severity) FROM journal WHERE text = 'order by date'"),
    ("SELECT count(*) AS n FROM journal ORDER BY n LIMIT 1 OFFSET 1",
     "SELECT count(*) AS n FROM journal ORDER BY n LIMIT 1 OFFSET 1"),
    ("SELECT count(*) AS n FROM journal ORDER BY n OFFSET 1", "SELECT count(*) AS n FROM journal ORDER BY n OFFSET 1"),
    ("SELECT count(*) AS n FROM journal ORDER BY n FETCH FIRST 1 ROW ONLY",
     "SELECT count(*) AS n FROM journal ORDER BY n FETCH FIRST 1 ROW ONLY"),
])
def test_an_order_by_that_does_nothing_is_dropped(sql: str, expected: str) -> None:
    assert without_useless_order(sql) == expected


@needs_db
def test_the_check_gives_back_the_query_that_will_run(notes_count: int) -> None:
    checked = ask_database_tool(USER).check_first
    assert checked is not None
    args = checked(AskDatabaseArgs(sql="SELECT max(note_date) FROM journal ORDER BY note_date;"))
    assert isinstance(args, AskDatabaseArgs) and args.sql == "SELECT max(note_date) FROM journal"


@pytest.mark.parametrize(("value", "said"), [(None, NO_VALUE), ("3.8571428571428571", "Average: 3.9"), ("3.0000000000000000", "Average: 3")])
def test_an_average_is_rounded_and_no_value_is_never_unknown(value: str | None, said: str) -> None:
    assert plain_answer(QueryResult("SELECT avg(severity) FROM journal", ["avg"], [(value,)], False)) == said
