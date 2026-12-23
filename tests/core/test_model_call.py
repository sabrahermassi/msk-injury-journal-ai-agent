import json
import socket
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from fastapi.testclient import TestClient
from ollama import ResponseError  # noqa: TID251 - the error type of Ollama's client

from app.api import app
from app.core import model_call
from app.core.embed import embed_documents
from app.core.llm import chat, chat_stream
from app.core.model_call import ModelUnavailableError, call_model


@pytest.fixture(autouse=True)
def no_pause(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record the retry pause instead of really sleeping, so tests stay fast."""
    pauses: list[float] = []
    monkeypatch.setattr(model_call, "pause", pauses.append)
    return pauses


class FakeCall:
    """A model call that fails with the given errors first, then answers 'ok'."""

    def __init__(self, *errors: Exception) -> None:
        self.errors = list(errors)
        self.count = 0

    def __call__(self) -> str:
        self.count += 1
        if self.errors:
            raise self.errors.pop(0)
        return "ok"


def test_works_first_time_without_retry(no_pause: list[float]) -> None:
    call = FakeCall()
    assert call_model(call, "language", "a-model") == "ok"
    assert call.count == 1 and no_pause == []


def test_one_timeout_then_success_retries_after_a_pause(no_pause: list[float]) -> None:
    call = FakeCall(httpx.ReadTimeout("slow"))
    assert call_model(call, "language", "a-model") == "ok"
    assert call.count == 2 and no_pause == [model_call.RETRY_PAUSE_SECONDS]


def test_down_twice_gives_a_clear_error() -> None:
    call = FakeCall(ConnectionError("down"), ConnectionError("down"))
    with pytest.raises(ModelUnavailableError, match="embedding model is not responding"):
        call_model(call, "embedding", "a-model")
    assert call.count == 2


def test_our_own_mistake_is_not_retried() -> None:
    call = FakeCall(ResponseError("invalid options", 400))
    with pytest.raises(ResponseError):
        call_model(call, "language", "a-model")
    assert call.count == 1


class SlowHandler(BaseHTTPRequestHandler):
    """A fake Ollama that takes 2 seconds to answer anything."""

    hits = 0

    def do_POST(self) -> None:
        SlowHandler.hits += 1
        time.sleep(2)
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def slow_ollama(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("OLLAMA_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("LLM_MODEL", "qwen2.5:3b")
    monkeypatch.setattr(model_call, "TIMEOUT_SECONDS", 0.3)
    SlowHandler.hits = 0
    yield
    server.shutdown()


def test_slow_model_times_out_instead_of_hanging(slow_ollama: None) -> None:
    started = time.monotonic()
    with pytest.raises(ModelUnavailableError, match="language model"):
        chat([{"role": "user", "content": "hi"}])
    assert time.monotonic() - started < 1.5  # two 0.3 s timeouts, not two 2 s waits
    assert SlowHandler.hits == 2  # the first try and the one retry


def test_crashed_model_gives_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    with socket.socket() as s:  # find a port where nothing is listening
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setenv("OLLAMA_URL", f"http://127.0.0.1:{port}")
    with pytest.raises(ModelUnavailableError, match="embedding model"):
        embed_documents(["knee pain"], "nomic-embed-text")


def test_endpoint_answers_503_when_the_model_is_down(monkeypatch: pytest.MonkeyPatch) -> None:
    def model_down(text: str, embed_model: str, user_id: str) -> None:
        raise ModelUnavailableError("The language model is not responding. Is Ollama running?")

    monkeypatch.setenv("EMBED_MODEL", "nomic-embed-text")
    monkeypatch.setattr("app.ask_notes.router.ingest_note", model_down)
    response = TestClient(app, base_url="http://localhost").post("/notes", json={"text": "knee pain"})
    assert response.status_code == 503
    assert response.json() == {"detail": "The language model is not responding. Is Ollama running?"}


class StreamingHandler(BaseHTTPRequestHandler):
    """A fake Ollama that streams a chat reply in 3 pieces, one JSON line each."""

    def do_POST(self) -> None:
        # Read the request first. A server that closes with unread data sends a TCP reset on macOS, and
        # the client can get "Connection reset by peer" before it has read every piece (a flaky test).
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        for piece in ['{"answer": ', '"No X-ray', ' needed."}']:
            line = {"model": "m", "created_at": "2026-01-01T00:00:00Z", "message": {"role": "assistant", "content": piece}, "done": False}
            self.wfile.write((json.dumps(line) + "\n").encode())
            self.wfile.flush()

    def log_message(self, *args: object) -> None:
        pass


def test_chat_stream_yields_the_reply_piece_by_piece(monkeypatch: pytest.MonkeyPatch) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), StreamingHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("OLLAMA_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("LLM_MODEL", "qwen2.5:3b")
    try:
        assert list(chat_stream([{"role": "user", "content": "hi"}])) == ['{"answer": ', '"No X-ray', ' needed."}']
    finally:
        server.shutdown()


def test_chat_stream_to_a_crashed_model_gives_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setenv("OLLAMA_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("LLM_MODEL", "qwen2.5:3b")
    with pytest.raises(ModelUnavailableError, match="language model"):
        list(chat_stream([{"role": "user", "content": "hi"}]))
