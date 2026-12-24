"""Two users never see each other's data, and a call that forgets the user can't silently mean "demo"."""

import ast
import json
import logging
import os
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest

from app.agent import facts
from app.agent.agent import PendingWrite
from app.agent.tools import ToolRegistry, default_registry
from app.agent.writes import confirm_write
from app.ask_notes import answer, ingest
from app.ask_notes.setup_db import setup_db
from app.core.db import connect
from app.core.users import ONLY_USER
from app.journal.notes import body_parts, journal_notes, timeline
from app.semantic_search.extraction.schema import Injury

APP = Path(__file__).parents[1] / "app"
MODEL = "nomic-embed-text"
SAME = [1.0] + [0.0] * 767  # every text means the same, so only the user filter can keep two users apart
needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (use --env-file .env.test, see README.md)")


# ---------- no default user ----------

def default_users(source: str) -> list[str]:
    """Each user_id with "demo" or ONLY_USER as its default: in a function, a lambda or a class."""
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
                    (isinstance(part, ast.Constant) and part.value == ONLY_USER)
                    or (isinstance(part, ast.Name) and part.id == "ONLY_USER")
                    or (isinstance(part, ast.Attribute) and part.attr == "ONLY_USER") for part in ast.walk(value)):
                found.append(f"line {value.lineno}")
    return found


def test_no_function_or_class_in_app_has_a_default_user() -> None:
    found = [f"{path.relative_to(APP.parent)} {where}" for path in sorted(APP.rglob("*.py"))
             for where in default_users(path.read_text(encoding="utf-8"))]
    assert not found, f"Remove the default, and let the caller pass the user: {found}"


@pytest.mark.parametrize("code", [
    'def f(user_id: str = "demo"): ...',
    'def f(a, user_id="demo", b=1): ...',
    'async def f(*, user_id: str = ONLY_USER): ...',
    'def f(user_id: str = users.ONLY_USER): ...',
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
