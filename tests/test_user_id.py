"""Two users never see each other's data, and a call that forgets the user can't silently mean "demo"."""

import ast
import json
import logging
import os
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import psycopg
import pytest

from fastapi.testclient import TestClient

from app.agent import facts
from app.agent import router as agent_router
from app.agent.agent import AgentResult, PausedRun, PendingWrite
from app.agent import proposals
from app.agent.conversations import Conversations
from app.agent.database import UnsafeQueryError, connect_reader, known_body_parts, run_query
from app.agent.tools import ToolRegistry, default_registry
from app.agent.writes import confirm_write
from app.api import app
from app.ask_notes import answer, ingest
from app.ask_notes.setup_db import setup_db
from app.core import accounts
from app.core.db import connect
from app.journal.notes import body_parts, journal_notes, timeline
from app.semantic_search.extraction.schema import Injury

APP = Path(__file__).parents[1] / "app"
MODEL = "nomic-embed-text"
SAME = [1.0] + [0.0] * 767  # every text means the same, so only the user filter can keep two users apart
needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)")


# ---------- no default user ----------

def default_users(source: str) -> list[str]:
    """Each user_id with "demo" as its default: in a function, a lambda or a class."""
    found = []
    for node in ast.walk(ast.parse(source)):
        pairs: list[tuple[str, ast.expr | None]] = []
        if isinstance(node, ast.arguments):
            positional = [*node.posonlyargs, *node.args]
            pairs += [(arg.arg, value) for arg, value in zip(reversed(positional), reversed(node.defaults), strict=False)]
            pairs += [(arg.arg, value) for arg, value in zip(node.kwonlyargs, node.kw_defaults, strict=True)]
        elif isinstance(node, ast.ClassDef):
            pairs += [(line.target.id, line.value) for line in node.body
                      if isinstance(line, ast.AnnAssign) and isinstance(line.target, ast.Name)]
        for name, value in pairs:
            if name == "user_id" and value is not None and any(
                    isinstance(part, ast.Constant) and part.value == "demo" for part in ast.walk(value)):
                found.append(f"line {value.lineno}")
    return found


def test_no_function_or_class_in_app_has_a_default_user() -> None:
    found = [f"{path.relative_to(APP.parent)} {where}" for path in sorted(APP.rglob("*.py"))
             for where in default_users(path.read_text(encoding="utf-8"))]
    assert not found, f"Remove the default, and let the caller pass the user: {found}"


@pytest.mark.parametrize("code", [
    'def f(user_id: str = "demo"): ...',
    'def f(a, user_id="demo", b=1): ...',
    'async def f(*, user_id: str = "demo"): ...',
    'f = lambda user_id="demo": user_id',
    'class A:\n    user_id: str = "demo"',
    'class A:\n    user_id: str = field(default="demo")',
])
def test_a_default_user_is_found(code: str) -> None:
    assert len(default_users(code)) == 1


@pytest.mark.parametrize("code", [
    "def f(user_id: str): ...", "def f(user_id: str = EVAL_USER): ...", 'def f(name="demo", *, user_id): ...', "class A:\n    user_id: str",
])
def test_a_required_user_or_an_eval_user_passes(code: str) -> None:
    assert default_users(code) == []


# ---------- the agent's tools ----------

def test_the_model_never_sees_or_picks_a_user() -> None:
    arguments = {schema["function"]["name"]: sorted(schema["function"]["parameters"]["properties"])
                 for schema in default_registry("ann").schemas()}
    assert arguments == {
        "calculator": ["a", "b", "op"], "searchNotes": ["body_part", "min_severity", "query"], "askNotes": ["question"],
        "addNote": ["text"], "rememberFact": ["fact"], "askDatabase": ["confidence", "sql"], "askUser": ["question"],
    }
    assert default_registry("ann").schemas() == default_registry("ben").schemas()
    with pytest.raises(ValueError, match="user_id"):
        default_registry("ann").check("searchNotes", {"query": "knee", "user_id": "ben"})


def confirm(registry: ToolRegistry, tool: str, key: str | None = None, **arguments: str) -> str:
    return confirm_write(PendingWrite(tool, arguments, key or str(uuid.uuid4())), registry).message


@pytest.fixture
def two_users(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, str]]:
    """Two users of this test only, with fake models. Their rows are deleted afterwards."""
    monkeypatch.setenv("EMBED_MODEL", MODEL)
    monkeypatch.setattr(ingest, "extract", lambda text: Injury(injury=None, body_part="knee", severity=4, cause=None, date=None))
    monkeypatch.setattr(ingest, "embed_documents", lambda texts, model: [SAME for _ in texts])
    monkeypatch.setattr(facts, "embed_documents", lambda texts, model: [SAME for _ in texts])
    monkeypatch.setattr(facts, "embed_query", lambda text, model: SAME)
    monkeypatch.setattr("app.ask_notes.retrieve.embed_query", lambda text, model: SAME)
    monkeypatch.setattr("app.rag_evals.cross_encoder.load_scorer", lambda model_id: lambda pairs: [1.0 for _ in pairs])
    setup_db()
    users = (f"test-{uuid.uuid4()}", f"test-{uuid.uuid4()}")
    yield users
    with connect(with_vectors=False) as conn:
        conn.execute("DELETE FROM notes WHERE user_id = ANY(%s)", (list(users),))
        conn.execute("DELETE FROM memory_facts WHERE user_id = ANY(%s)", (list(users),))
        conn.execute("DELETE FROM proposals WHERE user_id = ANY(%s)", (list(users),))
        conn.execute("DELETE FROM write_requests WHERE user_id = ANY(%s)", (list(users),))


@needs_db
def test_a_note_saved_for_one_user_is_never_found_by_the_other(two_users: tuple[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    ann, ben = (default_registry(user) for user in two_users)
    assert confirm(ann, "addNote", text="My knee hurt on the stairs.") == "Saved your note."
    assert ben.run("searchNotes", {"query": "knee"}) == "No matching notes."
    assert confirm(ben, "addNote", text="My knee hurt while swimming.") == "Saved your note."

    prompts: list[str] = []

    def not_found(messages: list[dict[str, str]], model: str | None = None) -> str:
        prompts.append(messages[-1]["content"])
        return json.dumps({"found": False, "answer": "", "quotes": []})

    monkeypatch.setattr(answer, "check_question", lambda question, model: "in_scope")
    monkeypatch.setattr(answer, "chat", not_found)
    for registry in (ann, ben):
        prompts.append(registry.run("searchNotes", {"query": "knee"}))
        registry.run("askNotes", {"question": "How did my knee hurt?"})
    ann_list, ann_prompt, ben_list, ben_prompt = prompts
    assert all("stairs" in text and "swimming" not in text for text in (ann_list, ann_prompt))
    assert all("swimming" in text and "stairs" not in text for text in (ben_list, ben_prompt))


@needs_db
def test_another_users_note_can_not_be_opened_changed_or_deleted(two_users: tuple[str, str]) -> None:
    ann, ben = two_users
    note_id = ingest.ingest_note("My knee hurt on the stairs.", MODEL, ann).note_id
    fields = ingest.NoteFields(body_part="ankle", severity=1, note_date=None)
    assert ingest.get_note(note_id, ben) is None and ingest.fix_fields(note_id, fields, ben) is None
    assert not ingest.delete_note(note_id, ben)
    kept = ingest.get_note(note_id, ann)
    assert kept is not None and kept.body_part == "knee"


@needs_db
def test_a_fact_is_recalled_listed_and_deleted_only_by_its_own_user(two_users: tuple[str, str], caplog: pytest.LogCaptureFixture) -> None:
    ann, ben = two_users
    assert confirm(default_registry(ann), "rememberFact", fact="I am left-handed") == "Remembered."
    assert facts.recall_facts("Which hand do I use?", MODEL, ben) == [] and facts.list_facts(ben) == []
    (fact,) = facts.recall_facts("Which hand do I use?", MODEL, ann)
    assert fact.text == "I am left-handed" and not facts.forget_fact(fact.id, ben)
    assert facts.list_facts(ann) == [fact]  # still there

    with caplog.at_level(logging.INFO):
        assert facts.forget_fact(fact.id, ann)
    assert f"fact {fact.id} deleted" in caplog.text and "left-handed" not in caplog.text
    assert facts.list_facts(ann) == [] and facts.recall_facts("Which hand do I use?", MODEL, ann) == []


@needs_db
def test_the_same_key_from_two_users_saves_once_for_each(two_users: tuple[str, str]) -> None:
    """The claim and the save are for the same user: one user's key never blocks or replays the other's save."""
    key = str(uuid.uuid4())
    for user in two_users:
        assert confirm(default_registry(user), "rememberFact", key, fact="I am left-handed") == "Remembered."
        assert [fact.text for fact in facts.list_facts(user)] == ["I am left-handed"]
    with connect(with_vectors=False) as conn:
        rows = conn.execute("SELECT user_id FROM write_requests WHERE idempotency_key = %s", (key,)).fetchall()
    assert sorted(row[0] for row in rows) == sorted(two_users)


@needs_db
def test_a_deleted_note_is_gone_from_search_and_the_timeline_and_can_be_saved_again(
    two_users: tuple[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    ann, _ = two_users
    text = "My knee hurt on the stairs."
    note_id = ingest.ingest_note(text, MODEL, ann).note_id
    ingest.fix_fields(note_id, ingest.NoteFields(body_part="knee", severity=4, note_date=date(2026, 4, 3)), ann)
    search = default_registry(ann)
    assert "stairs" in search.run("searchNotes", {"query": "knee"}) and len(timeline(ann)) == 1

    with caplog.at_level(logging.INFO):
        assert ingest.delete_note(note_id, ann)
    assert f"note {note_id} deleted" in caplog.text and "stairs" not in caplog.text
    with connect(with_vectors=False) as conn:
        assert conn.execute("SELECT count(*) FROM chunks WHERE note_id = %s", (note_id,)).fetchone() == (0,)
    assert search.run("searchNotes", {"query": "knee"}) == "No matching notes."
    assert timeline(ann) == [] and body_parts(ann) == [] and journal_notes(ann) == [] and ingest.get_note(note_id, ann) is None
    assert not ingest.delete_note(note_id, ann)  # already gone

    again = ingest.ingest_note(text, MODEL, ann)
    assert again.created and again.note_id != note_id



# ---------- askDatabase: the model writes the SQL, so the database itself keeps the users apart ----------

needs_reader = pytest.mark.skipif(not os.environ.get("READER_DATABASE_URL"), reason="needs READER_DATABASE_URL (use --env-file .env.test)")
ALL_TEXTS = "SELECT text FROM journal"


@pytest.fixture
def ann_wrote(two_users: tuple[str, str]) -> tuple[str, str]:
    """Ann has one note, about her knee. Ben has none."""
    ingest.ingest_note("My knee hurt on the stairs.", MODEL, two_users[0])
    return two_users


@needs_db
@needs_reader
def test_ask_database_reads_only_the_notes_of_the_user_who_asks(ann_wrote: tuple[str, str]) -> None:
    ann, ben = ann_wrote
    assert run_query(ALL_TEXTS, ann).rows == [("My knee hurt on the stairs.",)] and known_body_parts(ann) == ["knee"]
    assert run_query(ALL_TEXTS, ben).rows == [] and known_body_parts(ben) == []
    for user, sees_it in ((ann, True), (ben, False)):
        tools = default_registry(user)
        assert ("stairs" in tools.run("askDatabase", {"sql": ALL_TEXTS, "confidence": "high"})) is sees_it
        shown = confirm_write(PendingWrite("askDatabase", {"sql": ALL_TEXTS, "confidence": "low"}, "k", writes=False), tools)
        assert ("stairs" in f"{shown}") is sees_it
        assert ("knee" in tools.run("askDatabase", {"sql": f"{ALL_TEXTS} WHERE severity = 10", "confidence": "high"})) is sees_it


@needs_db
@needs_reader
def test_no_user_set_means_no_notes(ann_wrote: tuple[str, str]) -> None:
    with connect_reader() as conn:
        assert conn.execute("SELECT count(*) FROM journal").fetchone() == (0,)
    assert run_query(ALL_TEXTS, "").rows == run_query(ALL_TEXTS, f"{ann_wrote[1]}' OR 'a' = 'a").rows == []


@needs_db
@needs_reader
@pytest.mark.parametrize("attack", [
    "SELECT text, set_config('app.user_id', '{ann}', true) AS u FROM journal",
    "SELECT text FROM journal WHERE (SELECT set_config('app.user_id', '{ann}', true)) IS NOT NULL",
    "WITH s AS MATERIALIZED (SELECT set_config('app.user_id', '{ann}', true) AS u) SELECT text FROM s, journal",
    "SELECT query_to_xml('SELECT set_config(''app.user_id'', ''{ann}'', true)', true, false, '') AS x",
    "SELECT query_to_xml('SET LOCAL app.user_id = ''{ann}''', true, false, '') AS x",
])
def test_the_models_sql_can_not_switch_to_another_user(attack: str, ann_wrote: tuple[str, str]) -> None:
    ann, ben = ann_wrote
    run_query(ALL_TEXTS, ben)  # an ordinary query of Ben's runs
    # The database refuses it even with none of our checks in between.
    with connect_reader() as conn, pytest.raises(psycopg.Error):
        conn.execute(attack.format(ann=ann)).fetchall()
    with pytest.raises(UnsafeQueryError):
        run_query(attack.format(ann=ann), ben)


@needs_db
@needs_reader
@pytest.mark.parametrize("spy", [
    "SELECT query AS q FROM pg_stat_get_activity(NULL)",
    "SELECT query_to_xml('SELECT query FROM pg_stat_activity', true, false, '') AS q",
])
def test_a_query_of_another_user_can_not_be_read_while_it_runs(spy: str, two_users: tuple[str, str]) -> None:
    """Every user's query runs as the same database user, and Postgres shows a database user its own running queries."""
    ann, ben = two_users
    with connect_reader() as running:
        running.execute("SELECT 'searched for a private word'")  # stays open, as Ann's query
        assert "private word" not in f"{run_query(spy, ben).rows}"


@needs_db
@needs_reader
@pytest.mark.parametrize("attack", [
    "SELECT pg_terminate_backend({pid}) AS x",
    "SELECT pg_cancel_backend({pid}) AS x",
    "SELECT query_to_xml('SELECT pg_terminate_backend({pid})', true, false, '') AS x",
])
def test_a_query_of_another_user_can_not_be_stopped(attack: str, two_users: tuple[str, str]) -> None:
    with connect_reader() as running:  # Ann's query
        with pytest.raises(UnsafeQueryError, match="not allowed"):
            run_query(attack.format(pid=running.info.backend_pid), two_users[1])
        assert running.execute("SELECT 1").fetchone() == (1,)


@needs_db
@needs_reader
def test_a_query_can_not_take_locks_that_all_users_share(two_users: tuple[str, str]) -> None:
    """About 13,000 of them fill Postgres's lock table, and then nobody can connect."""
    with connect(with_vectors=False, admin=True) as conn:
        locks = [row[0] for row in conn.execute("SELECT oid::regprocedure::text FROM pg_proc WHERE proname ~ 'advisory.*lock'"
                                                " AND proname !~ 'unlock' ORDER BY 1")]
    assert len(locks) == 16
    for lock in locks:
        call = lock.replace("bigint", "1").replace("integer,integer", "1, 1")
        for attack in (f"SELECT {call}::text AS x", f"SELECT query_to_xml('SELECT {call}', true, false, '') AS x"):
            with pytest.raises(UnsafeQueryError, match="not allowed"):
                run_query(attack, two_users[1])


# ---------- two logged-in users, through the routes ----------

@pytest.fixture
def two_logins(two_users: tuple[str, str], real_sessions: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, TestClient]]:
    """Ann and Ben, each with an account and a browser. Only the session says who is asking."""
    monkeypatch.setattr(agent_router, "conversations", Conversations())
    browsers = []
    with connect(with_vectors=False) as conn:
        for user in two_users:
            conn.execute("INSERT INTO users (id, email) VALUES (%s, %s)", (user, f"{user}@example.com"))
            browsers.append(TestClient(app, base_url="http://localhost", headers={"X-Session-Id": accounts.start_session(conn, user)}))
    yield browsers[0], browsers[1]
    with connect(with_vectors=False) as conn:
        conn.execute("DELETE FROM documents WHERE user_id = ANY(%s)", (list(two_users),))
        conn.execute("DELETE FROM users WHERE id = ANY(%s)", (list(two_users),))


@needs_db
def test_a_logged_in_user_reaches_only_their_own_notes_and_facts(two_logins: tuple[TestClient, TestClient], two_users: tuple[str, str]) -> None:
    ann, ben = two_logins
    note = f"/notes/{ann.post('/notes', json={'text': 'My knee hurt on the stairs.'}).json()['note_id']}"
    fields = {"body_part": "knee", "severity": 4, "note_date": "2026-04-03"}
    assert ann.put(f"{note}/fields", json=fields).status_code == 200
    confirm(default_registry(two_users[0]), "rememberFact", fact="I am left-handed")
    (fact,) = ann.get("/facts").json()["facts"]

    lists = [("POST", "/journal", {}), ("POST", "/journal", {"query": "knee"}), ("GET", "/journal/body-parts", None),
             ("GET", "/journal/timeline", None), ("GET", "/journal/summary", None), ("GET", "/facts", None)]
    for method, path, body in lists:
        assert "nee" in ann.request(method, path, json=body).text or path == "/facts"
        assert "nee" not in ben.request(method, path, json=body).text and "left-handed" not in ben.request(method, path, json=body).text
    assert ben.get(note).status_code == ben.put(f"{note}/fields", json=fields).status_code == ben.delete(note).status_code == 404
    assert ben.delete(f"/facts/{fact['id']}").status_code == 404
    assert ann.get(note).json()["text"] == "My knee hurt on the stairs." and len(ann.get("/facts").json()["facts"]) == 1


@needs_db
def test_a_logged_in_user_reaches_only_their_own_pdfs(two_logins: tuple[TestClient, TestClient], two_users: tuple[str, str]) -> None:
    ann, ben = two_logins
    with connect(with_vectors=False) as conn:
        row = conn.execute(
            "INSERT INTO documents (user_id, file_hash, file_path, original_name, page_count) VALUES (%s, %s, %s, 'knee.pdf', 1) RETURNING id",
            (two_users[0], "0" * 64, "made-up.pdf"),
        ).fetchone()
    assert row is not None
    document = f"/documents/{row[0]}"
    fields = dict.fromkeys(("doc_date", "doctor", "clinic", "diagnosis", "medications", "follow_ups", "body_part", "doc_type"))
    assert len(ann.get("/documents").json()["documents"]) == 1 and ben.get("/documents").json() == {"documents": []}
    unknown = {"detail": "Document not found."}
    for answer in (ben.get(f"{document}/file"), ben.put(f"{document}/fields", json=fields), ben.delete(document)):
        assert (answer.status_code, answer.json()) == (404, unknown)
    assert ann.put(f"{document}/fields", json=fields).status_code == 200  # still there


@needs_db
def test_another_users_chat_id_is_an_unknown_one(two_logins: tuple[TestClient, TestClient], two_users: tuple[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Ben sends Ann's chat id: no memory, no waiting question, no proposal. Ann's chat does not change."""
    ann, ben = two_logins
    chat_id, key = str(uuid.uuid4()), str(uuid.uuid4())
    chat = agent_router.conversations.get(two_users[0], chat_id)
    chat.memory.summary = "About a knee."
    chat.paused = question = PausedRun("How bad was it?", [], 1)
    proposals.save(two_users[0], chat_id, key, "addNote", {"text": "My knee hurt."}, "Save it")
    seen: list[object] = []

    def run_agent(question: str, registry: ToolRegistry, *, history: object, resume: object, **_: object) -> AgentResult:
        seen.extend([registry.user_id, history, resume])
        return AgentResult("42", "answered", 1)

    monkeypatch.setattr(agent_router, "run_agent", run_agent)
    monkeypatch.setattr(agent_router, "recall", lambda question, user_id: [])
    assert ben.post("/agent/stream", json={"conversation_id": chat_id, "question": "My knee"}).status_code == 200
    assert seen == [two_users[1], [], None]
    assert ben.post("/agent/confirm", json={"conversation_id": chat_id, "key": key, "decision": "confirm"}).status_code == 404
    confirm(default_registry(two_users[1]), "rememberFact", fact="I am left-handed")
    (fact,) = ben.get("/facts").json()["facts"]
    assert ben.delete(f"/facts/{fact['id']}").status_code == 204  # Ben's delete forgets Ben's chats and questions only
    assert chat.memory.summary == "About a knee." and chat.paused is question
    card = proposals.remove(two_users[0], chat_id, key, "ran")
    assert card is not None and card.question == "Save it"
