"""The proposals table: a card survives a restart, is used once, and leaves no text behind. Real Postgres, fake agent and tool."""

import json
import os
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.agent import facts, proposals
from app.agent import router as agent_router
from app.agent.agent import AgentResult, PendingWrite
from app.agent.conversations import Conversations
from app.agent.proposals import Card
from app.agent.tools import Tool, ToolRegistry
from app.agent.writes import confirm_write
from app.api import app
from app.ask_notes.ingest import delete_note
from app.ask_notes.ingest_document import delete_document
from app.ask_notes.setup_db import setup_db
from app.core.db import connect
from tests.conftest import TEST_USER

# These tests need a real Postgres (docker compose up -d). Without DATABASE_URL they are skipped.
pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)")
client = TestClient(app, base_url="http://localhost")
TEXT = "MARKED knee text"


class NoteArgs(BaseModel):
    text: str


class Writes:
    def __init__(self) -> None:
        self.texts: list[str] = []

    def __call__(self, args: NoteArgs) -> str:
        self.texts.append(args.text)
        return "Saved your note."


@pytest.fixture
def writes(monkeypatch: pytest.MonkeyPatch) -> Iterator[Writes]:
    setup_db()
    saved = Writes()

    def registry(user_id: str) -> ToolRegistry:
        tools = ToolRegistry(user_id)
        tools.register(Tool("addNote", "Save a note.", NoteArgs, saved, writes=True))
        return tools

    def agent(question: str, tools: ToolRegistry, *, history: Sequence[Mapping[str, Any]], **_: object) -> AgentResult:
        pending = PendingWrite("addNote", {"text": TEXT}, str(uuid.uuid4()))
        return AgentResult("I can save this note.", "needs_confirmation", 1, pending=pending)

    monkeypatch.setattr(agent_router, "default_registry", registry)
    monkeypatch.setattr(agent_router, "run_agent", agent)
    monkeypatch.setattr(agent_router, "recall", lambda question, user_id: [])
    monkeypatch.setattr(agent_router, "conversations", Conversations())
    clean()
    yield saved
    clean()


def clean() -> None:
    with connect(with_vectors=False) as conn:
        conn.execute("DELETE FROM proposals WHERE user_id = %s", (TEST_USER,))
        conn.execute("DELETE FROM write_requests WHERE user_id = %s", (TEST_USER,))


def rows() -> list[tuple[str | None, str]]:
    with connect(with_vectors=False) as conn:
        found = conn.execute("SELECT question, args::text FROM proposals WHERE user_id = %s", (TEST_USER,)).fetchall()
    return [(row[0], row[1]) for row in found]


def propose() -> tuple[str, str]:
    chat = str(uuid.uuid4())
    response = client.post("/agent/stream", json={"conversation_id": chat, "question": f"Save: {TEXT}"})
    done = json.loads(response.text.strip().split("\n\n")[-1].removeprefix("data: "))
    return chat, done["pending"]["key"]


def decide(chat: str, key: str, decision: str = "confirm") -> Any:
    return client.post("/agent/confirm", json={"conversation_id": chat, "key": key, "decision": decision})


def restart(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_router, "conversations", Conversations())


def test_the_card_is_stored_and_saved_once_after_a_restart(writes: Writes, monkeypatch: pytest.MonkeyPatch) -> None:
    chat, key = propose()
    assert rows() == [(f"Save: {TEXT}", json.dumps({"text": TEXT}))]
    restart(monkeypatch)
    assert decide(chat, key).json() == {"message": "Saved your note.", "outcome": "ran"}
    assert writes.texts == [TEXT] and rows() == []
    assert decide(chat, key).status_code == 404


def test_two_confirms_at_the_same_moment_save_once(writes: Writes) -> None:
    chat, key = propose()
    together = threading.Barrier(2)
    answers: list[int] = []

    def confirm() -> None:
        together.wait()
        answers.append(decide(chat, key).status_code)

    threads = [threading.Thread(target=confirm) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert writes.texts == [TEXT] and 200 in answers and set(answers) <= {200, 404} and rows() == []


def test_cancel_leaves_no_row(writes: Writes) -> None:
    chat, key = propose()
    assert decide(chat, key, "cancel").json()["outcome"] == "cancelled"
    assert writes.texts == [] and rows() == []


def test_another_user_cannot_use_or_remove_the_card(writes: Writes) -> None:
    chat, key = propose()
    assert proposals.start("test-other-user", chat, key) is None
    assert proposals.remove("test-other-user", chat, key, "ran") is None
    assert len(rows()) == 1


def test_an_expired_card_is_refused_and_then_deleted(writes: Writes) -> None:
    chat, key = propose()
    with connect(with_vectors=False) as conn:
        conn.execute("UPDATE proposals SET expires_at = now() WHERE user_id = %s", (TEST_USER,))
    for decision in ("confirm", "cancel"):
        answer = decide(chat, key, decision)
        assert (answer.status_code, answer.json()) == (404, {"detail": agent_router.CARD_GONE})
    proposals.delete_expired()
    assert writes.texts == [] and rows() == []


def test_a_new_card_removes_the_expired_ones(writes: Writes) -> None:
    propose()
    with connect(with_vectors=False) as conn:
        conn.execute("UPDATE proposals SET expires_at = now() WHERE user_id = %s", (TEST_USER,))
    propose()
    assert len(rows()) == 1


def test_cancel_while_a_confirm_runs_does_not_say_not_saved(writes: Writes) -> None:
    chat, key = propose()
    assert proposals.start(TEST_USER, chat, key) is not None  # a Confirm that has not finished
    assert decide(chat, key, "cancel").json()["outcome"] == "left_pending"


@pytest.mark.parametrize(("tool", "outcome"), [("addNote", "left_pending"), ("askDatabase", "cancelled")])
def test_the_audit_row_of_a_cancel_says_what_the_user_was_told(writes: Writes, tool: str, outcome: str) -> None:
    chat, key = str(uuid.uuid4()), str(uuid.uuid4())
    proposals.save(TEST_USER, chat, key, tool, {}, None)
    proposals.start(TEST_USER, chat, key)
    assert decide(chat, key, "cancel").json()["outcome"] == outcome
    with connect(with_vectors=False) as conn:
        found = conn.execute("SELECT action, result FROM audit_log WHERE thing_id = %s", (key,)).fetchall()
    assert found == [("proposal_cancelled", outcome)]


def test_a_cancel_during_a_save_still_leaves_a_confirmed_row(writes: Writes, monkeypatch: pytest.MonkeyPatch) -> None:
    chat, key = propose()

    def cancelled_while_saving(pending: PendingWrite, registry: ToolRegistry) -> Any:
        result = confirm_write(pending, registry)
        assert decide(chat, key, "cancel").json()["outcome"] == "left_pending"
        return result

    monkeypatch.setattr(agent_router, "confirm_write", cancelled_while_saving)
    assert decide(chat, key).json()["outcome"] == "ran"
    proposals.record_confirmed(TEST_USER, key, "replayed")  # a second Confirm adds nothing
    with connect(with_vectors=False) as conn:
        found = conn.execute("SELECT action, result FROM audit_log WHERE thing_id = %s ORDER BY id", (key,)).fetchall()
    assert found == [("proposal_cancelled", "left_pending"), ("proposal_confirmed", "ran")]


def test_a_failed_confirm_unmarks_only_its_own_mark(writes: Writes) -> None:
    chat, key = propose()
    first = proposals.start(TEST_USER, chat, key)
    second = proposals.start(TEST_USER, chat, key)
    assert first is not None and second is not None and (first.running, second.running) == (False, True)
    proposals.stop(TEST_USER, key)
    assert proposals.start(TEST_USER, chat, key) == Card("addNote", {"text": TEXT}, f"Save: {TEXT}", False)


def made_up_row(user_id: str, kind: str) -> int:
    queries = {
        "note": "INSERT INTO notes (user_id, content_hash, text) VALUES (%s, %s, 'made up') RETURNING id",
        "document": "INSERT INTO documents (user_id, file_hash, file_path, original_name, page_count)"
                    " VALUES (%s, %s, 'made-up', 'made-up.pdf', 1) RETURNING id",
        "fact": "INSERT INTO memory_facts (user_id, fact, content_hash, embedding, embed_model)"
                " VALUES (%s, 'made up', %s, array_fill(1, ARRAY[768])::vector, 'm') RETURNING id",
    }
    with connect(with_vectors=False) as conn:
        row = conn.execute(queries[kind], (user_id, uuid.uuid4().hex * 2)).fetchone()
    assert row is not None
    return int(row[0])


@pytest.mark.parametrize("kind, delete", [("note", delete_note), ("document", delete_document), ("fact", facts.forget_fact)])
def test_a_real_delete_clears_this_users_stored_question_and_keeps_the_card(
        writes: Writes, kind: str, delete: Callable[[int, str], bool]) -> None:
    chat, key = propose()
    other = "test-other-user"
    proposals.save(other, chat, str(uuid.uuid4()), "addNote", {"text": TEXT}, "Theirs")
    assert not delete(made_up_row(other, kind), TEST_USER)  # not this user's: nothing is cleared
    assert delete(made_up_row(TEST_USER, kind), TEST_USER)
    assert rows() == [(None, json.dumps({"text": TEXT}))]
    with connect(with_vectors=False) as conn:
        theirs = conn.execute("SELECT question FROM proposals WHERE user_id = %s", (other,)).fetchall()
        for table in ("proposals", "notes", "documents", "memory_facts"):
            conn.execute(f"DELETE FROM {table} WHERE user_id = %s", (other,))  # noqa: S608 - names from this test
    assert theirs == [("Theirs",)]
    assert decide(chat, key).json()["outcome"] == "ran"


def test_cancel_sees_a_write_claim_even_when_the_mark_is_gone(writes: Writes) -> None:
    chat, key = propose()
    with connect(with_vectors=False) as conn:
        conn.execute("INSERT INTO write_requests (user_id, idempotency_key, tool, args_hash, status)"
                     " VALUES (%s, %s, 'addNote', 'x', 'running')", (TEST_USER, key))
    assert decide(chat, key, "cancel").json()["outcome"] == "left_pending"
