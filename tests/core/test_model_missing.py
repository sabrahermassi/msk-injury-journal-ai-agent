"""A model that is not pulled: Ollama answers 404, and the user is told which command to run.
A fake Ollama on a local port. No database, no real model."""

import json
import threading
import uuid
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from ollama import Message, ResponseError  # noqa: TID251 - the types of a fake answer and of the client's error

from app.agent import hybrid
from app.agent import router as agent_router
from app.agent.agent import AgentResult, run_agent
from app.agent.hybrid import Decision, run_hybrid
from app.agent.tools import SearchNotesArgs, Tool, ToolRegistry
from app.api import app
from app.ask_notes import ingest_document as ingest
from app.ask_notes.pdf_check import PdfRefused
from app.ask_notes.pdf_fields import DocumentFields
from app.core import llm, model_call
from app.core.embed import embed_query
from app.core.model_call import ModelMissingError, ModelUnavailableError, call_model

client = TestClient(app, base_url="http://localhost")
FAKE_PDF = Path(__file__).parents[2] / "eval" / "redesign" / "documents" / "01-knee-consultation.pdf"
NO_EMBEDDING = "The embedding model is not installed. Run: ollama pull my-embed"
NO_LANGUAGE = "The language model is not installed. Run: ollama pull my-llm"
MESSAGES = [{"role": "user", "content": "hi"}]


class NoModels(BaseHTTPRequestHandler):
    """A fake Ollama with no model pulled."""

    hits = 0

    def do_POST(self) -> None:
        NoModels.hits += 1
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = json.dumps({"error": "model not found"}).encode()
        self.send_response(404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture(autouse=True)
def no_models(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), NoModels)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("OLLAMA_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("LLM_MODEL", "my-llm")
    monkeypatch.setenv("EMBED_MODEL", "my-embed")
    monkeypatch.setattr(model_call, "pause", lambda seconds: pytest.fail("a missing model is not retried"))
    NoModels.hits = 0
    yield
    server.shutdown()
    server.server_close()


# ---------- the model calls ----------

@pytest.mark.parametrize(("call", "message"), [
    (lambda: embed_query("knee", "my-embed"), NO_EMBEDDING),
    (lambda: llm.chat(MESSAGES), NO_LANGUAGE),
    (lambda: llm.chat_with_tools(MESSAGES, None), NO_LANGUAGE),
    (lambda: llm.chat_with_tools_stream(MESSAGES, None, lambda text: None), NO_LANGUAGE),
    (lambda: list(llm.chat_stream(MESSAGES)), NO_LANGUAGE),
    (lambda: llm.chat(MESSAGES, model="other"), "The language model is not installed. Run: ollama pull other"),
])
def test_every_model_call_says_what_to_pull_after_one_try(call: Callable[[], Any], message: str) -> None:
    with pytest.raises(ModelMissingError) as missing:
        call()
    assert str(missing.value) == message and NoModels.hits == 1


def test_a_model_removed_before_the_retry_is_missing_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model_call, "pause", lambda seconds: None)
    errors: list[Exception] = [httpx.ReadTimeout("slow"), ResponseError("model not found", 404)]

    def call() -> None:
        raise errors.pop(0)

    with pytest.raises(ModelMissingError):
        call_model(call, "embedding", "my-embed")


# ---------- an upload ----------

def test_an_upload_is_refused_as_model_down(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(PdfRefused) as refused:  # the language model reads the fields first
        ingest.read_and_embed(FAKE_PDF.read_bytes(), "my-embed")
    assert refused.value.code == "model_down" and NoModels.hits == 1

    no_fields = DocumentFields(doc_date=None, doctor=None, clinic=None, diagnosis=None, medications=None, follow_ups=None,
                               body_part=None, doc_type=None)
    monkeypatch.setattr(ingest, "fields_of", lambda chunks: no_fields)
    with pytest.raises(PdfRefused) as refused:  # then the embedding model
        ingest.read_and_embed(FAKE_PDF.read_bytes(), "my-embed")
    assert refused.value.code == "model_down" and NoModels.hits == 2


# ---------- a question ----------

def search_that(run: Callable[..., str]) -> ToolRegistry:
    registry = ToolRegistry("test-user")
    registry.register(Tool("searchNotes", "Find notes.", SearchNotesArgs, run, untrusted=True))
    return registry


def embeds_the_query(*args: Any, **kwargs: Any) -> str:
    embed_query("knee", "my-embed")
    return "no notes"


def ollama_is_slow(*args: Any, **kwargs: Any) -> str:
    raise ModelUnavailableError("The embedding model is not responding. Is Ollama running?")


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """A fake language model that asks for searchNotes, then answers. Holds the messages of each call."""
    calls: list[Any] = []

    def reply(messages: Any, *args: Any, **kwargs: Any) -> Message:
        calls.append([dict(m) for m in messages])
        if len(calls) > 1:
            return Message(role="assistant", content="I could not look that up.")
        return Message(role="assistant", content="", tool_calls=[
            Message.ToolCall(function=Message.ToolCall.Function(name="searchNotes", arguments={"query": "knee"}))])

    monkeypatch.setattr(llm, "chat_with_tools_stream", reply)
    return calls


def test_a_tool_with_no_embedding_model_ends_the_stream_with_the_message(seen: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_router, "recall", lambda question, user_id: [])
    monkeypatch.setenv("AGENT_ROUTER", "agent")
    monkeypatch.setattr(agent_router, "default_registry", lambda user_id: search_that(embeds_the_query))
    response = client.post("/agent/stream", json={"conversation_id": str(uuid.uuid4()), "question": "Show my knee notes"})
    events = [json.loads(line.removeprefix("data: ")) for line in response.text.splitlines() if line.startswith("data: ")]
    assert events[-1] == {"type": "error", "message": NO_EMBEDDING}
    assert len(seen) == 1  # the model never saw the failure


def test_a_slow_or_stopped_ollama_in_a_tool_still_goes_to_the_model(seen: list[Any]) -> None:
    result = run_agent("Show my knee notes", search_that(ollama_is_slow), stream=llm.chat_with_tools_stream)
    assert result.steps[0].status == "error" and "not responding" in seen[1][-1]["content"]


class ToSearch:
    def decide(self, question: str) -> Decision:
        return Decision("searchNotes", "test")


def test_the_direct_route_ends_the_run_only_for_a_missing_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hybrid, "known_body_parts", lambda user_id: [])
    asked: list[str] = []

    def agent(question: str, *args: Any, **kwargs: Any) -> Any:
        asked.append(question)
        return AgentResult(answer="ok", stop_reason="answered", model_calls=1)

    with pytest.raises(ModelMissingError):
        run_hybrid("Show my knee notes", ToSearch(), search_that(embeds_the_query), agent)  # type: ignore[arg-type]
    assert asked == []
    run_hybrid("Show my knee notes", ToSearch(), search_that(ollama_is_slow), agent)  # type: ignore[arg-type]
    assert asked == ["Show my knee notes"]
