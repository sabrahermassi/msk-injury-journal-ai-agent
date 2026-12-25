"""Accounts, sessions and links, on the test database. Every made-up account is removed afterwards."""

import os
import threading
import time
import uuid
from collections.abc import Iterator
from types import ModuleType
from unittest.mock import MagicMock

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from app.agent import agent, chat, mcp_server
from app.api import app
from app.ask_notes.setup_db import setup_db
from app.core import accounts
from app.core.db import connect
from app.redesign import measure_data

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)")

PASSWORD = "made-up password"


@pytest.fixture
def email() -> Iterator[str]:
    setup_db()
    address = f"test-{uuid.uuid4()}@example.com"
    yield address
    with connect(with_vectors=False) as conn:
        conn.execute("DELETE FROM users WHERE email = %s", (address,))
        conn.execute("DELETE FROM login_links WHERE kind = 'invite'")


@pytest.fixture
def client() -> TestClient:
    return TestClient(app, base_url="http://localhost")


pytestmark = pytest.mark.usefixtures("real_sessions")


def make_account(email: str) -> str:
    return accounts.accept_invite(accounts.make_invite(), email, PASSWORD)


def age(session_id: str, column: str, days: int) -> None:
    query = {
        "last_used_at": "UPDATE sessions SET last_used_at = now() - make_interval(days => %s) WHERE id_hash = %s",
        "expires_at": "UPDATE sessions SET expires_at = now() - make_interval(days => %s) WHERE id_hash = %s",
    }[column]
    with connect(with_vectors=False) as conn:
        conn.execute(query, (days, accounts.digest(session_id)))


def test_a_password_is_hashed_with_argon2id_and_checked() -> None:
    stored = accounts.hash_password(PASSWORD)
    assert stored.startswith("$argon2id$") and PASSWORD not in stored
    assert accounts.password_matches(PASSWORD, stored)
    assert not accounts.password_matches(PASSWORD + "x", stored)


@pytest.mark.parametrize("password", ["a" * 11, "a" * 1025])
def test_a_password_of_the_wrong_length_is_refused(password: str) -> None:
    with pytest.raises(accounts.WeakPassword):
        accounts.check_new_password(password)


@pytest.mark.parametrize(("given", "cleaned"), [
    ("  Name@Example.COM ", "name@example.com"), ("name", None), ("@example.com", None), ("a\x00@example.com", None),
    ("a@b@example.com", None), ("a b@example.com", None),
])
def test_an_email_is_cleaned_or_refused(given: str, cleaned: str | None) -> None:
    assert accounts.clean_email(given) == cleaned


@needs_db
def test_logging_in_gives_a_new_session_each_time_and_stores_only_its_hash(email: str) -> None:
    first = make_account(email)
    second = accounts.log_in(email.upper(), PASSWORD)
    assert second is not None and second != first
    with connect(with_vectors=False) as conn:
        stored = conn.execute(
            "SELECT s.id_hash FROM sessions s JOIN users u ON u.id = s.user_id WHERE u.email = %s", (email,)
        ).fetchall()
    assert sorted(row[0] for row in stored) == sorted([accounts.digest(first), accounts.digest(second)])


@needs_db
def test_a_wrong_password_and_an_unknown_email_look_the_same(email: str, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    make_account(email)
    checked: list[str] = []
    real = accounts.password_matches

    def counted(password: str, stored: str) -> bool:
        checked.append(stored)
        return real(password, stored)

    monkeypatch.setattr(accounts, "password_matches", counted)
    wrong = client.post("/auth/login", json={"email": email, "password": "another password"})
    unknown = client.post("/auth/login", json={"email": "nobody@example.com", "password": PASSWORD})
    assert (wrong.status_code, wrong.json()) == (unknown.status_code, unknown.json())
    assert wrong.status_code == 401 and wrong.json()["detail"]["code"] == "bad_login"
    assert len(checked) == 2  # the unknown email costs a password check too


@needs_db
def test_logging_out_ends_the_session_on_the_server(email: str, client: TestClient) -> None:
    headers = {"X-Session-Id": make_account(email)}
    assert client.get("/auth/me", headers=headers).json() == {"email": email}
    assert client.post("/auth/logout", headers=headers).status_code == 204
    assert client.get("/auth/me", headers=headers).json()["detail"]["code"] == "no_session"


@needs_db
def test_logging_out_everywhere_ends_every_session(email: str, client: TestClient) -> None:
    first = make_account(email)
    second = accounts.log_in(email, PASSWORD)
    assert second is not None
    assert client.post("/auth/logout-all", headers={"X-Session-Id": first}).status_code == 204
    assert accounts.signed_in(first) is None and accounts.signed_in(second) is None


@pytest.mark.parametrize("path", ["/auth/logout", "/auth/logout-all"])
def test_logging_out_needs_a_session(path: str, client: TestClient) -> None:
    assert client.post(path).status_code == 401


@needs_db
@pytest.mark.parametrize(("column", "days"), [("last_used_at", 8), ("expires_at", 1)])
def test_a_session_ends_when_unused_and_when_old(email: str, column: str, days: int) -> None:
    session = make_account(email)
    age(session, column, days)
    assert accounts.signed_in(session) is None


@needs_db
def test_an_invite_works_once(email: str, client: TestClient) -> None:
    body = {"code": accounts.make_invite(), "email": email, "password": PASSWORD}
    assert client.post("/auth/invite", json=body).status_code == 200
    again = client.post("/auth/invite", json=body | {"email": f"other-{email}"})
    assert again.status_code == 400 and again.json()["detail"]["code"] == "bad_link"


@needs_db
def test_an_invite_stays_unused_when_the_email_has_an_account(email: str, client: TestClient) -> None:
    make_account(email)
    code = accounts.make_invite()
    taken = client.post("/auth/invite", json={"code": code, "email": email, "password": PASSWORD})
    assert taken.status_code == 409 and taken.json()["detail"]["code"] == "email_in_use"
    with connect(with_vectors=False) as conn:
        assert conn.execute("SELECT used_at FROM login_links WHERE code_hash = %s", (accounts.digest(code),)).fetchone() == (None,)


@needs_db
def test_an_ended_invite_is_refused(email: str) -> None:
    code = accounts.make_link("invite", None, -1)
    with pytest.raises(accounts.BadLink):
        accounts.accept_invite(code, email, PASSWORD)


@needs_db
def test_a_reset_changes_the_password_and_ends_every_session(email: str, client: TestClient) -> None:
    session = make_account(email)
    user_id = accounts.user_id_of(email)
    assert user_id is not None
    code = accounts.make_reset(user_id)
    weak = client.post("/auth/reset", json={"code": code, "password": "short"})
    assert weak.json()["detail"]["code"] == "weak_password"
    assert client.post("/auth/reset", json={"code": code, "password": "a new made-up password"}).status_code == 204
    assert accounts.signed_in(session) is None
    assert accounts.log_in(email, PASSWORD) is None
    assert accounts.log_in(email, "a new made-up password") is not None
    with pytest.raises(accounts.BadLink):
        accounts.reset_password(code, "one more made-up password")


@needs_db
def test_a_reset_ends_the_other_reset_links_of_that_user_only(email: str) -> None:
    other = f"other-{email}"
    make_account(email)
    make_account(other)
    try:
        user_id, other_id = accounts.user_id_of(email), accounts.user_id_of(other)
        assert user_id is not None and other_id is not None
        older, newer, someone_elses = accounts.make_reset(user_id), accounts.make_reset(user_id), accounts.make_reset(other_id)
        accounts.reset_password(newer, "a new made-up password")
        with pytest.raises(accounts.BadLink):
            accounts.reset_password(older, "one more made-up password")
        assert accounts.log_in(email, "a new made-up password") is not None
        accounts.reset_password(someone_elses, "a new made-up password")
    finally:
        with connect(with_vectors=False) as conn:
            conn.execute("DELETE FROM users WHERE email = %s", (other,))


@needs_db
def test_two_reset_links_used_at_the_same_moment_change_the_password_once(email: str) -> None:
    make_account(email)
    user_id = accounts.user_id_of(email)
    assert user_id is not None
    codes = [accounts.make_reset(user_id) for _ in range(2)]
    results: list[str] = []

    def use(code: str) -> None:
        try:
            accounts.reset_password(code, "a new made-up password")
            results.append("changed")
        except accounts.BadLink:
            results.append("refused")

    threads = [threading.Thread(target=use, args=(code,)) for code in codes]
    with connect(with_vectors=False) as conn:
        conn.execute("SELECT 1 FROM users WHERE id = %s FOR UPDATE", (user_id,))
        for thread in threads:
            thread.start()
        time.sleep(0.5)  # both are now waiting for the user's row
    for thread in threads:
        thread.join(timeout=5)
    assert sorted(results) == ["changed", "refused"]


@pytest.mark.parametrize(("path", "body"), [
    ("/auth/login", {"password": PASSWORD}),
    ("/auth/invite", {"code": PASSWORD, "email": "not an email", "password": PASSWORD}),
    ("/auth/invite", {"code": PASSWORD, "password": PASSWORD}),
    ("/auth/reset", {"code": PASSWORD}),
])
def test_a_refused_request_does_not_repeat_the_password_or_the_code(path: str, body: dict[str, str], client: TestClient) -> None:
    answer = client.post(path, json=body)
    assert answer.status_code == 422 and answer.json()["detail"][0]["msg"]
    assert PASSWORD not in answer.text


@needs_db
def test_the_commands_print_working_links_and_end_sessions(email: str, capsys: pytest.CaptureFixture[str]) -> None:
    accounts.main(["invite"])
    page, code = capsys.readouterr().out.strip().split("#")
    assert page == "http://localhost:5173/invite"
    session = accounts.accept_invite(code, email, PASSWORD)
    accounts.main(["reset", email])
    assert capsys.readouterr().out.startswith("http://localhost:5173/reset#")
    accounts.main(["end-sessions", email])
    assert accounts.signed_in(session) is None


@needs_db
def test_a_command_for_an_unknown_email_says_so(email: str) -> None:
    with pytest.raises(SystemExit, match="No account"):
        accounts.main(["reset", email])


def test_only_two_password_checks_run_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    running, most, lock = 0, 0, threading.Lock()

    def slow_check(password: bytes, stored: str) -> None:
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        time.sleep(0.05)
        with lock:
            running -= 1

    monkeypatch.setattr("app.core.accounts.Argon2id", MagicMock(verify_phc_encoded=slow_check))
    threads = [threading.Thread(target=accounts.password_matches, args=(PASSWORD, "stored")) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert most == 2


@needs_db
def test_ending_every_session_waits_for_a_log_in_under_way(email: str) -> None:
    make_account(email)
    user_id = accounts.user_id_of(email)
    assert user_id is not None
    ending = threading.Thread(target=accounts.end_sessions, args=(user_id,), daemon=True)
    with connect(with_vectors=False) as conn:
        conn.execute("SELECT 1 FROM users WHERE id = %s FOR UPDATE", (user_id,))  # what log_in does first
        ending.start()
        ending.join(timeout=0.5)
        assert ending.is_alive()
        late = accounts.start_session(conn, user_id)
    ending.join(timeout=5)
    assert not ending.is_alive()
    assert accounts.signed_in(late) is None


# ---------- whose journal a terminal program opens ----------

@pytest.mark.parametrize("email", [None, "", "  "])
def test_a_terminal_program_without_a_user_says_what_to_set(email: str | None) -> None:
    with pytest.raises(SystemExit, match="Set MCP_USER_EMAIL to the email of your account"):
        accounts.terminal_user(email, "MCP_USER_EMAIL")


@needs_db
def test_a_terminal_program_finds_the_account_or_stops(email: str) -> None:
    with pytest.raises(SystemExit, match="No account has the email in --user"):
        accounts.terminal_user(email, "--user")
    make_account(email)
    assert accounts.terminal_user(email.upper(), "--user") == accounts.user_id_of(email)


# ---------- moving one user's rows to another ----------

def save_rows(conn: psycopg.Connection, user: str, text_hash: str) -> None:
    """One row in every table that holds a user's data."""
    conn.execute("INSERT INTO notes (user_id, content_hash, text) VALUES (%s, %s, 'SECRET')", (user, text_hash))
    conn.execute("INSERT INTO documents (user_id, file_hash, file_path, original_name, page_count) VALUES (%s, %s, 'x', 'x', 1)", (user, text_hash))
    conn.execute("INSERT INTO query_log (request_id, feature, user_id) VALUES (gen_random_uuid(), 'agent', %s)", (user,))
    conn.execute("INSERT INTO write_requests (user_id, idempotency_key, tool, args_hash, status) VALUES (%s, gen_random_uuid(), 'addNote', 'x', 'done')", (user,))
    conn.execute("INSERT INTO proposals (user_id, key, conversation_id, tool, args, expires_at)"
                 " VALUES (%s, gen_random_uuid(), gen_random_uuid(), 'addNote', '{}', now())", (user,))
    conn.execute("INSERT INTO memory_facts (user_id, fact, content_hash, embedding, embed_model) VALUES (%s, 'SECRET', %s, %s::vector, 'x')",
                 (user, text_hash, str([0.0] * 768)))


def counts(user: str) -> dict[str, int]:
    found = {}
    with connect(with_vectors=False) as conn:
        for table in set(accounts.tables_with_a_user(conn)) - {accounts.AUDIT_TABLE}:  # its rows never move
            row = conn.execute(sql.SQL("SELECT count(*) FROM {} WHERE user_id = %s").format(sql.Identifier(table)), (user,)).fetchone()
            assert row is not None
            found[table] = int(row[0])
    return found


@pytest.fixture
def old_and_new(email: str) -> Iterator[tuple[str, str]]:
    make_account(email)
    new = accounts.user_id_of(email)
    assert new is not None
    old = f"test-{uuid.uuid4()}"
    yield old, new
    with connect(with_vectors=False) as conn:
        for table in set(accounts.tables_with_a_user(conn)) - {*accounts.LOGIN_TABLES, accounts.AUDIT_TABLE}:
            conn.execute(sql.SQL("DELETE FROM {} WHERE user_id = ANY(%s)").format(sql.Identifier(table)), ([old, new],))


@needs_db
def test_move_data_moves_every_table_and_prints_only_counts(
    old_and_new: tuple[str, str], email: str, capsys: pytest.CaptureFixture[str]
) -> None:
    old, new = old_and_new
    with connect(with_vectors=False) as conn:
        save_rows(conn, old, "one")
        save_rows(conn, f"{old}-other", "one")
    before = counts(old)
    data = {table: 1 for table in before if table not in accounts.LOGIN_TABLES}
    # A new table with a user_id fails here until save_rows fills it.
    assert {table: count for table, count in before.items() if count} == data
    accounts.main(["move-data", old, email])
    said = capsys.readouterr().out
    assert "  notes: 1\n" in said and "SECRET" not in said
    assert set(counts(old).values()) == {0}
    assert counts(new) == {**data, "sessions": 1, "login_links": 0}  # its own session, not a moved one
    try:
        assert counts(f"{old}-other") == before
    finally:
        accounts.move_data(f"{old}-other", old)  # so the fixture removes them


@needs_db
def test_a_move_that_can_not_finish_changes_nothing(old_and_new: tuple[str, str], email: str) -> None:
    old, new = old_and_new
    with connect(with_vectors=False) as conn:
        save_rows(conn, old, "same")
        conn.execute("INSERT INTO notes (user_id, content_hash, text) VALUES (%s, 'same', 'SECRET')", (new,))
    before = counts(old), counts(new)
    with pytest.raises(SystemExit, match="Nothing was moved: both users have the same row in notes") as stopped:
        accounts.main(["move-data", old, email])
    assert "SECRET" not in str(stopped.value) and (counts(old), counts(new)) == before


@pytest.mark.parametrize(("module", "argv", "setting"), [
    (chat, ["chat"], "--user"), (agent, ["agent", "How is my knee?"], "--user"), (measure_data, ["measure_data"], "--user"),
    (mcp_server, ["mcp_server"], "MCP_USER_EMAIL"),
])
def test_every_terminal_program_stops_without_a_user(
    module: ModuleType, argv: list[str], setting: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.argv", argv)
    monkeypatch.delenv("MCP_USER_EMAIL", raising=False)
    with pytest.raises(SystemExit, match=f"Set {setting} to the email of your account"):
        module.main()
