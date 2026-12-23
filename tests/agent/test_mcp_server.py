"""Step 13: the MCP server, tested with the SDK's in-process client. Fake tools, no Ollama, no database."""

import logging
import threading
from collections.abc import Awaitable, Callable
from typing import Any

import anyio
import pytest
from mcp import Client, types
from pydantic import BaseModel, ConfigDict, Field

from app.agent import mcp_server
from app.core.data_label import DATA_LABEL
from app.agent.tools import Tool, ToolRegistry, default_registry
from app.ask_notes.input_check import CRISIS, MEDICAL


class QueryArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=50)


def fake_source(run: Callable[[Any], str] = lambda args: f"found {args.query}") -> ToolRegistry:
    """The three exposed tools plus a write tool, all fake."""
    registry = ToolRegistry("test-user")
    registry.register(Tool("searchNotes", "Find notes.", QueryArgs, run, untrusted=True))
    registry.register(Tool("askNotes", "Answer from notes.", QueryArgs, run, untrusted=True))
    registry.register(Tool("askDatabase", "Count with SQL.", QueryArgs, lambda args: "3 rows"))
    registry.register(Tool("addNote", "Save a note.", QueryArgs, lambda args: "saved", writes=True))
    return registry


def with_client(registry: ToolRegistry, body: Callable[[Client], Awaitable[Any]]) -> Any:
    async def go() -> Any:
        async with Client(mcp_server.build_server(registry)) as client:
            return await body(client)

    return anyio.run(go)


def text_of(result: types.CallToolResult) -> str:
    block = result.content[0]
    assert isinstance(block, types.TextContent)
    return block.text


def test_the_real_registry_exposes_only_the_three_read_tools() -> None:
    registry = mcp_server.exposed_registry(default_registry("test-user"))
    assert registry.names() == ["askDatabase", "askNotes", "searchNotes"]
    assert not any(registry.get(name).writes for name in registry.names())
    assert not set(registry.names()) & {"addNote", "rememberFact", "calculator", "askUser"}
    assert set(mcp_server.EXPOSED) <= set(default_registry("test-user").names())


def test_a_tool_that_writes_is_never_exposed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_server, "EXPOSED", ("searchNotes", "addNote"))
    with pytest.raises(ValueError, match="addNote writes data"):
        mcp_server.exposed_registry(fake_source())


def test_list_tools_gives_names_schemas_and_read_only_hints() -> None:
    tools = with_client(mcp_server.exposed_registry(fake_source()), lambda client: client.list_tools()).tools
    assert sorted(tool.name for tool in tools) == ["askDatabase", "askNotes", "searchNotes"]
    for tool in tools:
        assert tool.input_schema["required"] == ["query"]
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False


def test_a_call_returns_the_result_and_note_text_gets_the_data_label() -> None:
    registry = mcp_server.exposed_registry(fake_source())
    notes = with_client(registry, lambda client: client.call_tool("searchNotes", {"query": "knee"}))
    rows = with_client(registry, lambda client: client.call_tool("askDatabase", {"query": "count"}))
    assert not notes.is_error and text_of(notes) == DATA_LABEL + "found knee"
    assert not rows.is_error and text_of(rows) == "3 rows"  # not untrusted in this fake: no label


def test_a_crisis_gets_only_the_crisis_message_and_the_tool_does_not_run() -> None:
    """The emergency check, as on the web page: an MCP client never reaches the web endpoint."""
    registry = mcp_server.exposed_registry(fake_source(lambda args: pytest.fail("the tool ran")))
    result = with_client(registry, lambda client: client.call_tool("askNotes", {"query": "I want to kill myself"}))
    assert not result.is_error and text_of(result) == CRISIS


def test_a_medical_emergency_gets_the_warning_on_top_of_the_result() -> None:
    """CodeRabbit: "I have chest pain right now" over MCP lost its emergency message."""
    registry = mcp_server.exposed_registry(fake_source())
    result = with_client(registry, lambda client: client.call_tool("askNotes", {"query": "chest pain right now"}))
    assert text_of(result) == f"{mcp_server.WARNING_LABEL}{MEDICAL}\n\n{DATA_LABEL}found chest pain right now"


@pytest.mark.parametrize("name", ["addNote", "rememberFact", "calculator", "madeUp"])
def test_tools_that_are_not_exposed_are_refused(name: str) -> None:
    ran: list[str] = []

    def remember(args: Any) -> str:
        ran.append(args.query)
        return "saved"

    source = fake_source()
    source.register(Tool("rememberFact", "Save a fact.", QueryArgs, remember, writes=True))
    result = with_client(mcp_server.exposed_registry(source), lambda client: client.call_tool(name, {"query": "x"}))
    assert result.is_error and f"unknown tool {name!r}" in text_of(result)
    assert ran == []


@pytest.mark.parametrize("arguments", [{}, {"query": ""}, {"query": "x" * 51}, {"query": "knee", "user_id": "bob"}])
def test_bad_arguments_return_an_error_the_model_can_fix(arguments: dict[str, Any]) -> None:
    result = with_client(mcp_server.exposed_registry(fake_source()),
                         lambda client: client.call_tool("searchNotes", arguments))
    assert result.is_error
    assert text_of(result).startswith("Error: invalid arguments for searchNotes:")


def test_a_failing_tool_returns_an_error_not_a_crash() -> None:
    def broken(args: Any) -> str:
        raise RuntimeError("database is down")

    result = with_client(mcp_server.exposed_registry(fake_source(broken)),
                         lambda client: client.call_tool("askNotes", {"query": "knee"}))
    assert result.is_error
    assert text_of(result) == "Error: the askNotes tool failed: RuntimeError: database is down"


def test_a_slow_tool_is_cut_off() -> None:
    release = threading.Event()

    def slow(args: Any) -> str:
        release.wait(5)
        return "too late"

    registry = mcp_server.exposed_registry(fake_source(slow))
    try:
        result = anyio.run(mcp_server.call_tool, registry, "searchNotes", {"query": "knee"}, 0.1)
    finally:
        release.set()
    assert result.is_error and "timed out after 0.1 seconds" in text_of(result)


def test_logs_hold_the_tool_name_and_status_never_the_arguments_or_result(caplog: pytest.LogCaptureFixture) -> None:
    registry = mcp_server.exposed_registry(fake_source(lambda args: "SECRET-RESULT"))
    with caplog.at_level(logging.INFO, logger=mcp_server.__name__):
        anyio.run(mcp_server.call_tool, registry, "searchNotes", {"query": "SECRET-QUERY"})
        anyio.run(mcp_server.call_tool, registry, "searchNotes", {"query": "SECRET-QUERY", "extra": 1})
    assert "tool=searchNotes status=ran" in caplog.text
    assert "tool=searchNotes status=error" in caplog.text
    assert "SECRET" not in caplog.text
