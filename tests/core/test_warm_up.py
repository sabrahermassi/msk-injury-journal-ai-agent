"""Every model call sends its context size and keep_alive, and startup survives a warm-up that fails."""

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from ollama import ChatResponse, Message, ResponseError  # noqa: TID251 - the types of a fake answer

from app import api
from app.core import embed, llm, model_call

MESSAGES = [{"role": "user", "content": "What is 6 * 7?"}]


class FakeOllama:
    """Stands in for ollama.Client for chat and embed: records each call, or raises `error`."""

    sent: list[dict[str, Any]] = []
    error: Exception | None = None

    def __init__(self, host: str, timeout: float) -> None:
        pass

    def chat(self, **kwargs: Any) -> Any:
        self._record(kwargs)
        reply = ChatResponse(model="fake", message=Message(role="assistant", content="{}"), done=True)
        return iter([reply]) if kwargs.get("stream") else reply

    def embed(self, **kwargs: Any) -> SimpleNamespace:
        self._record(kwargs)
        return SimpleNamespace(embeddings=[[0.0]])

    def _record(self, kwargs: dict[str, Any]) -> None:
        FakeOllama.sent.append(kwargs)
        if FakeOllama.error is not None:
            raise FakeOllama.error


@pytest.fixture(autouse=True)
def fake_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeOllama.sent, FakeOllama.error = [], None
    monkeypatch.setattr(llm, "Client", FakeOllama)
    monkeypatch.setattr(embed, "Client", FakeOllama)
    monkeypatch.setattr(model_call, "pause", lambda seconds: None)
    monkeypatch.setattr(api, "remove_old_rows", lambda: None)
    monkeypatch.setenv("OLLAMA_URL", "http://ollama.test")
    monkeypatch.setenv("LLM_MODEL", "qwen2.5:3b")
    monkeypatch.setenv("EMBED_MODEL", "nomic-embed-text")


def test_every_chat_call_sends_the_context_size_and_keep_alive() -> None:
    llm.warm_up()
    llm.chat(MESSAGES)
    llm.chat_with_tools(MESSAGES, None)
    llm.chat_with_tools_stream(MESSAGES, None, lambda piece: None)
    list(llm.chat_stream(MESSAGES))

    assert len(FakeOllama.sent) == 5
    for sent in FakeOllama.sent:  # the warm-up first: a different num_ctx would load the model again
        assert sent["options"]["num_ctx"] == llm.NUM_CTX
        assert sent["keep_alive"] == model_call.KEEP_ALIVE


def test_the_embedding_call_sends_keep_alive() -> None:
    embed.warm_up()
    assert FakeOllama.sent[0]["keep_alive"] == model_call.KEEP_ALIVE


@pytest.mark.parametrize("error", [ConnectionError("no Ollama"), ResponseError("model not found", 404)])
def test_the_service_starts_when_ollama_is_down_or_a_model_is_missing(
    error: Exception, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    FakeOllama.error = error
    for name in ("install_log_redaction", "remove_leftover_temporary_files", "warm_up"):
        monkeypatch.setattr(api, name, lambda: None)
    monkeypatch.setattr("app.ask_notes.guard.warm_up", lambda: None)

    with TestClient(api.app):
        pass

    assert "chat model warm-up failed" in caplog.text
    assert "embedding model warm-up failed" in caplog.text
