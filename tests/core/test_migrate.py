"""The numbered migrations. Each database test works in its own schema inside the test database, dropped afterwards."""

import os
import re
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import sql

from app.ask_notes.setup_db import setup_db
from app.core.db import connect
from app.core.migrate import migrate, read_migrations

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)")

OLD_SCHEMA = Path(__file__).with_name("old_schema")  # the six files of before the migrations: never change them
NewSchema = Callable[[], psycopg.Connection]


@pytest.fixture
def new_schema() -> Iterator[NewSchema]:
    """Makes an empty schema and returns an admin connection that creates and finds its tables there."""
    setup_db()  # puts the vector extension in public first: made inside a test schema, it would be dropped with it
    made: list[tuple[str, psycopg.Connection]] = []

    def make() -> psycopg.Connection:
        name = f"migrate_test_{uuid.uuid4().hex}"
        conn = connect(with_vectors=False, admin=True)
        made.append((name, conn))
        conn.autocommit = True
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
        conn.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(name)))
        return conn

    yield make
    for _, conn in made:
        conn.close()
    with connect(with_vectors=False, admin=True) as conn:
        for name, _ in made:
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(name)))


def structure(conn: psycopg.Connection) -> dict[str, list[tuple[Any, ...]]]:
    """Every table, view, column, rule and index of the connection's schema, as Postgres itself writes them."""
    schema = conn.execute("SELECT current_schema()").fetchone()
    assert schema is not None
    queries = {
        "tables": "SELECT relname, relkind::text, reloptions::text FROM pg_class WHERE relnamespace = current_schema()::regnamespace",
        "columns": "SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, pg_get_expr(d.adbin, d.adrelid)"
                   " FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid"
                   " LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum"
                   " WHERE c.relnamespace = current_schema()::regnamespace AND c.relkind IN ('r', 'v')"
                   " AND a.attnum > 0 AND NOT a.attisdropped",
        "rules": "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) FROM pg_constraint"
                 " WHERE connamespace = current_schema()::regnamespace",
        "indexes": "SELECT tablename, indexname, indexdef FROM pg_indexes WHERE schemaname = current_schema()",
        "views": "SELECT viewname, definition FROM pg_views WHERE schemaname = current_schema()",
    }
    return {
        kind: sorted((tuple(str(value).replace(f"{schema[0]}.", "") for value in row) for row in conn.execute(query)))
        for kind, query in queries.items()
    }


def records(conn: psycopg.Connection) -> list[tuple[Any, ...]]:
    return conn.execute("SELECT number, fingerprint, applied_at FROM schema_migrations ORDER BY number").fetchall()


def has_table(conn: psycopg.Connection, name: str) -> bool:
    return any(row[0] == name for row in structure(conn)["tables"])


def write(folder: Path, name: str, text: str) -> None:
    (folder / name).write_text(text, encoding="utf-8")


# ---------- the real migrations ----------


@needs_db
def test_an_old_database_and_a_fresh_one_end_the_same_and_the_rows_are_kept(new_schema: NewSchema) -> None:
    old = new_schema()
    for path in sorted(OLD_SCHEMA.glob("*.sql")):
        old.execute(path.read_text(encoding="utf-8"))
    vector = str([1.0] + [0.0] * 767)
    old.execute("INSERT INTO notes (content_hash, text) VALUES ('n', 'made-up note')")
    old.execute("INSERT INTO documents (user_id, file_hash, file_path, original_name, page_count)"
                " VALUES ('demo', 'd', 'data/docs/d.pdf', 'd.pdf', 1)")
    old.execute("INSERT INTO chunks (note_id, position, start_offset, end_offset, text, embedding, embed_model)"
                " VALUES (1, 0, 0, 4, 'made', %s::vector, 'm')", (vector,))
    old.execute("INSERT INTO chunks (document_id, position, page, text, embedding, embed_model)"
                " VALUES (1, 0, 1, 'page', %s::vector, 'm')", (vector,))
    old.execute("INSERT INTO query_log (request_id, feature, user_id, outcome) VALUES (%s, 'agent', 'demo', 'answered')", (uuid.uuid4(),))
    old.execute("INSERT INTO write_requests (user_id, idempotency_key, tool, args_hash, status)"
                " VALUES ('demo', %s, 'saveNote', 'h', 'done')", (uuid.uuid4(),))
    old.execute("INSERT INTO memory_facts (user_id, fact, content_hash, embedding, embed_model)"
                " VALUES ('demo', 'made-up fact', 'f', %s::vector, 'm')", (vector,))
    tables = ("notes", "documents", "chunks", "query_log", "write_requests", "memory_facts", "journal")

    def rows() -> dict[str, list[tuple[Any, ...]]]:
        return {t: old.execute(sql.SQL("SELECT * FROM {} ORDER BY 1, 2").format(sql.Identifier(t))).fetchall() for t in tables}

    old.execute("SET app.user_id = 'demo'")  # the new journal view shows only this user; the old one always showed demo
    before = rows()
    assert all(before.values())  # a table without a row would prove nothing
    migrate(old)
    after, upgraded = rows(), structure(old)
    old.close()  # it holds the lock until it closes

    fresh = new_schema()
    migrate(fresh)
    assert after == before
    assert upgraded == structure(fresh)
    assert {row[0] for row in upgraded["tables"]} >= {*tables, "schema_migrations"}


@needs_db
def test_a_second_run_changes_nothing(new_schema: NewSchema) -> None:
    conn = new_schema()
    migrate(conn)
    before = structure(conn), records(conn)
    assert [row[0] for row in before[1]] == [m.number for m in read_migrations()]
    migrate(conn)
    assert (structure(conn), records(conn)) == before


# ---------- the runner, on made-up migrations ----------


@needs_db
def test_a_failed_migration_leaves_no_change_and_no_record(new_schema: NewSchema, tmp_path: Path) -> None:
    write(tmp_path, "001_good.sql", "CREATE TABLE good (id INTEGER);")
    write(tmp_path, "002_bad.sql", "CREATE TABLE half_done (id INTEGER); SELECT 1 / 0;")
    write(tmp_path, "003_later.sql", "CREATE TABLE later (id INTEGER);")
    conn = new_schema()
    with pytest.raises(psycopg.errors.DivisionByZero):
        migrate(conn, tmp_path)
    assert [row[0] for row in records(conn)] == [1]
    assert [has_table(conn, name) for name in ("good", "half_done", "later")] == [True, False, False]

    write(tmp_path, "002_bad.sql", "CREATE TABLE half_done (id INTEGER);")  # never applied, so it may still be corrected
    migrate(conn, tmp_path)
    assert [row[0] for row in records(conn)] == [1, 2, 3]


@needs_db
def test_a_file_changed_after_it_was_applied_is_refused(new_schema: NewSchema, tmp_path: Path) -> None:
    write(tmp_path, "001_first.sql", "CREATE TABLE first (id INTEGER);")
    conn = new_schema()
    migrate(conn, tmp_path)
    write(tmp_path, "001_first.sql", "CREATE TABLE first (id BIGINT);")
    write(tmp_path, "002_second.sql", "CREATE TABLE second (id INTEGER);")
    with pytest.raises(ValueError, match="001_first.sql changed after it was applied"):
        migrate(conn, tmp_path)
    assert not has_table(conn, "second")  # refused before anything is applied


@needs_db
def test_a_database_newer_than_the_code_is_a_warning(
    new_schema: NewSchema, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    write(tmp_path, "001_first.sql", "CREATE TABLE first (id INTEGER);")
    write(tmp_path, "002_second.sql", "CREATE TABLE second (id INTEGER);")
    conn = new_schema()
    migrate(conn, tmp_path)
    (tmp_path / "002_second.sql").unlink()
    capsys.readouterr()
    migrate(conn, tmp_path)
    assert "newer than the code. It has migrations with no file: 2." in capsys.readouterr().out
    assert [row[0] for row in records(conn)] == [1, 2]


@needs_db
def test_a_second_run_waits_for_the_first(new_schema: NewSchema, tmp_path: Path) -> None:
    write(tmp_path, "001_first.sql", "CREATE TABLE first (id INTEGER);")
    first, second, watcher = new_schema(), new_schema(), new_schema()
    migrate(first, tmp_path)
    run = threading.Thread(target=migrate, args=(second, tmp_path), daemon=True)
    run.start()
    waiting = "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND pid = %s"
    deadline = time.monotonic() + 5
    while watcher.execute(waiting, (second.info.backend_pid,)).fetchone() != (1,):
        assert time.monotonic() < deadline, "the second run did not wait"
        time.sleep(0.02)
    first.close()
    run.join(timeout=5)
    assert not run.is_alive()
    assert [row[0] for row in records(second)] == [1]


@needs_db
def test_a_connection_that_is_not_in_autocommit_mode_is_refused() -> None:
    """There, all the files would share one transaction."""
    with connect(with_vectors=False, admin=True) as conn, pytest.raises(ValueError, match="autocommit"):
        migrate(conn)


def test_two_files_with_one_number_are_refused(tmp_path: Path) -> None:
    write(tmp_path, "002_login.sql", "SELECT 1;")
    write(tmp_path, "002_audit.sql", "SELECT 1;")
    with pytest.raises(ValueError, match="002_audit.sql and 002_login.sql have the same number"):
        read_migrations(tmp_path)


@pytest.mark.parametrize("name", ["login.sql", "2_login.sql", "002-login.sql", "002_login.SQL"])
def test_a_badly_named_file_is_refused_not_skipped(name: str, tmp_path: Path) -> None:
    write(tmp_path, name, "SELECT 1;")
    with pytest.raises(ValueError, match="is not a migration name"):
        read_migrations(tmp_path)


def test_no_real_file_ends_its_own_transaction() -> None:
    """The runner opens it. A COMMIT inside a file would keep half of a failed migration."""
    own = re.compile(r"^\s*(BEGIN|START\s+TRANSACTION|COMMIT|END|ROLLBACK)\b[^;]*;", re.IGNORECASE | re.MULTILINE)
    # A function's body has its own BEGIN and END: they are not the transaction's.
    assert [m.name for m in read_migrations() if own.search(re.sub(r"\$\$.*?\$\$", "", m.sql, flags=re.DOTALL))] == []


def test_the_real_files_are_numbered_from_1_without_a_gap() -> None:
    numbers = [m.number for m in read_migrations()]
    assert numbers == list(range(1, len(numbers) + 1)) and numbers
