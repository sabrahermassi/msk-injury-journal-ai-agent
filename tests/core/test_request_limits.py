"""OWASP input checks for every endpoint: unknown fields are rejected and huge bodies are refused
before they are read. No model and no database: every request here fails before reaching one."""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.api import app
from app.core.request_limits import MAX_BODY_BYTES, BodySizeLimit, Message, Receive, Scope, Send

client = TestClient(app, base_url="http://localhost")


@pytest.mark.parametrize(
    "path, body",
    [
        ("/notes", {"text": "knee sore", "user_id": "someone-else"}),
        ("/agent/stream", {"conversation_id": str(uuid.uuid4()), "question": "hi", "role": "system"}),
        ("/agent/confirm", {"conversation_id": str(uuid.uuid4()), "key": str(uuid.uuid4()),
                                "decision": "confirm", "force": True}),
        ("/extract", {"note": "knee sore", "model": "other"}),
        ("/index", {"notes": ["knee sore"], "replace": True}),
        ("/journal", {"query": "knee", "filters": {"severity": 5}}),
    ],
)
def test_unknown_fields_are_rejected(path: str, body: dict[str, object]) -> None:
    response = client.post(path, json=body)
    assert response.status_code == 422
    assert response.json()["detail"][0]["type"] == "extra_forbidden"


@pytest.mark.parametrize(
    "path, body",
    [
        ("/extract", {"note": "x" * 20_001}),
        ("/index", {"notes": ["knee"] * 101}),
        ("/index", {"notes": ["x" * 20_001]}),
    ],
)
def test_project_1_endpoints_have_length_limits(path: str, body: dict[str, object]) -> None:
    assert client.post(path, json=body).status_code == 422


def test_body_over_the_limit_is_refused_by_its_content_length() -> None:
    body = b'{"text": "' + b"x" * MAX_BODY_BYTES + b'"}'
    response = client.post("/notes", content=body, headers={"content-type": "application/json"})
    assert response.status_code == 413
    assert "larger than" in response.json()["detail"]


def test_body_without_content_length_is_counted_and_refused() -> None:
    """Sent in chunks with no Content-Length header: the bytes that arrive are counted instead."""

    def chunks() -> Iterator[bytes]:
        yield b'{"text": "'
        for _ in range(11):
            yield b"x" * 100_000
        yield b'"}'

    response = client.post("/notes", content=chunks(), headers={"content-type": "application/json"})
    assert response.status_code == 413


def test_content_length_that_is_not_a_number_is_refused() -> None:
    response = client.post("/notes", content=b"{}", headers={"content-type": "application/json",
                                                             "content-length": "abc"})
    assert response.status_code == 400


def test_body_under_the_limit_still_reaches_validation() -> None:
    """A normal-size body goes through: here it fails the usual 422 check, not the size check."""
    assert client.post("/notes", json={"text": ""}).status_code == 422


def run_asgi(chunks: list[bytes], max_bytes: int) -> tuple[list[int], list[Message]]:
    """Call BodySizeLimit directly with one http.request message per chunk and no Content-Length,
    so the middleware sees the chunks one by one (TestClient would join them into one body first).
    Returns how many chunks the app read and what was sent back."""
    import anyio
    from fastapi import HTTPException

    delivered: list[int] = []
    sent: list[Message] = []

    async def receive() -> Message:
        n = len(delivered)
        delivered.append(n)
        return {"type": "http.request", "body": chunks[n], "more_body": n < len(chunks) - 1}

    async def send(message: Message) -> None:
        sent.append(message)

    async def app(scope: Scope, receive: Receive, send: Send) -> None:  # reads the whole body, like FastAPI
        more = True
        while more:
            message = await receive()
            more = bool(message.get("more_body", False))
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def main() -> None:
        scope: Scope = {"type": "http", "method": "POST", "path": "/notes", "headers": []}
        try:
            await BodySizeLimit(app, max_bytes=max_bytes)(scope, receive, send)
        except HTTPException as error:
            sent.append({"status": error.status_code})

    anyio.run(main)
    return delivered, sent


def test_many_small_messages_are_counted_together_and_refused_before_the_rest_is_read() -> None:
    """Each message is under the limit, the total is not: the 3rd message crosses it (40 + 40 + 40 > 100).
    This fails if the count were reset per message (received = len(...) instead of +=)."""
    delivered, sent = run_asgi([b"x" * 40] * 5, max_bytes=100)
    assert sent == [{"status": 413}]
    assert len(delivered) == 3  # messages 4 and 5 were never read


def test_small_messages_under_the_limit_in_total_go_through() -> None:
    delivered, sent = run_asgi([b"x" * 40] * 2, max_bytes=100)
    assert len(delivered) == 2 and sent[0]["status"] == 200
