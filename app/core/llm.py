import itertools
import logging
import queue
import threading
import time
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from typing import Any

from ollama import ChatResponse, Client, Message  # noqa: TID251 - the one place that calls the chat model

from app.core import model_call, query_log
from app.core.env import require_env

logger = logging.getLogger(__name__)

# Prompt and reply share it, and Ollama cuts a longer prompt without an error. Measured: the longest prompt is
# 14,156 tokens (full memory and 100 database rows) and the highlights may write 1,500 (slo-performance.md).
NUM_CTX = 16_384


def options(max_tokens: int | None = None) -> dict[str, Any]:
    """Every chat call's options. One num_ctx for all: Ollama may load the model again when it changes."""
    limit = {} if max_tokens is None else {"num_predict": max_tokens}
    return {"temperature": 0, "num_ctx": NUM_CTX, **limit}


def warm_up() -> None:
    """Load the chat model when FastAPI starts. Ollama down or the model missing: a warning, the service starts."""
    model = require_env("LLM_MODEL")
    client = Client(host=require_env("OLLAMA_URL"), timeout=model_call.TIMEOUT_SECONDS)
    try:
        model_call.call_model(
            lambda: client.chat(
                model=model,
                messages=[{"role": "user", "content": "Hi"}],
                options=options(max_tokens=1),
                keep_alive=model_call.KEEP_ALIVE,
            ),
            "language",
            model,
        )
    except model_call.ModelUnavailableError as error:
        logger.warning("chat model warm-up failed: %s", error)


def log_if_empty(content: str, calls: object, written: int | None) -> None:
    """An empty reply after the model wrote tokens means Ollama dropped them, often a tool call
    it couldn't read. Logs the count only, never text, so the query log can show how often it happens."""
    if not content.strip() and not calls:
        logger.warning("empty reply from the model after %s tokens", written)


def chat(messages: list[dict[str, str]], model: str | None = None, max_tokens: int | None = None) -> str:
    """One JSON answer. max_tokens stops a model that never closes its answer (a list it keeps adding to); None means no limit."""
    model = model or require_env("LLM_MODEL")
    client = Client(host=require_env("OLLAMA_URL"), timeout=model_call.TIMEOUT_SECONDS)
    response = model_call.call_model(
        lambda: client.chat(
            model=model,
            messages=messages,
            format="json",
            options=options(max_tokens),
            keep_alive=model_call.KEEP_ALIVE,
        ),
        "language",
        model,
    )
    query_log.add_tokens(response.prompt_eval_count, response.eval_count)
    return response.message.content or ""


def chat_with_tools(
    messages: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]] | None, model: str | None = None
) -> Message:
    """One model turn that may ask for tools. Returns the whole message: text and/or tool_calls.

    No format="json" here: it forces a JSON text reply, which stops the model from calling tools.
    tools=None means the model can only answer in text.
    """
    model = model or require_env("LLM_MODEL")
    client = Client(host=require_env("OLLAMA_URL"), timeout=model_call.TIMEOUT_SECONDS)
    response = model_call.call_model(
        lambda: client.chat(
            model=model,
            messages=messages,
            tools=tools,
            options=options(),
            keep_alive=model_call.KEEP_ALIVE,
        ),
        "language",
        model,
    )
    query_log.add_tokens(response.prompt_eval_count, response.eval_count)
    log_if_empty(response.message.content or "", response.message.tool_calls, response.eval_count)
    return response.message


def now() -> float:
    """The clock the stream's time limit reads. Its own function, so tests can replace it."""
    return time.monotonic()


class StreamTooSlowError(Exception):
    """A streamed answer went past the time it was given."""


def chat_with_tools_stream(
    messages: Sequence[Mapping[str, Any]],
    tools: Sequence[Mapping[str, Any]] | None,
    on_text: Callable[[str], None],
    model: str | None = None,
    *,
    time_left: float | None = None,
) -> Message:
    """Like chat_with_tools, but calls on_text with each piece of text as the model writes it.

    Returns the whole message at the end, the same as chat_with_tools: the text and/or the tool calls.
    The pieces are not checked: the caller decides if the finished text is an answer. Connecting (up to the
    first piece) gets the timeout and one retry, like chat_stream.

    time_left: seconds this call may take in all. The HTTP timeout only limits the wait between two pieces,
    so a model sending a piece every second would never time out. A worker thread reads the stream and this
    function waits for each piece at most until time_left is used up, so a read stuck waiting for the next
    piece can't hold the answer either: StreamTooSlowError is raised on time. The worker then stops at the
    next piece (or the HTTP timeout) and closes the stream, so Ollama stops generating.
    A stream that ends without Ollama's last record (done) was cut off: its text is not a whole answer,
    so ModelUnavailableError is raised instead of returning it.
    """
    ends_at = None if time_left is None else now() + time_left
    model = model or require_env("LLM_MODEL")
    client = Client(host=require_env("OLLAMA_URL"), timeout=model_call.TIMEOUT_SECONDS)

    def start() -> tuple[ChatResponse | None, Iterator[ChatResponse]]:
        stream = client.chat(
            model=model,
            messages=messages,
            tools=tools,
            options=options(),
            keep_alive=model_call.KEEP_ALIVE,
            stream=True,
        )
        return next(stream, None), stream  # next() makes the connection now, inside the retry

    first, stream = model_call.call_model(start, "language", model)
    parts: queue.Queue[ChatResponse | Exception | None] = queue.Queue()  # None: the stream ended
    stop = threading.Event()  # set when this function gave up: the worker stops reading

    def read() -> None:
        """Runs in the worker thread: only it touches the stream, so only it closes it."""
        try:
            for part in itertools.chain([first] if first is not None else [], stream):
                if stop.is_set():
                    break
                parts.put(part)
        except Exception as error:  # noqa: BLE001  (not swallowed: raised again in the caller's thread)
            parts.put(error)
        finally:
            close = getattr(stream, "close", None)
            if close is not None:
                close()  # closes the HTTP stream: Ollama stops generating
            parts.put(None)

    threading.Thread(target=read, daemon=True).start()
    text: list[str] = []
    calls: list[Message.ToolCall] = []
    finished = False  # Ollama's last record arrived
    written: int | None = None  # tokens the model wrote, from the last record
    try:
        while True:
            try:
                if ends_at is None:
                    item = parts.get()
                else:
                    waiting = ends_at - now()
                    if waiting <= 0:
                        raise queue.Empty
                    item = parts.get(timeout=waiting)
            except queue.Empty:
                raise StreamTooSlowError(f"the answer took longer than {time_left:.0f} s") from None
            if item is None:
                break
            if isinstance(item, Exception):
                raise item
            # tokens and text are handled here, in the caller's thread: the query log and the page live here
            if item.done:  # the last piece carries the token counts
                finished = True
                written = item.eval_count
                query_log.add_tokens(item.prompt_eval_count, item.eval_count)
            piece = item.message.content or ""
            if piece:
                text.append(piece)
                on_text(piece)
            calls.extend(item.message.tool_calls or [])
    finally:
        stop.set()  # whatever ended this (an answer, an error, the time limit): the worker stops reading
    if not finished:
        raise model_call.ModelUnavailableError("the model's answer was cut off before it finished")
    log_if_empty("".join(text), calls, written)
    return Message(role="assistant", content="".join(text), tool_calls=calls or None)


def chat_stream(messages: list[dict[str, str]], model: str | None = None) -> Generator[str, None, None]:
    """Like chat, but yields the reply piece by piece as the model writes it.

    Connecting (up to the first piece) gets the timeout and one retry. If the caller stops reading,
    closing this generator closes the HTTP stream, so Ollama stops generating.
    """
    model = model or require_env("LLM_MODEL")
    client = Client(host=require_env("OLLAMA_URL"), timeout=model_call.TIMEOUT_SECONDS)

    def start() -> tuple[ChatResponse | None, Iterator[ChatResponse]]:
        stream = client.chat(
            model=model,
            messages=messages,
            format="json",
            options=options(),
            keep_alive=model_call.KEEP_ALIVE,
            stream=True,
        )
        return next(stream, None), stream  # next() makes the connection now, inside the retry

    first, stream = model_call.call_model(start, "language", model)
    try:
        for part in itertools.chain([first] if first is not None else [], stream):
            if part.done:  # the last piece carries the token counts
                query_log.add_tokens(part.prompt_eval_count, part.eval_count)
            yield part.message.content or ""
    finally:
        close = getattr(stream, "close", None)
        if close is not None:
            close()  # closes the HTTP stream: Ollama stops generating
