"""The account tables. Every change is rolled back."""

import os
import uuid
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from app.ask_notes.setup_db import setup_db
from app.core.db import connect

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)")

TABLES = ("users", "sessions", "login_links")


@pytest.fixture
def conn() -> Iterator[psycopg.Connection]:
    setup_db()
    with connect() as connection:
        yield connection
        connection.rollback()


def new_id() -> str:
    return f"test-{uuid.uuid4()}"


def add_user(conn: psycopg.Connection, email: str) -> str:
    user_id = new_id()
    conn.execute("INSERT INTO users (id, email) VALUES (%s, %s)", (user_id, email))
    return user_id


def add_session(conn: psycopg.Connection, user_id: str) -> None:
    conn.execute("INSERT INTO sessions (id_hash, user_id, expires_at) VALUES (%s, %s, now())", (new_id(), user_id))


def add_link(conn: psycopg.Connection, kind: str, user_id: str | None) -> None:
    conn.execute(
        "INSERT INTO login_links (code_hash, kind, user_id, expires_at) VALUES (%s, %s, %s, now())", (new_id(), kind, user_id)
    )


def test_two_accounts_cannot_have_the_same_email(conn: psycopg.Connection) -> None:
    email = f"{new_id()}@example.com"
    add_user(conn, email)
    with pytest.raises(psycopg.errors.UniqueViolation):
        add_user(conn, email)


def test_an_email_with_a_capital_letter_is_refused(conn: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        add_user(conn, f"A{new_id()}@example.com")


def test_a_note_without_a_user_is_refused(conn: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.NotNullViolation):
        conn.execute("INSERT INTO notes (content_hash, text) VALUES (%s, 'made-up note')", (new_id(),))


@pytest.mark.parametrize(("kind", "with_user"), [("reset", False), ("invite", True), ("other", False)])
def test_a_link_of_the_wrong_shape_is_refused(conn: psycopg.Connection, kind: str, with_user: bool) -> None:
    user_id = add_user(conn, f"{new_id()}@example.com")
    with pytest.raises(psycopg.errors.CheckViolation):
        add_link(conn, kind, user_id if with_user else None)


def test_deleting_a_user_removes_their_sessions_and_reset_links(conn: psycopg.Connection) -> None:
    gone, stays = add_user(conn, f"{new_id()}@example.com"), add_user(conn, f"{new_id()}@example.com")
    for user_id in (gone, stays):
        add_session(conn, user_id)
        add_link(conn, "reset", user_id)
    add_link(conn, "invite", None)
    conn.execute("DELETE FROM users WHERE id = %s", (gone,))
    for table in ("sessions", "login_links"):
        query = sql.SQL("SELECT user_id FROM {} WHERE user_id IN (%s, %s)").format(sql.Identifier(table))
        assert conn.execute(query, (gone, stays)).fetchall() == [(stays,)]


@pytest.mark.parametrize("table", TABLES)
def test_the_read_only_user_cannot_read_them(conn: psycopg.Connection, table: str) -> None:
    url = os.environ.get("READER_DATABASE_URL")  # noqa: TID251 - may be unset
    if not url:
        pytest.skip("needs READER_DATABASE_URL")
    reader = str(conninfo_to_dict(url)["user"])
    row = conn.execute(
        "SELECT has_table_privilege(%s, %s, 'SELECT, INSERT, UPDATE, DELETE')", (reader, table)
    ).fetchone()
    assert row == (False,)
