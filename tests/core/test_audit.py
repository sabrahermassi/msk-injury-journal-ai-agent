"""Each action in the list writes one audit row, in the change's own transaction, and no row holds text. Real Postgres."""

import os
import time
import uuid
from collections.abc import Iterator
from datetime import date

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.agent import facts, proposals
from app.api import app, remove_old_rows
from app.ask_notes import ingest
from app.ask_notes.delete_account import delete_account
from app.ask_notes.setup_db import setup_db
from app.core import accounts, audit, audit_report, query_log
from app.core.db import connect
from app.semantic_search.extraction.schema import Injury

pytestmark = [
    pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)"),
    pytest.mark.usefixtures("real_sessions"),
]
client = TestClient(app, base_url="http://localhost")
PASSWORD = "MARKED password"
Row = tuple[str, str | None, str]  # action, thing_id, result


@pytest.fixture
def email(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    setup_db()
    monkeypatch.setattr(ingest, "extract", lambda text: Injury(injury=None, body_part="knee", severity=4, cause=None, date=None))
    for module in (ingest, facts):
        monkeypatch.setattr(module, "embed_documents", lambda texts, model: [[1.0] + [0.0] * 767 for _ in texts])
    address = f"marked-{uuid.uuid4()}@example.com"
    yield address
    user = accounts.user_id_of(address)
    if user is None:
        return
    with connect(with_vectors=False) as conn:
        for table in ("notes", "memory_facts", "proposals"):
            conn.execute(f"DELETE FROM {table} WHERE user_id = %s", (user,))  # noqa: S608 - names from this test
        conn.execute("DELETE FROM users WHERE id = %s", (user,))
        conn.execute("SELECT delete_audit_of(%s)", (user,))


def make_account(email: str) -> tuple[str, str]:
    session = accounts.accept_invite(accounts.make_invite(), email, PASSWORD)
    return str(accounts.user_id_of(email)), session


def rows(user: str | None, thing: str | None = None) -> list[Row]:
    with connect(with_vectors=False) as conn:
        found = conn.execute(
            "SELECT action, thing_id, result, audit_log::text FROM audit_log"
            " WHERE user_id IS NOT DISTINCT FROM %s AND (%s::text IS NULL OR thing_id = %s) ORDER BY id", (user, thing, thing)
        ).fetchall()
    assert "marked" not in str(found).lower()
    return [(row[0], row[1], row[2]) for row in found]


def newest_id() -> int:
    with connect(with_vectors=False) as conn:
        row = conn.execute("SELECT coalesce(max(id), 0) FROM audit_log").fetchone()
    assert row is not None
    return int(row[0])


def test_the_account_actions(email: str) -> None:
    user, session = make_account(email)
    assert accounts.log_in(email, "MARKED wrong one") is None
    second = accounts.log_in(email, PASSWORD)
    accounts.log_out(session)
    accounts.log_out(session)  # already ended: nothing happened
    accounts.end_sessions(user)
    accounts.reset_password(accounts.make_reset(user), PASSWORD)
    accounts.main(["end-sessions", email])
    accounts.main(["move-data", f"test-{uuid.uuid4()}", email])
    assert second is not None and rows(user) == [
        ("invite_used", None, "ok"), ("login_failed", None, "refused"), ("login", None, "ok"), ("logout", None, "ok"),
        ("logout", None, "all"), ("owner_reset", None, "ok"), ("password_reset", None, "ok"),
        ("owner_end_sessions", None, "all"), ("owner_move_data", None, "ok"),
    ]


def test_an_unknown_email_and_an_invite_are_recorded_with_no_user(email: str) -> None:
    before = newest_id()
    assert accounts.log_in(email, PASSWORD) is None
    accounts.make_invite()
    with connect(with_vectors=False) as conn:
        found = conn.execute("SELECT user_id, action, audit_log::text FROM audit_log WHERE id > %s ORDER BY id", (before,)).fetchall()
    assert [row[:2] for row in found] == [(None, "login_failed"), (None, "owner_invite")] and email not in str(found)


@pytest.mark.parametrize("right", [True, False])
@pytest.mark.parametrize("meanwhile", ["reset", "deleted"])
def test_a_log_in_overtaken_by_a_reset_or_a_delete_is_recorded(
    email: str, monkeypatch: pytest.MonkeyPatch, meanwhile: str, right: bool
) -> None:
    user, _ = make_account(email)
    before = newest_id()

    def overtaken(password: str, stored: str) -> bool:
        monkeypatch.undo()
        if meanwhile == "reset":
            accounts.reset_password(accounts.make_reset(user), "MARKED new password")
        else:
            delete_account(user, PASSWORD)
        return right

    monkeypatch.setattr(accounts, "password_matches", overtaken)
    assert accounts.log_in(email, PASSWORD) is None
    with connect(with_vectors=False) as conn:
        found = conn.execute("SELECT user_id FROM audit_log WHERE id > %s AND action = 'login_failed'", (before,)).fetchall()
    assert found == [(user if meanwhile == "reset" else None,)]


def test_notes_and_facts(email: str) -> None:
    user, _ = make_account(email)
    note = ingest.ingest_note("MARKED knee note", "m", user).note_id
    ingest.ingest_note("MARKED knee note", "m", user)  # already there: nothing was saved
    ingest.fix_fields(note, ingest.NoteFields(body_part="MARKED", severity=1, note_date=None), user)
    ingest.delete_note(note, user)
    fact, _ = facts.save_fact("MARKED fact", "m", user)
    facts.save_fact("MARKED fact", "m", user)
    facts.forget_fact(fact, user)
    facts.forget_fact(fact, user)
    assert rows(user)[1:] == [
        ("note_saved", str(note), "ok"), ("fields_corrected", str(note), "ok"), ("note_deleted", str(note), "ok"),
        ("fact_saved", str(fact), "ok"), ("fact_deleted", str(fact), "ok"),
    ]


def test_confirm_and_cancel(email: str) -> None:
    user, _ = make_account(email)
    chat, first, second, third = (str(uuid.uuid4()) for _ in range(4))
    for key in (first, second, third):
        proposals.save(user, chat, key, "addNote", {"text": "MARKED"}, "MARKED question")
    proposals.remove(user, chat, first, "ran")
    proposals.remove(user, chat, second, lambda card: "cancelled")
    proposals.start(user, chat, third)
    proposals.remove(user, chat, third, lambda card: "left_pending" if card.running else "cancelled")
    proposals.remove(user, chat, third, "ran")  # already handled
    assert rows(user)[1:] == [("proposal_confirmed", first, "ran"), ("proposal_cancelled", second, "cancelled"),
                              ("proposal_cancelled", third, "left_pending")]


def test_a_deleted_account_leaves_one_row_with_no_user(email: str) -> None:
    user, session = make_account(email)
    deleted = client.post("/account/delete", json={"password": PASSWORD}, headers={"X-Session-Id": session})
    assert deleted.status_code == 204
    assert rows(user) == [] and rows(None, user) == [("account_deleted", user, "ok")]


def test_a_change_whose_row_cannot_be_saved_does_not_happen(email: str, monkeypatch: pytest.MonkeyPatch) -> None:
    user, _ = make_account(email)
    note = ingest.ingest_note("MARKED knee note", "m", user).note_id

    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("no row")

    monkeypatch.setattr(audit, "record", broken)
    with pytest.raises(RuntimeError):
        ingest.delete_note(note, user)
    assert ingest.get_note(note, user) is not None


def test_the_request_id_is_the_query_logs_or_one_for_the_request(email: str) -> None:
    user, session = make_account(email)
    with query_log.tracing("agent", user_id=user) as trace:
        ingest.ingest_note("MARKED one", "m", user)
    client.post("/auth/logout", headers={"X-Session-Id": session})
    found = audit_report.read_rows(user, None, None, 1)
    assert found[1][5] == str(trace.request_id)
    assert found[0][2] == "logout" and len({row[5] for row in found}) == 3


def test_the_service_starts_when_old_rows_cannot_be_deleted(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    def down(*args: object, **kwargs: object) -> None:
        raise psycopg.OperationalError("connection failed")

    monkeypatch.setattr(proposals, "connect", down)
    monkeypatch.setattr(audit, "connect", down)
    remove_old_rows()
    assert caplog.text.count("old rows not deleted: OperationalError") == 2


def test_the_owner_reads_50_rows_at_a_time(email: str, capsys: pytest.CaptureFixture[str]) -> None:
    user, _ = make_account(email)
    with connect(with_vectors=False) as conn:
        for number in range(50):
            audit.record(conn, "note_saved", user, number)
    capsys.readouterr()
    audit_report.main(["--user", email])
    first = capsys.readouterr().out.splitlines()
    audit_report.main(["--user", email, "--page", "2"])
    second = capsys.readouterr().out.splitlines()
    assert len(first) == 51 and first[-1] == "More rows: add --page 2" and "note_saved  49  ok" in first[0]
    assert len(second) == 1 and "invite_used" in second[0] and email not in str(first + second)
    audit_report.main(["--user", email, "--to", "2020-01-01"])
    assert capsys.readouterr().out == "No rows.\n"


@pytest.fixture
def in_paris(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "Europe/Paris")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.usefixtures("in_paris")
def test_the_dates_are_days_on_the_owners_computer(email: str, capsys: pytest.CaptureFixture[str]) -> None:
    user, _ = make_account(email)
    with connect(with_vectors=False) as conn:  # 00:30 on 2 December in Paris
        conn.execute("INSERT INTO audit_log (at, user_id, action, result, request_id) VALUES ('2026-12-01 23:30+00', %s, 'login', 'ok', %s)",
                     (user, uuid.uuid4()))
    day = date(2026, 12, 2)
    assert [row[2] for row in audit_report.read_rows(user, day, day, 1)] == ["login"]
    assert audit_report.read_rows(user, None, date(2026, 12, 1), 1) == []
    capsys.readouterr()
    audit_report.main(["--user", email, "--from", "2026-12-02", "--to", "2026-12-02"])
    assert capsys.readouterr().out.startswith("2026-12-02 00:30:00")
