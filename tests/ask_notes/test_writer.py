import os
import uuid
from collections.abc import Iterator
from unittest.mock import MagicMock

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from app.ask_notes.ingest_document import lock_file
from app.ask_notes.setup_db import setup_db, setup_writer
from app.core import audit
from app.core.db import connect

# These tests need a real Postgres (docker compose up -d). Without DATABASE_URL they are skipped.
needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)")

WRITER = "injury_writer_test"  # not injury_writer, so a test never changes the real writer
LEAKY_ROLE = "leaky_writer_test_role"


def admin_url() -> str:
    """The user that may make roles: ADMIN_DATABASE_URL when it is set, else DATABASE_URL."""
    return os.environ.get("ADMIN_DATABASE_URL") or os.environ["DATABASE_URL"]


def drop_writer() -> None:
    with psycopg.connect(os.environ["ADMIN_DATABASE_URL"]) as conn:  # noqa: TID251 - the admin removes the test user
        if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (WRITER,)).fetchone():
            conn.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(WRITER)))  # takes back its grants
            conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(WRITER)))


@pytest.fixture
def two_users(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """ADMIN_DATABASE_URL is the user the tests run as; DATABASE_URL is a new writer. Returns the writer's name."""
    admin = admin_url()
    writer = make_conninfo(admin, user=WRITER, password="writer-test")
    monkeypatch.setenv("ADMIN_DATABASE_URL", admin)
    monkeypatch.setenv("DATABASE_URL", writer)
    setup_db()  # the tables must exist before the writer is granted rights on them (a fresh database has none)
    yield WRITER
    drop_writer()


def test_without_an_admin_url_nothing_is_created(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ADMIN_DATABASE_URL", raising=False)
    conn = MagicMock(spec=psycopg.Connection)
    assert setup_writer(conn) is None
    conn.execute.assert_not_called()


@needs_db
def test_the_writer_can_change_rows(two_users: str) -> None:
    user = f"test-{uuid.uuid4()}"
    with connect() as conn:  # DATABASE_URL, now the writer
        assert conn.execute("SELECT current_user").fetchone() == (two_users,)
        row = conn.execute(
            "INSERT INTO notes (user_id, content_hash, text) VALUES (%s, %s, %s) RETURNING id",
            (user, f"test-{uuid.uuid4()}", "knee hurts"),
        ).fetchone()  # the new id comes from a sequence the writer may use
        assert row is not None
        conn.execute("UPDATE notes SET severity = 4 WHERE id = %s", (row[0],))
        assert conn.execute("SELECT severity FROM notes WHERE id = %s", (row[0],)).fetchone() == (4,)
        conn.execute("DELETE FROM notes WHERE id = %s", (row[0],))
        conn.commit()


@needs_db
def test_the_writer_can_change_documents_and_their_chunks(two_users: str) -> None:
    user = f"test-{uuid.uuid4()}"
    with connect() as conn:  # DATABASE_URL, now the writer
        row = conn.execute(
            "INSERT INTO documents (user_id, file_hash, file_path, original_name, page_count)"
            " VALUES (%s, %s, 'data/docs/test.pdf', 'test.pdf', 1) RETURNING id",
            (user, f"test-{uuid.uuid4()}"),
        ).fetchone()
        assert row is not None
        conn.execute(
            "INSERT INTO chunks (document_id, position, page, text, embedding, embed_model)"
            " VALUES (%s, 0, 1, 'Plan: rest', %s::vector, 'nomic-embed-text')",
            (row[0], str([1.0] + [0.0] * 767)),
        )  # the chunk id comes from a sequence the writer may use
        conn.execute("UPDATE documents SET doctor = 'Dr Test' WHERE id = %s", (row[0],))
        assert conn.execute("SELECT doctor FROM documents WHERE id = %s", (row[0],)).fetchone() == ("Dr Test",)
        conn.execute("DELETE FROM documents WHERE id = %s", (row[0],))  # its chunk goes with it
        assert conn.execute("SELECT count(*) FROM chunks WHERE document_id = %s", (row[0],)).fetchone() == (0,)
        conn.commit()


@needs_db
def test_the_writer_can_only_add_and_read_audit_rows(two_users: str) -> None:
    user = f"test-{uuid.uuid4()}"
    with connect() as conn:  # DATABASE_URL, now the writer
        audit.record(conn, "note_saved", user, 1)
        conn.execute("INSERT INTO audit_log (at, user_id, action, result, request_id)"
                     " VALUES (now() - interval '366 days', %s, 'note_saved', 'ok', gen_random_uuid())", (user,))
    for change in ("UPDATE audit_log SET result = 'x'", "DELETE FROM audit_log", "TRUNCATE audit_log"):
        with connect() as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(change)
    count = "SELECT count(*) FROM audit_log WHERE user_id = %s"
    audit.delete_old()
    with connect() as conn:
        assert conn.execute(count, (user,)).fetchone() == (1,)  # the old one is gone
        conn.execute("INSERT INTO users (id) VALUES (%s)", (user,))
    with connect() as conn, pytest.raises(psycopg.errors.RaiseException, match="still exists"):
        conn.execute("SELECT delete_audit_of(%s)", (user,))
    with connect() as conn:
        conn.execute("DELETE FROM users WHERE id = %s", (user,))
        conn.execute("SELECT delete_audit_of(%s)", (user,))
        assert conn.execute(count, (user,)).fetchone() == (0,)


@needs_db
def test_only_the_writer_may_run_the_audit_deletes(two_users: str) -> None:
    with psycopg.connect(admin_url()) as conn:  # noqa: TID251 - the admin reads the rights
        public = conn.execute("SELECT count(*) FROM pg_proc p, aclexplode(p.proacl) a WHERE a.grantee = 0"
                              " AND p.proname IN ('delete_audit_of', 'delete_old_audit')").fetchone()
    assert public == (0,)


@needs_db
def test_the_writer_can_change_the_account_tables(two_users: str) -> None:
    user = f"test-{uuid.uuid4()}"
    with connect() as conn:  # DATABASE_URL, now the writer
        conn.execute("INSERT INTO users (id) VALUES (%s)", (user,))
        conn.execute("INSERT INTO sessions (id_hash, user_id, expires_at) VALUES (%s, %s, now())", (user, user))
        conn.execute(
            "INSERT INTO login_links (code_hash, kind, user_id, expires_at) VALUES (%s, 'reset', %s, now())", (user, user)
        )
        conn.execute("UPDATE users SET consent_at = now() WHERE id = %s", (user,))
        conn.execute("UPDATE sessions SET last_used_at = now() WHERE user_id = %s", (user,))
        conn.execute("UPDATE login_links SET used_at = now() WHERE user_id = %s", (user,))
        assert conn.execute("SELECT count(*) FROM sessions WHERE user_id = %s", (user,)).fetchone() == (1,)
        conn.execute("DELETE FROM login_links WHERE user_id = %s", (user,))
        conn.execute("DELETE FROM sessions WHERE user_id = %s", (user,))
        conn.execute("DELETE FROM users WHERE id = %s", (user,))
        conn.rollback()


@needs_db
@pytest.mark.parametrize("statement", [
    "DROP TABLE notes",
    "DROP TABLE documents",
    "TRUNCATE documents",
    "DROP VIEW journal",
    "ALTER TABLE notes ADD COLUMN stolen int",
    "CREATE TABLE stolen (x int)",
    "TRUNCATE notes",
    "CREATE ROLE stolen_role",
    "CREATE TRIGGER stolen BEFORE INSERT ON notes EXECUTE FUNCTION nothing()",
])
def test_the_writer_cannot_change_the_schema_or_the_roles(two_users: str, statement: str) -> None:
    with connect() as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(statement)  # a plain string, on purpose


@needs_db
@pytest.mark.parametrize("statement", [
    "SELECT * FROM schema_migrations",
    "INSERT INTO schema_migrations (number, fingerprint) VALUES (999, 'x')",
    "UPDATE schema_migrations SET fingerprint = 'x'",
    "DELETE FROM schema_migrations",
])
def test_the_writer_cannot_read_or_change_the_migration_record(two_users: str, statement: str) -> None:
    with connect() as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(statement)


@needs_db
def test_the_writer_can_lock_a_pdf_and_take_no_other_lock(two_users: str) -> None:
    with connect(with_vectors=False) as conn:  # DATABASE_URL, now the writer
        assert conn.execute("SELECT current_user").fetchone() == (two_users,)
        lock_file(conn, "0" * 64)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT pg_try_advisory_lock(1)")


@needs_db
def test_setup_can_run_again(two_users: str) -> None:
    setup_db()
    setup_db()
    with connect() as conn:
        assert conn.execute("SELECT count(*) FROM notes WHERE user_id = 'nobody'").fetchone() == (0,)


@needs_db
def test_setup_refuses_a_writer_that_inherits_more(two_users: str) -> None:
    """A role the writer belongs to can create roles: setup must stop, not report success.
    All in one transaction that is rolled back, so the database is left as it was."""
    with connect(with_vectors=False, admin=True) as conn:
        try:
            assert setup_writer(conn) == two_users
            conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN CREATEROLE").format(sql.Identifier(LEAKY_ROLE)))
            conn.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(LEAKY_ROLE), sql.Identifier(two_users)))
            with pytest.raises(ValueError, match=f"belongs to {LEAKY_ROLE}"):
                setup_writer(conn)
        finally:
            conn.rollback()


@needs_db
def test_setup_refuses_a_writer_that_can_create_objects(two_users: str) -> None:
    with connect(with_vectors=False, admin=True) as conn:
        try:
            setup_writer(conn)
            conn.execute(sql.SQL("GRANT CREATE ON SCHEMA public TO {}").format(sql.Identifier(two_users)))
            with pytest.raises(ValueError, match="create objects in schema public"):
                setup_writer(conn)  # the second run does not remove it, it refuses to go on
        finally:
            conn.rollback()


@needs_db
def test_setup_refuses_a_role_the_writer_can_only_set_role_to(two_users: str) -> None:
    """INHERIT FALSE, SET TRUE: the writer does not inherit the role's rights, but SET ROLE lends them. One role
    owns a table and one can make roles; both must be refused (PostgreSQL 16 and later)."""
    for role, extra in ((LEAKY_ROLE, "CREATEROLE"), ("table_owner_test_role", "")):
        with connect(with_vectors=False, admin=True) as conn:
            try:
                setup_writer(conn)
                conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN " + extra).format(sql.Identifier(role)))
                if not extra:
                    conn.execute("CREATE TABLE writer_owner_test (x int)")
                    conn.execute(sql.SQL("ALTER TABLE writer_owner_test OWNER TO {}").format(sql.Identifier(role)))
                conn.execute(sql.SQL("GRANT {} TO {} WITH INHERIT FALSE, SET TRUE").format(
                    sql.Identifier(role), sql.Identifier(two_users)))
                with pytest.raises(ValueError, match=f"belongs to {role}"):
                    setup_writer(conn)
            finally:
                conn.rollback()


@needs_db
def test_setup_refuses_a_writer_that_can_create_a_schema(two_users: str) -> None:
    with connect(with_vectors=False, admin=True) as conn:
        try:
            setup_writer(conn)
            conn.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
                sql.Identifier(conn.info.dbname), sql.Identifier(two_users)))
            with pytest.raises(ValueError, match="create schemas in this database"):
                setup_writer(conn)
        finally:
            conn.rollback()


@needs_db
def test_setup_refuses_a_writer_that_can_create_in_another_schema(two_users: str) -> None:
    with connect(with_vectors=False, admin=True) as conn:
        try:
            setup_writer(conn)
            conn.execute("CREATE SCHEMA writer_test_schema")
            conn.execute(sql.SQL("GRANT CREATE ON SCHEMA writer_test_schema TO {}").format(sql.Identifier(two_users)))
            with pytest.raises(ValueError, match="create objects in schema writer_test_schema"):
                setup_writer(conn)
        finally:
            conn.rollback()


@needs_db
def test_the_writer_must_not_be_the_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    admin = admin_url()
    monkeypatch.setenv("ADMIN_DATABASE_URL", admin)
    monkeypatch.setenv("DATABASE_URL", make_conninfo(admin, password=conninfo_to_dict(admin).get("password") or "x"))
    with connect(with_vectors=False, admin=True) as conn, pytest.raises(ValueError, match="its own user"):
        setup_writer(conn)


@needs_db
def test_the_writer_must_not_be_the_reader(two_users: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("READER_DATABASE_URL", make_conninfo(admin_url(), user=two_users, password="x"))
    with connect(with_vectors=False, admin=True) as conn, pytest.raises(ValueError, match="different users"):
        setup_writer(conn)


@needs_db
def test_the_writer_must_use_the_admins_database(two_users: str, monkeypatch: pytest.MonkeyPatch) -> None:
    other = make_conninfo(os.environ["DATABASE_URL"], dbname="some_other_database")
    monkeypatch.setenv("DATABASE_URL", other)
    with connect(with_vectors=False, admin=True) as conn, pytest.raises(ValueError, match="same database"):
        setup_writer(conn)
