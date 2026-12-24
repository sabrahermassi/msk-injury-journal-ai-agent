import os
import uuid
from collections.abc import Iterator

import psycopg
import pytest

from app.ask_notes.setup_db import setup_db
from app.core.db import connect

# These tests need a real Postgres (docker compose up -d). Without DATABASE_URL they are skipped.
# They run in a transaction that is rolled back, but setup_db changes the schema: use a database ending in _eval.
needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)")


def vector(*first: float) -> list[float]:
    """A 768-number vector: the given numbers first, then zeros."""
    return list(first) + [0.0] * (768 - len(first))


@pytest.fixture
def conn() -> Iterator[psycopg.Connection]:
    """A connection whose changes are rolled back, so tests never leave data behind."""
    setup_db()
    with connect() as connection:
        yield connection
        connection.rollback()


def add_document(conn: psycopg.Connection, file_hash: str | None = None, user_id: str = "test-user") -> int:
    row = conn.execute(
        "INSERT INTO documents (user_id, file_hash, file_path, original_name, page_count)"
        " VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (user_id, file_hash or f"test-{uuid.uuid4()}", "data/docs/test.pdf", "test.pdf", 3),
    ).fetchone()
    assert row is not None
    return int(row[0])


def add_note(conn: psycopg.Connection) -> int:
    row = conn.execute(
        "INSERT INTO notes (user_id, content_hash, text) VALUES (%s, %s, %s) RETURNING id",
        ("test-user", f"test-{uuid.uuid4()}", "knee pain"),
    ).fetchone()
    assert row is not None
    return int(row[0])


def add_pdf_chunk(conn: psycopg.Connection, document_id: int, position: int, text: str = "Plan: rest") -> None:
    conn.execute(
        "INSERT INTO chunks (document_id, position, page, section_title, text, embedding, embed_model)"
        " VALUES (%s, %s, %s, %s, %s, %s::vector, %s)",
        (document_id, position, 2, "Plan", text, str(vector(1.0)), "nomic-embed-text"),
    )


def chunk_texts(conn: psycopg.Connection, document_id: int) -> list[str]:
    rows = conn.execute("SELECT text FROM chunks WHERE document_id = %s ORDER BY position", (document_id,)).fetchall()
    return [row[0] for row in rows]


@needs_db
def test_a_document_must_name_its_user(conn: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.NotNullViolation):
        with conn.transaction():
            conn.execute(
                "INSERT INTO documents (file_hash, file_path, original_name, page_count) VALUES ('x', 'p', 'n', 1)"
            )


@needs_db
def test_the_same_file_twice_for_one_user_is_refused(conn: psycopg.Connection) -> None:
    add_document(conn, "test-same-file")
    with pytest.raises(psycopg.errors.UniqueViolation):
        with conn.transaction():
            add_document(conn, "test-same-file")


@needs_db
def test_two_users_may_each_keep_the_same_file(conn: psycopg.Connection) -> None:
    add_document(conn, "test-shared-file", user_id="test-user")
    add_document(conn, "test-shared-file", user_id="test-other")


@needs_db
def test_an_unknown_document_type_is_refused(conn: psycopg.Connection) -> None:
    document_id = add_document(conn)
    with pytest.raises(psycopg.errors.CheckViolation):
        with conn.transaction():
            conn.execute("UPDATE documents SET doc_type = 'scan' WHERE id = %s", (document_id,))


@needs_db
def test_a_pdf_chunk_keeps_its_page_and_section_and_has_no_offsets(conn: psycopg.Connection) -> None:
    document_id = add_document(conn)
    add_pdf_chunk(conn, document_id, 0)
    row = conn.execute(
        "SELECT page, section_title, start_offset, note_id FROM chunks WHERE document_id = %s", (document_id,)
    ).fetchone()
    assert row == (2, "Plan", None, None)


@needs_db
def test_a_chunk_needs_exactly_one_owner(conn: psycopg.Connection) -> None:
    note_id, document_id = add_note(conn), add_document(conn)
    both = "INSERT INTO chunks (note_id, document_id, position, start_offset, end_offset, text, embedding, embed_model)"
    with pytest.raises(psycopg.errors.CheckViolation):
        with conn.transaction():
            conn.execute(both + " VALUES (%s, %s, 0, 0, 1, 'x', %s::vector, 'm')", (note_id, document_id, str(vector(1.0))))
    with pytest.raises(psycopg.errors.CheckViolation):
        with conn.transaction():
            conn.execute("INSERT INTO chunks (position, text, embedding, embed_model) VALUES (0, 'x', %s::vector, 'm')", (str(vector(1.0)),))


@needs_db
def test_offsets_are_set_for_a_note_chunk_and_only_then(conn: psycopg.Connection) -> None:
    note_id, document_id = add_note(conn), add_document(conn)
    with pytest.raises(psycopg.errors.CheckViolation):  # a note chunk without offsets
        with conn.transaction():
            conn.execute(
                "INSERT INTO chunks (note_id, position, text, embedding, embed_model) VALUES (%s, 0, 'x', %s::vector, 'm')",
                (note_id, str(vector(1.0))),
            )
    with pytest.raises(psycopg.errors.CheckViolation):  # a PDF chunk with offsets
        with conn.transaction():
            conn.execute(
                "INSERT INTO chunks (document_id, position, start_offset, end_offset, text, embedding, embed_model)"
                " VALUES (%s, 0, 0, 1, 'x', %s::vector, 'm')",
                (document_id, str(vector(1.0))),
            )


@needs_db
def test_a_document_cannot_have_two_chunks_at_one_position(conn: psycopg.Connection) -> None:
    document_id = add_document(conn)
    add_pdf_chunk(conn, document_id, 0)
    with pytest.raises(psycopg.errors.UniqueViolation):
        with conn.transaction():
            add_pdf_chunk(conn, document_id, 0)


@needs_db
def test_deleting_a_document_deletes_its_chunks(conn: psycopg.Connection) -> None:
    document_id = add_document(conn)
    add_pdf_chunk(conn, document_id, 0)
    conn.execute("DELETE FROM documents WHERE id = %s", (document_id,))
    assert chunk_texts(conn, document_id) == []


@needs_db
def test_re_reading_replaces_the_chunks_in_one_transaction(conn: psycopg.Connection) -> None:
    document_id = add_document(conn)
    add_pdf_chunk(conn, document_id, 0, "old first")
    add_pdf_chunk(conn, document_id, 1, "old second")
    with conn.transaction():
        conn.execute("DELETE FROM chunks WHERE document_id = %s", (document_id,))
        add_pdf_chunk(conn, document_id, 0, "new only")
    assert chunk_texts(conn, document_id) == ["new only"]


@needs_db
def test_a_failed_re_read_keeps_the_old_chunks(conn: psycopg.Connection) -> None:
    document_id = add_document(conn)
    add_pdf_chunk(conn, document_id, 0, "old first")
    with pytest.raises(psycopg.errors.UniqueViolation):
        with conn.transaction():
            conn.execute("DELETE FROM chunks WHERE document_id = %s", (document_id,))
            add_pdf_chunk(conn, document_id, 0, "new")
            add_pdf_chunk(conn, document_id, 0, "new again")  # the parser's output is wrong: the whole replace is undone
    assert chunk_texts(conn, document_id) == ["old first"]


@needs_db
def test_setup_db_can_run_twice() -> None:
    setup_db()
    setup_db()
