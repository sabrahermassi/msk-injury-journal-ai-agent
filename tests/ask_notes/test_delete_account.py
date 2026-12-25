"""Delete my account: nothing of this user stays, and nothing of another user goes."""

import os
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from app.agent import facts, proposals
from app.agent.router import conversations
from app.api import app
from app.ask_notes import delete_account as deleting
from app.ask_notes import ingest, ingest_document
from app.ask_notes.ingest_document import DocumentFieldValues
from app.ask_notes.setup_db import setup_db
from app.core import accounts
from app.core.db import connect

pytestmark = [
    pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)"),
    pytest.mark.usefixtures("real_sessions"),
]
client = TestClient(app, base_url="http://localhost")
PASSWORD = "correct horse battery"
SHARED, OWN = "a" * 64, "b" * 64
VECTOR = str([1.0] + [0.0] * 767)


@pytest.fixture(scope="module", autouse=True)
def schema() -> None:
    setup_db()


@pytest.fixture
def folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(ingest_document, "DOCS_DIR", tmp_path)
    for sha in (SHARED, OWN):
        ingest_document.final_path(sha).write_bytes(b"%PDF-1.4")
    return tmp_path


def account() -> tuple[str, str]:
    """A new account: its user id and a session."""
    email = f"{uuid.uuid4().hex}@example.com"
    session = accounts.accept_invite(accounts.make_invite(), email, PASSWORD)
    return str(accounts.user_id_of(email)), session


def fill(user_id: str, hashes: tuple[str, ...]) -> None:
    """At least one row in every table that has a user_id."""
    with connect(with_vectors=False) as conn:
        note = conn.execute("INSERT INTO notes (user_id, content_hash, text) VALUES (%s, %s, 'made up') RETURNING id",
                            (user_id, str(uuid.uuid4()))).fetchone()
        assert note
        conn.execute("INSERT INTO chunks (note_id, position, start_offset, end_offset, text, embedding, embed_model)"
                     " VALUES (%s, 0, 0, 1, %s, %s::vector, 'm')", (note[0], user_id, VECTOR))
        for sha in hashes:
            conn.execute("INSERT INTO documents (user_id, file_hash, file_path, original_name, page_count) VALUES (%s, %s, 'made-up', 'made-up.pdf', 1)",
                         (user_id, sha))
        conn.execute("INSERT INTO memory_facts (user_id, fact, content_hash, embedding, embed_model) VALUES (%s, 'made up', 'x', %s::vector, 'm')",
                     (user_id, VECTOR))
        conn.execute("INSERT INTO write_requests (user_id, idempotency_key, tool, args_hash, status, claim_id)"
                     " VALUES (%s, %s, 'addNote', 'x', 'running', %s)", (user_id, str(uuid.uuid4()), str(uuid.uuid4())))
        conn.execute("INSERT INTO query_log (request_id, feature, user_id, outcome) VALUES (%s, 'agent', %s, 'answered')",
                     (str(uuid.uuid4()), user_id))
    proposals.save(user_id, str(uuid.uuid4()), str(uuid.uuid4()), "addNote", {"text": "made up"}, "made up")
    accounts.make_reset(user_id)


def rows_of(user_id: str) -> dict[str, int]:
    with connect(with_vectors=False) as conn:
        counts = {}
        for table in [*accounts.tables_with_a_user(conn), "users"]:
            column = sql.Identifier("id" if table == "users" else "user_id")
            query = sql.SQL("SELECT count(*) FROM {} WHERE {} = %s").format(sql.Identifier(table), column)
            found = conn.execute(query, (user_id,)).fetchone()
            assert found
            counts[table] = found[0]
        # A chunk has no user_id: it goes with its note or PDF. Its text here is the user's id, to find it again.
        chunks = conn.execute("SELECT count(*) FROM chunks WHERE text = %s", (user_id,)).fetchone()
        assert chunks
        counts["chunks"] = chunks[0]
        return counts


def delete(session: str, password: str = PASSWORD) -> Any:
    return client.post("/account/delete", json={"password": password}, headers={"X-Session-Id": session})


@pytest.fixture
def two(folder: Path) -> Iterator[tuple[str, str, str]]:
    """User A with a PDF of their own and one that user B has too. Returns A, A's session and B."""
    (a, session), (b, _) = account(), account()
    fill(a, (SHARED, OWN))
    fill(b, (SHARED,))
    yield a, session, b
    for user in (a, b):
        with connect(with_vectors=False) as conn:
            for table in set(accounts.tables_with_a_user(conn)) - {accounts.AUDIT_TABLE}:
                conn.execute(sql.SQL("DELETE FROM {} WHERE user_id = %s").format(sql.Identifier(table)), (user,))
            conn.execute("DELETE FROM users WHERE id = %s", (user,))


def test_every_table_with_a_user_is_emptied_of_this_user_only(two: tuple[str, str, str]) -> None:
    a, session, b = two
    before_a, before_b = rows_of(a), rows_of(b)
    assert all(before_a.values()), f"fill() must cover a new table too: {before_a}"
    conversations.get(a, "chat")
    conversations.get(b, "chat")

    assert delete(session).status_code == 204

    assert not any(rows_of(a).values())
    assert rows_of(b) == before_b
    conversations.get(a, "late")  # a request that was still running
    assert conversations.find(a, "late") is None
    assert conversations.find(a, "chat") is None and conversations.find(b, "chat") is not None
    assert not ingest_document.final_path(OWN).exists()
    assert ingest_document.final_path(SHARED).exists()
    assert [path.name for path in ingest_document.DOCS_DIR.iterdir()] == [ingest_document.final_path(SHARED).name]
    assert client.get("/auth/me", headers={"X-Session-Id": session}).status_code == 401


def test_a_wrong_password_deletes_nothing(two: tuple[str, str, str]) -> None:
    a, session, _ = two
    before = rows_of(a)
    answer = delete(session, "not the password")
    assert (answer.status_code, answer.json()["detail"]["code"]) == (403, "wrong_password")
    assert rows_of(a) == before and ingest_document.final_path(OWN).exists()
    assert "not the password" not in answer.text


def test_a_file_that_cannot_be_removed_keeps_every_row_and_every_file(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two files of one user: the first can be removed, the second can't."""
    user, session = account()
    fill(user, (SHARED, OWN))
    before = rows_of(user)
    rename = Path.rename

    def refuse_the_second(self: Path, target: Path) -> Path:
        if self.name.startswith(OWN):
            raise PermissionError
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", refuse_the_second)
    answer = delete(session)
    assert (answer.status_code, answer.json()["detail"]["code"]) == (503, "file_not_deleted")
    assert rows_of(user) == before
    assert ingest_document.final_path(SHARED).exists() and ingest_document.final_path(OWN).exists()
    assert len(list(folder.iterdir())) == 2
    monkeypatch.setattr(Path, "rename", rename)
    assert delete(session).status_code == 204 and not list(folder.iterdir())


def test_a_password_changed_in_between_deletes_nothing(two: tuple[str, str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    a, _, _ = two
    before = rows_of(a)

    def reset_meanwhile(password: str, stored: str) -> bool:
        with connect(with_vectors=False) as conn:
            conn.execute("UPDATE users SET password_hash = 'another' WHERE id = %s", (a,))
        return True

    monkeypatch.setattr(accounts, "password_matches", reset_meanwhile)
    with pytest.raises(deleting.WrongPassword):
        deleting.delete_account(a, PASSWORD)
    assert rows_of(a) == before


def test_the_writer_may_delete_from_every_table_with_a_user() -> None:
    with connect(with_vectors=False) as conn:
        for table in [*accounts.tables_with_a_user(conn), "users"]:
            found = conn.execute("SELECT has_table_privilege(%s, 'DELETE')", (table,)).fetchone()
            assert found and found[0], table


def test_a_password_that_is_too_long_is_not_repeated() -> None:
    _, session = account()
    answer = delete(session, "x" * 3000)
    assert answer.status_code == 422 and "xxxx" not in answer.text

def add_fact(user_id: str, conn: psycopg.Connection) -> None:
    conn.execute("INSERT INTO memory_facts (user_id, fact, content_hash, embedding, embed_model)"
                 " VALUES (%s, 'made up', %s, %s::vector, 'm')", (user_id, uuid.uuid4().hex, VECTOR))


def test_a_save_after_the_delete_is_refused(two: tuple[str, str, str]) -> None:
    a, session, _ = two
    assert delete(session).status_code == 204
    with pytest.raises(psycopg.errors.ForeignKeyViolation), connect(with_vectors=False) as conn:
        add_fact(a, conn)
    assert not any(rows_of(a).values())


def test_a_delete_waits_for_a_save_under_way_and_takes_its_row_too(two: tuple[str, str, str]) -> None:
    a, _, _ = two
    with connect(with_vectors=False) as saving:
        add_fact(a, saving)
        deletion = threading.Thread(target=deleting.delete_account, args=(a, PASSWORD))
        deletion.start()
        deletion.join(1)
        assert deletion.is_alive()
    deletion.join(10)
    assert not deletion.is_alive() and not any(rows_of(a).values())


def test_a_save_that_arrives_during_a_delete_waits_and_is_refused(two: tuple[str, str, str]) -> None:
    a, _, _ = two
    refused: list[BaseException] = []

    def save() -> None:
        try:
            with connect(with_vectors=False) as conn:
                add_fact(a, conn)
        except psycopg.Error as error:
            refused.append(error)

    with connect(with_vectors=False) as deletion:
        deletion.execute("SELECT 1 FROM users WHERE id = %s FOR UPDATE", (a,))
        deletion.execute("DELETE FROM users WHERE id = %s", (a,))
        deletion.execute("INSERT INTO deleted_users (id) VALUES (%s)", (a,))
        saving = threading.Thread(target=save)
        saving.start()
        saving.join(1)
        assert saving.is_alive()
    saving.join(10)
    assert [type(error) for error in refused] == [psycopg.errors.ForeignKeyViolation]


def waits_for(holder: psycopg.Connection) -> bool:
    """Whether another connection is waiting for a lock this one holds, within 5 seconds."""
    for _ in range(100):
        with connect(with_vectors=False) as conn:
            blocked = conn.execute("SELECT 1 FROM pg_stat_activity WHERE %s = ANY(pg_blocking_pids(pid))", (holder.info.backend_pid,))
            if blocked.fetchone():
                return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("name", ["note", "note fields", "pdf", "pdf fields", "fact", "log out", "cancel", "new card"])
def test_a_change_waits_for_an_account_delete_with_no_row_locked(two: tuple[str, str, str], name: str) -> None:
    """Else the delete would wait for that row while the change waits for the user: a deadlock."""
    a, session, _ = two
    chat, key = str(uuid.uuid4()), str(uuid.uuid4())
    proposals.save(a, chat, key, "addNote", {}, None)
    with connect(with_vectors=False) as conn:
        ids = {}
        for table in ("notes", "documents", "memory_facts"):
            row = conn.execute(sql.SQL("SELECT min(id) FROM {} WHERE user_id = %s").format(sql.Identifier(table)), (a,)).fetchone()
            assert row and row[0]
            ids[table] = int(row[0])
        if name == "new card":  # saving a card removes the ended ones
            conn.execute("UPDATE proposals SET expires_at = now() WHERE user_id = %s", (a,))
    no_fields = dict.fromkeys(DocumentFieldValues.model_fields)
    changes: dict[str, Callable[[], object]] = {
        "note": lambda: ingest.delete_note(ids["notes"], a),
        "note fields": lambda: ingest.fix_fields(ids["notes"], ingest.NoteFields(body_part=None, severity=1, note_date=None), a),
        "pdf": lambda: ingest_document.delete_document(ids["documents"], a),
        "pdf fields": lambda: ingest_document.fix_document_fields(ids["documents"], DocumentFieldValues.model_validate(no_fields), a),
        "fact": lambda: facts.forget_fact(ids["memory_facts"], a),
        "log out": lambda: accounts.log_out(session),
        "cancel": lambda: proposals.remove(a, chat, key, "ran"),
        "new card": lambda: proposals.save(a, chat, str(uuid.uuid4()), "addNote", {}, None),
    }
    with connect(with_vectors=False) as deletion:
        deletion.execute("SELECT 1 FROM users WHERE id = %s FOR UPDATE", (a,))
        change = threading.Thread(target=changes[name])
        change.start()
        assert waits_for(deletion)
        for table in ("notes", "documents", "memory_facts", "sessions", "proposals"):
            deletion.execute(sql.SQL("SELECT 1 FROM {} WHERE user_id = %s FOR UPDATE NOWAIT").format(sql.Identifier(table)), (a,))
    change.join(10)
    assert not change.is_alive()


def test_every_table_with_a_user_refuses_a_deleted_one() -> None:
    """A new table needs the trigger of 006, or a foreign key to users."""
    with connect(with_vectors=False) as conn:
        guarded = conn.execute(
            "SELECT c.relname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE t.tgname = 'refuse_deleted_user' AND n.nspname = 'public'"
            " UNION SELECT c.relname FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE k.contype = 'f' AND k.confrelid = 'public.users'::regclass AND n.nspname = 'public'").fetchall()
        assert set(accounts.tables_with_a_user(conn)) <= {str(row[0]) for row in guarded}


def test_startup_puts_back_a_saved_documents_file_and_removes_a_deleted_accounts(two: tuple[str, str, str], folder: Path) -> None:
    """A delete that died: before its commit the rows are still there, after it they are gone."""
    a, _, _ = two
    ingest_document.final_path(OWN).rename(folder / f"{OWN}.pdf.{a}.deleting")
    deleted, session = account()
    assert delete(session).status_code == 204
    (folder / f"{'c' * 64}.pdf.{deleted}.deleting").write_bytes(b"%PDF-1.4")
    deleting.settle_leftovers()
    assert ingest_document.final_path(OWN).exists()
    assert not list(folder.glob("*.deleting"))


def test_an_error_after_a_commit_that_worked_still_removes_the_files(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    user, _ = account()
    fill(user, (OWN,))
    real = connect
    calls = 0

    @contextmanager
    def lost_answer(**options: Any) -> Iterator[psycopg.Connection]:
        nonlocal calls
        calls += 1
        with real(**options) as conn:
            yield conn
        if calls == 2:  # the delete's own transaction
            raise psycopg.OperationalError("the answer to the commit was lost")

    monkeypatch.setattr(deleting, "connect", lost_answer)
    with pytest.raises(psycopg.OperationalError):
        deleting.delete_account(user, PASSWORD)
    assert not ingest_document.final_path(OWN).exists() and not list(folder.glob("*.deleting"))


def test_startup_on_another_database_leaves_a_file_it_knows_nothing_about(folder: Path) -> None:
    waiting = folder / f"{'c' * 64}.pdf.{uuid.uuid4().hex}.deleting"
    waiting.write_bytes(b"%PDF-1.4")
    deleting.settle_leftovers()
    assert waiting.exists()
