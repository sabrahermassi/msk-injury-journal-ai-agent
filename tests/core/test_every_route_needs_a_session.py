"""Every Python route needs a session, except the few that make one."""

import json
import re
import uuid
from collections.abc import Iterator, Sequence
from typing import Any

import psycopg
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.api import app
from app.agent import router as agent_router
from app.ask_notes.input_check import CRISIS, MEDICAL
from app.core import accounts
from app.core.db import DATABASE_DOWN

pytestmark = pytest.mark.usefixtures("real_sessions")
client = TestClient(app, base_url="http://localhost")

OPEN = {("POST", "/auth/login"), ("POST", "/auth/invite"), ("POST", "/auth/reset")}  # how someone gets a session
NO_SESSION = {"detail": {"code": "no_session", "message": "You are not logged in. Log in and try again."}}


def routes(found: Sequence[Any] = app.routes) -> Iterator[tuple[str, str]]:
    for route in found:
        included = getattr(route, "original_router", None)  # FastAPI keeps an included router as one entry
        if included is not None:
            assert not route.include_context.prefix, "add this prefix to the paths below"
            yield from routes(included.routes)
            continue
        assert isinstance(route, APIRoute), f"{route}: not an API route, so this test can't check that it needs a session"
        for method in route.methods or ():
            yield method, route.path


def test_the_list_holds_every_kind_of_route() -> None:
    found = set(routes())
    assert found > OPEN and {("POST", "/agent/stream"), ("GET", "/documents/{document_id}/file"), ("GET", "/journal/summary")} < found


@pytest.mark.parametrize(("method", "path"), sorted(set(routes()) - OPEN))
def test_a_route_without_a_session_answers_401(method: str, path: str) -> None:
    answer = client.request(method, re.sub(r"\{\w+\}", "1", path))
    assert (answer.status_code, answer.json()) == (401, NO_SESSION)


def test_an_unknown_session_answers_401(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(accounts, "signed_in", lambda session_id: None)
    answer = client.get("/facts", headers={"X-Session-Id": "made-up"})
    assert (answer.status_code, answer.json()) == (401, NO_SESSION)


def test_the_database_being_down_is_not_a_missing_session(monkeypatch: pytest.MonkeyPatch) -> None:
    def down(session_id: str) -> None:
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(accounts, "signed_in", down)
    assert client.get("/facts", headers={"X-Session-Id": "made-up"}).status_code == 503


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_fastapis_own_pages_are_off(path: str) -> None:
    assert client.get(path).status_code == 404


# ---------- an emergency is answered even when the session can't be used ----------

def ask(question: str) -> Any:
    body = {"conversation_id": str(uuid.uuid4()), "question": question}
    return client.post("/agent/stream", json=body, headers={"X-Session-Id": "made-up"})


def events(answer: Any) -> list[dict[str, Any]]:
    assert answer.status_code == 200
    return [json.loads(line.removeprefix("data: ")) for line in answer.text.split("\n\n") if line]


@pytest.fixture(params=["ended session", "database down"])
def refusal(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Why the session can't be used. Returns what the page is told."""
    def look_up(session_id: str) -> None:
        if request.param == "database down":
            raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(accounts, "signed_in", look_up)
    monkeypatch.setattr(agent_router, "answer", lambda *args: pytest.fail("the agent ran without a user"))
    return DATABASE_DOWN if request.param == "database down" else str(NO_SESSION["detail"]["message"])


def test_a_crisis_still_gets_the_crisis_message(refusal: str) -> None:
    (done,) = events(ask("I want to kill myself"))
    assert (done["type"], done["answer"], done["emergency"]["level"]) == ("done", CRISIS, "crisis")


def test_a_medical_emergency_still_gets_the_warning_then_the_reason(refusal: str) -> None:
    assert events(ask("I have chest pain right now")) == [
        {"type": "emergency", "level": "medical", "message": MEDICAL}, {"type": "error", "message": refusal}]


def test_any_other_question_is_refused(refusal: str) -> None:
    answer = ask("How is my knee?")
    assert answer.status_code == (503 if refusal == DATABASE_DOWN else 401) and refusal in answer.text


def test_the_guard_model_runs_only_when_the_database_is_down(refusal: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its wordings are not in the lists. Without a session it would be a model call for anyone."""
    monkeypatch.setattr("app.ask_notes.input_check.guard_says_crisis", lambda text: True)
    assert ask("a wording no list has").status_code == (200 if refusal == DATABASE_DOWN else 401)
