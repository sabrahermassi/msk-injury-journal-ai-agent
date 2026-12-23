"""chat_with_tools with a fake Ollama client: checks what is sent, what comes back, and the token counts."""

import threading
import time
from collections.abc import Callable, Iterator
from typing import Any, ClassVar

import pytest
from ollama import ChatResponse, Message  # noqa: TID251 - the types of a fake answer

from app.core import llm, query_log
from app.core.model_call import ModelUnavailableError

TOOLS = [{"type": "function", "function": {"name": "calculator", "description": "Do arithmetic", "parameters": {}}}]
MESSAGES = [{"role": "user", "content": "What is 6 * 7?"}]


class FakeClient:
    """Stands in for ollama.Client: records each chat() call and returns a fixed reply."""

    sent: list[dict[str, Any]] = []
    reply = Message(role="assistant", content="42")

    def __init__(self, host: str, timeout: float) -> None:
        self.host = host

    def chat(self, **kwargs: Any) -> ChatResponse:
        FakeClient.sent.append(kwargs)
        return ChatResponse(model="fake", message=FakeClient.reply, done=True, prompt_eval_count=12, eval_count=3)


@pytest.fixture
def tokens(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int | None, int | None]]:
    FakeClient.sent = []
    monkeypatch.setattr(llm, "Client", FakeClient)
    monkeypatch.setenv("OLLAMA_URL", "http://ollama.test")
    monkeypatch.setenv("LLM_MODEL", "qwen2.5:3b")
    counted: list[tuple[int | None, int | None]] = []
    monkeypatch.setattr(query_log, "add_tokens", lambda i, o: counted.append((i, o)))
    return counted


def test_tools_are_sent_and_json_format_is_not(tokens: list[tuple[int | None, int | None]]) -> None:
    llm.chat_with_tools(MESSAGES, TOOLS)

    (sent,) = FakeClient.sent
    assert sent["tools"] == TOOLS
    assert sent["messages"] == MESSAGES
    assert sent["model"] == "qwen2.5:3b"
    assert sent["options"] == {"temperature": 0, "num_ctx": llm.NUM_CTX}
    assert "format" not in sent  # format="json" would stop the model from calling tools


def test_no_tools_means_tools_none_is_sent(tokens: list[tuple[int | None, int | None]]) -> None:
    llm.chat_with_tools(MESSAGES, None)
    assert FakeClient.sent[0]["tools"] is None


def test_the_whole_message_comes_back_including_tool_calls(tokens: list[tuple[int | None, int | None]]) -> None:
    FakeClient.reply = Message(
        role="assistant",
        content="",
        tool_calls=[Message.ToolCall(function=Message.ToolCall.Function(name="calculator", arguments={"a": 6}))],
    )
    try:
        message = llm.chat_with_tools(MESSAGES, TOOLS)
    finally:
        FakeClient.reply = Message(role="assistant", content="42")
    assert message.tool_calls is not None
    assert message.tool_calls[0].function.name == "calculator"


def test_tokens_are_counted(tokens: list[tuple[int | None, int | None]]) -> None:
    llm.chat_with_tools(MESSAGES, TOOLS)
    assert tokens == [(12, 3)]


def test_a_model_name_overrides_the_default(tokens: list[tuple[int | None, int | None]]) -> None:
    llm.chat_with_tools(MESSAGES, None, model="qwen2.5:7b")
    assert FakeClient.sent[0]["model"] == "qwen2.5:7b"


class FakeStreamClient(FakeClient):
    """Stands in for ollama.Client with stream=True: returns the reply in pieces, the last one with tokens."""

    pieces: ClassVar[list[Message]] = []
    closed = False
    finishes = True  # False: the stream ends without Ollama's last record (done)

    def chat(self, **kwargs: Any) -> Any:
        FakeClient.sent.append(kwargs)
        parts = [ChatResponse(model="fake", message=piece, done=False) for piece in FakeStreamClient.pieces]
        if FakeStreamClient.finishes:
            parts.append(ChatResponse(model="fake", message=Message(role="assistant", content=""), done=True,
                                      prompt_eval_count=12, eval_count=3))

        def stream() -> Iterator[ChatResponse]:
            try:
                yield from parts
            finally:  # runs when llm closes the stream (or it ends)
                FakeStreamClient.closed = True

        return stream()


def stream_with(monkeypatch: pytest.MonkeyPatch, *pieces: Message, finishes: bool = True,
                time_left: float | None = None) -> tuple[Message, list[str]]:
    FakeStreamClient.pieces, FakeStreamClient.closed, FakeStreamClient.finishes = list(pieces), False, finishes
    monkeypatch.setattr(llm, "Client", FakeStreamClient)
    seen: list[str] = []
    return llm.chat_with_tools_stream(MESSAGES, TOOLS, seen.append, time_left=time_left), seen


def test_the_stream_sends_each_piece_and_returns_the_whole_reply(
    tokens: list[tuple[int | None, int | None]], monkeypatch: pytest.MonkeyPatch
) -> None:
    message, seen = stream_with(monkeypatch, Message(role="assistant", content="6 * 7 "),
                                Message(role="assistant", content="is 42."))
    assert seen == ["6 * 7 ", "is 42."]
    assert message.content == "6 * 7 is 42." and message.tool_calls is None
    (sent,) = FakeClient.sent
    assert sent["stream"] is True and sent["tools"] == TOOLS and "format" not in sent
    assert tokens == [(12, 3)] and FakeStreamClient.closed


def test_the_stream_returns_tool_calls(
    tokens: list[tuple[int | None, int | None]], monkeypatch: pytest.MonkeyPatch
) -> None:
    call = Message.ToolCall(function=Message.ToolCall.Function(name="calculator", arguments={"a": 6}))
    message, seen = stream_with(monkeypatch, Message(role="assistant", content="", tool_calls=[call]))
    assert seen == []
    assert message.tool_calls is not None and message.tool_calls[0].function.name == "calculator"


def test_a_stream_cut_off_before_its_last_record_is_not_an_answer(
    tokens: list[tuple[int | None, int | None]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit: Ollama can end a stream without its done record. The partial text must not be returned."""
    with pytest.raises(ModelUnavailableError):
        stream_with(monkeypatch, Message(role="assistant", content="Hello"), finishes=False)
    assert FakeStreamClient.closed  # the stream ended, so the worker closed it before saying so


def test_a_stream_past_its_time_is_closed(
    tokens: list[tuple[int | None, int | None]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit: the HTTP timeout only limits the wait between pieces, not the whole answer."""
    ticks = iter([0.0, 5.0, 20.0, 20.0])  # the start, then one clock read per piece
    monkeypatch.setattr(llm, "now", lambda: next(ticks))
    pieces = [Message(role="assistant", content="Your "), Message(role="assistant", content="knee")]
    with pytest.raises(llm.StreamTooSlowError):
        stream_with(monkeypatch, *pieces, time_left=15)
    assert stays_true(lambda: FakeStreamClient.closed)  # the worker closes it


class StuckStreamClient(FakeClient):
    """Sends one piece, then waits for the next one like a stuck HTTP read, until the test lets it go."""

    release = threading.Event()
    closed = False

    def chat(self, **kwargs: Any) -> Any:
        def stream() -> Iterator[ChatResponse]:
            try:
                yield ChatResponse(model="fake", message=Message(role="assistant", content="Your "), done=False)
                StuckStreamClient.release.wait(5)
                yield ChatResponse(model="fake", message=Message(role="assistant", content="knee"), done=False)
            finally:
                StuckStreamClient.closed = True

        return stream()


def test_a_read_stuck_waiting_for_the_next_piece_still_ends_on_time(
    tokens: list[tuple[int | None, int | None]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude review: the time check ran only when a piece arrived, so a stuck read could wait past it."""
    StuckStreamClient.release, StuckStreamClient.closed = threading.Event(), False
    monkeypatch.setattr(llm, "Client", StuckStreamClient)
    seen: list[str] = []
    started = time.monotonic()
    with pytest.raises(llm.StreamTooSlowError):
        llm.chat_with_tools_stream(MESSAGES, TOOLS, seen.append, time_left=0.2)
    assert time.monotonic() - started < 2  # on time, not after the stuck read
    assert seen == ["Your "]
    StuckStreamClient.release.set()  # the read comes back: the worker stops and closes the stream
    assert stays_true(lambda: StuckStreamClient.closed)


def stays_true(condition: Callable[[], bool]) -> bool:
    """True once the worker thread got there (it runs on its own, so wait a little)."""
    waited_until = time.monotonic() + 2
    while time.monotonic() < waited_until:
        if condition():
            return True
        time.sleep(0.01)
    return False


def test_chat_sends_no_output_limit_unless_asked(tokens: list[tuple[int | None, int | None]]) -> None:
    llm.chat(MESSAGES)
    llm.chat(MESSAGES, max_tokens=600)
    assert FakeClient.sent[0]["options"] == {"temperature": 0, "num_ctx": llm.NUM_CTX}
    assert FakeClient.sent[1]["options"] == {"temperature": 0, "num_ctx": llm.NUM_CTX, "num_predict": 600}
    assert FakeClient.sent[1]["format"] == "json"
