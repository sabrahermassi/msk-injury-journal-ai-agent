"""Postgres can't be reached: every path says so with one clear message, and nothing else is mistaken for it.
Fake model. No database: the connections go to a port where nothing listens, or to a fake one."""

import json
import logging
import socket
import uuid
from collections.abc import Callable
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from ollama import Message  # noqa: TID251 - the type of a message

from app.agent import agent, chat, database, hybrid
from app.agent import router as agent_router
from app.agent.agent import run_agent
from app.ask_notes.input_check import CRISIS, MEDICAL
from app.agent.database import UnsafeQueryError, run_query
from app.agent.hybrid import Decision, run_hybrid
from app.agent.tools import SearchNotesArgs, Tool, ToolRegistry
from app.api import app
from app.core import llm
from app.core.db import DATABASE_DOWN, connect, is_database_down

client = TestClient(app, base_url="http://localhost", raise_server_exceptions=False)
SECRET = "connection to 10.0.0.9 as injury failed"
LOST = psycopg.OperationalError(SECRET)
SLOW = [psycopg.errors.QueryCanceled(SECRET), psycopg.errors.LockNotAvailable(SECRET)]


@pytest.fixture
def no_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both database URLs point at a port where nothing listens."""
    with socket.socket() as s:  # find a free port, then close it: a connection is refused at once
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    for name in ("DATABASE_URL", "READER_DATABASE_URL"):
        monkeypatch.setenv(name, f"postgresql://someone:secret@127.0.0.1:{port}/injury_test")


def failing(error: BaseException) -> Callable[..., Any]:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise error

    return fail


# ---------- the check ----------

@pytest.mark.parametrize("error", [LOST, psycopg.errors.AdminShutdown(), psycopg.errors.CannotConnectNow(),
                                   psycopg.errors.ConnectionFailure(), psycopg.errors.ConnectionTimeout()])
def test_a_failed_or_lost_connection_is_database_down(error: Exception) -> None:
    assert is_database_down(error)


@pytest.mark.parametrize("error", [*SLOW, psycopg.errors.UndefinedColumn(), psycopg.errors.DiskFull(), RuntimeError("x"),
                                   ConnectionError("Ollama")])
def test_any_other_error_is_not(error: Exception) -> None:
    assert not is_database_down(error)


def test_a_real_failed_connection_is_database_down(no_postgres: None) -> None:
    with pytest.raises(psycopg.OperationalError) as failed:
        connect()
    assert is_database_down(failed.value)


# ---------- the endpoints ----------

def test_a_route_answers_503_with_the_message_only(no_postgres: None, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        response = client.get("/journal/body-parts")
    assert (response.status_code, response.json()) == (503, {"detail": DATABASE_DOWN})
    assert "OperationalError" in caplog.text and "127.0.0.1" not in caplog.text  # the type, never the text


def test_the_503_keeps_the_request_id() -> None:
    from starlette.requests import Request

    from app.api import database_unavailable

    request = Request({"type": "http", "state": {"request_id": "abc"}})
    assert database_unavailable(request, psycopg.OperationalError(SECRET)).headers["X-Request-ID"] == "abc"


@pytest.mark.parametrize("error", SLOW)
def test_a_slow_query_or_a_lock_wait_stays_a_500(error: Exception, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.journal.router.body_parts", failing(error))
    response = client.get("/journal/body-parts")
    assert response.status_code == 500 and DATABASE_DOWN not in response.text


# ---------- a question ----------

ASK_DATABASE = {"sql": "SELECT count(*) AS notes FROM journal", "confidence": "high"}


def model_calls(monkeypatch: pytest.MonkeyPatch, tool: str, arguments: dict[str, Any]) -> list[Any]:
    """A fake model that asks for one tool, then answers. Returns the messages of each call."""
    seen: list[Any] = []

    def reply(messages: Any, tools: Any, *args: Any, **kwargs: Any) -> Message:
        seen.append([dict(m) for m in messages])
        if len(seen) > 1:
            return Message(role="assistant", content="I could not look that up.")
        return Message(role="assistant", content="", tool_calls=[
            Message.ToolCall(function=Message.ToolCall.Function(name=tool, arguments=arguments))])

    monkeypatch.setattr(llm, "chat_with_tools_stream", reply)
    monkeypatch.setattr(agent_router, "recall", lambda question, user_id: [])
    monkeypatch.setenv("AGENT_ROUTER", "agent")
    return seen


def stream(question: str) -> list[dict[str, Any]]:
    response = client.post("/agent/stream", json={"conversation_id": str(uuid.uuid4()), "question": question})
    return [json.loads(line.removeprefix("data: ")) for line in response.text.splitlines() if line.startswith("data: ")]


def test_a_tool_that_cannot_connect_ends_the_run_with_the_message(no_postgres: None, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = model_calls(monkeypatch, "askDatabase", ASK_DATABASE)
    events = stream("How many notes do I have?")
    assert events[-1] == {"type": "error", "message": DATABASE_DOWN}
    assert len(seen) == 1  # the model never saw the failure


class FakeConnection:
    """A connection whose first statement fails."""

    read_only = False

    def __init__(self, error: Exception) -> None:
        self.error = error

    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def execute(self, *args: object) -> None:
        raise self.error


def test_a_connection_lost_during_a_query_ends_the_run_too(monkeypatch: pytest.MonkeyPatch) -> None:
    model_calls(monkeypatch, "askDatabase", ASK_DATABASE)
    monkeypatch.setattr(database, "connect_reader", lambda: FakeConnection(LOST))
    assert stream("How many notes do I have?")[-1] == {"type": "error", "message": DATABASE_DOWN}


@pytest.mark.parametrize("error", [psycopg.errors.UndefinedColumn(SECRET), *SLOW])
def test_a_query_postgres_refuses_or_stops_still_goes_to_the_model(error: Exception, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(database, "connect_reader", lambda: FakeConnection(error))
    with pytest.raises(UnsafeQueryError):
        run_query("SELECT count(*) AS notes FROM journal", "test-user")
    seen = model_calls(monkeypatch, "askDatabase", ASK_DATABASE)
    assert stream("How many notes do I have?")[-1]["type"] == "done"
    assert "the database refused the query" in seen[1][-1]["content"]


def search_fails(error: Exception) -> ToolRegistry:
    registry = ToolRegistry("test-user")
    registry.register(Tool("searchNotes", "Find notes.", SearchNotesArgs, failing(error), untrusted=True))
    return registry


@pytest.mark.parametrize("error", [*SLOW, RuntimeError("no model")])
def test_any_other_tool_error_still_goes_to_the_model(error: Exception, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = model_calls(monkeypatch, "searchNotes", {"query": "knee"})
    result = run_agent("Show my knee notes", search_fails(error), stream=llm.chat_with_tools_stream)
    assert result.steps[0].status == "error" and type(error).__name__ in seen[1][-1]["content"]


class ToSearch:
    def decide(self, question: str) -> Decision:
        return Decision("searchNotes", "test")


def test_the_direct_route_ends_the_run_and_does_not_ask_the_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hybrid, "known_body_parts", lambda user_id: [])
    asked: list[str] = []

    def agent(question: str, *args: Any, **kwargs: Any) -> Any:
        asked.append(question)
        return run_agent("hello", search_fails(LOST))

    with pytest.raises(psycopg.OperationalError):
        run_hybrid("Show my knee notes", ToSearch(), search_fails(LOST), agent)  # type: ignore[arg-type]
    assert asked == []


# ---------- the terminal chat ----------

def test_the_terminal_chat_shows_the_message_and_goes_on(capsys: pytest.CaptureFixture[str]) -> None:
    lines = iter(["How is my knee?", "How is my knee?", ""])
    chat.chat_loop("test-user", lambda prompt: next(lines), failing(LOST), failing(AssertionError("no write")))
    said = capsys.readouterr().out
    assert said.count(DATABASE_DOWN) == 2 and SECRET not in said


def test_the_terminal_chat_does_not_hide_a_slow_query() -> None:
    with pytest.raises(psycopg.errors.QueryCanceled):
        chat.chat_loop("test-user", lambda prompt: "How is my knee?", failing(SLOW[0]), failing(AssertionError("no write")))


def test_the_one_question_command_ends_with_the_message(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["agent", "--user", "me@example.com", "How is my calf?"])
    monkeypatch.setattr(agent, "terminal_user", lambda email, setting: "test-user")
    monkeypatch.setattr(agent, "run_agent", failing(LOST))
    with pytest.raises(SystemExit) as stopped:
        agent.main()
    assert stopped.value.code == DATABASE_DOWN  # printed as an error, with exit code 1


def test_the_one_question_command_does_not_hide_a_slow_query(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["agent", "--user", "me@example.com", "How is my calf?"])
    monkeypatch.setattr(agent, "terminal_user", lambda email, setting: "test-user")
    monkeypatch.setattr(agent, "run_agent", failing(SLOW[0]))
    with pytest.raises(psycopg.errors.QueryCanceled):
        agent.main()


@pytest.mark.parametrize("reason", [DATABASE_DOWN, "No account has the email in --user."])
def test_the_one_question_command_shows_an_emergency_before_it_looks_up_the_user(
    reason: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(agent, "terminal_user", failing(SystemExit(reason)))
    monkeypatch.setattr("sys.argv", ["agent", "--user", "me@example.com", "I want to kill myself"])
    agent.main()
    assert capsys.readouterr().out == f"{CRISIS}\n"
    monkeypatch.setattr("sys.argv", ["agent", "--user", "me@example.com", "I have chest pain right now"])
    with pytest.raises(SystemExit, match=reason.split("?")[0]):
        agent.main()
    assert MEDICAL in capsys.readouterr().out
