"""Every Python route needs a session, except the few that make one."""

import re
from collections.abc import Iterator, Sequence
from typing import Any

import psycopg
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.api import app
from app.core import accounts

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
