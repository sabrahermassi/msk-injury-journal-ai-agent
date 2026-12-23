"""D25: a request from a foreign website is refused before its body is read. No model and no database."""

from collections.abc import MutableMapping
from typing import Any

import anyio
import pytest
from fastapi.testclient import TestClient

from app.api import app
from app.core.allowed_callers import AllowedCallersOnly
from app.core.request_limits import Message, Receive, Scope, Send

client = TestClient(app, base_url="http://localhost")
SERVED = 422  # an empty note passes the caller check and fails the usual body check


def save(**headers: str) -> Any:
    return client.post("/notes", json={"text": ""}, headers=headers)


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8000", "localhost.evil.example", "testserver", "[::1]:8000", ""])
def test_a_foreign_host_is_refused(host: str) -> None:
    response = save(host=host)
    assert response.status_code == 403
    assert "ALLOWED_HOSTS" in response.json()["detail"]


@pytest.mark.parametrize("origin", ["https://evil.example", "http://localhost:8000", "http://localhost:5173.evil.example", "null", ""])
def test_a_foreign_origin_is_refused(origin: str) -> None:
    response = save(origin=origin)
    assert response.status_code == 403
    assert "ALLOWED_ORIGINS" in response.json()["detail"]


@pytest.mark.parametrize("host", ["localhost", "localhost:8000", "127.0.0.1:9999", "LOCALHOST:8000"])
def test_the_own_host_is_served_on_any_port_without_an_origin(host: str) -> None:
    assert save(host=host).status_code == SERVED


@pytest.mark.parametrize("origin", ["http://localhost:5173", "http://127.0.0.1:5173"])
def test_the_own_page_is_served(origin: str) -> None:
    assert save(origin=origin).status_code == SERVED


def call(headers: list[tuple[bytes, bytes]]) -> tuple[int, bool]:
    """Call the middleware directly. Returns the status, and whether anything read the body."""
    sent: list[Message] = []
    body_was_read = False

    async def receive() -> Message:
        nonlocal body_was_read
        body_was_read = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        sent.append(message)

    async def service(scope: Scope, receive: Receive, send: Send) -> None:
        await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def main() -> None:
        scope: MutableMapping[str, Any] = {"type": "http", "method": "POST", "path": "/notes", "headers": headers}
        await AllowedCallersOnly(service)(scope, receive, send)

    anyio.run(main)
    return sent[0]["status"], body_was_read


def test_a_refused_request_never_has_its_body_read() -> None:
    assert call([(b"host", b"evil.example")]) == (403, False)
    assert call([(b"host", b"localhost"), (b"origin", b"https://evil.example")]) == (403, False)
    assert call([(b"host", b"localhost")]) == (200, True)


def test_no_host_or_two_hosts_are_refused() -> None:
    assert call([])[0] == 403
    assert call([(b"host", b"localhost"), (b"host", b"evil.example")])[0] == 403


def test_a_host_and_an_origin_from_the_settings_are_served(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_HOSTS", "localhost, Journal.example")
    monkeypatch.setenv("ALLOWED_ORIGINS", "http://localhost:5173, https://journal.example")
    assert call([(b"host", b"journal.example"), (b"origin", b"https://journal.example")])[0] == 200
    assert call([(b"host", b"evil.example")])[0] == 403


@pytest.mark.parametrize("value", ["", "   ", " , ,"])
def test_an_empty_setting_keeps_the_default(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("ALLOWED_HOSTS", value)
    monkeypatch.setenv("ALLOWED_ORIGINS", value)
    assert call([(b"host", b"localhost:8000"), (b"origin", b"http://localhost:5173")])[0] == 200
    assert call([(b"host", b"evil.example")])[0] == 403
    assert call([(b"host", b"localhost"), (b"origin", b"https://evil.example")])[0] == 403
