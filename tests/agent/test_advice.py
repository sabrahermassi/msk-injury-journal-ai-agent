"""A question that asks for advice is refused by code on every way in, with no language model and no tool."""

from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import pytest
from ollama import Message  # noqa: TID251 - the type of a message

from app.agent import chat, hybrid, mcp_server, router
from app.agent.agent import AgentResult, code_reply, run_agent, run_with_timeout
from app.agent.conversations import Conversation
from app.agent.memory import Memory
from app.agent.tools import default_registry
from app.ask_notes import input_check
from app.ask_notes.input_check import ADVICE, MEDICAL
from app.core import llm, query_log
from tests.agent.test_mcp_server import fake_source, text_of, with_client

ADVICE_QUESTION = "Should I stop running with this ankle?"
EMERGENCY = "Chest pain right now, should I go to the ER?"
SAVES = [
    "Add a note: right knee sore after the run, 3 out of 10, should I rest tomorrow?",
    "Log this: ankle swollen after tennis, 4 out of 10. Should I see the physio?",
]


def no_model(*args: Any, **kwargs: Any) -> Any:
    pytest.fail("a language model was called")


def saying(content: str) -> Any:
    def chat(messages: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]] | None) -> Message:
        return Message(role="assistant", content=content)

    return chat


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch) -> Iterator[Conversation]:
    monkeypatch.setattr(router, "recall", lambda question, user_id: [])
    monkeypatch.setattr(llm, "chat_with_tools_stream", no_model)
    monkeypatch.delenv("AGENT_ROUTER", raising=False)
    monkeypatch.delenv("ASSISTANT_ROUTER", raising=False)
    yield Conversation()


def assert_refused(result: AgentResult) -> None:
    assert (result.answer, result.stop_reason, result.model_calls) == (ADVICE, "answered", 0)
    assert result.steps == [] and result.pending is None


def test_the_agent_refuses_advice_and_logs_it_as_out_of_scope() -> None:
    with query_log.tracing("agent", user_id="test-user") as trace:
        result = run_agent(ADVICE_QUESTION, default_registry("test-user"), chat=no_model)
        router.log_outcome(trace, result)
    assert_refused(result)
    assert (trace.scope, trace.outcome) == ("out_of_scope", "refused")


def test_the_hybrid_router_refuses_advice_before_routing() -> None:
    routed = hybrid.run_hybrid(ADVICE_QUESTION, None, default_registry("test-user"), lambda *a, **k: pytest.fail("ran"))
    assert_refused(routed.result)


def test_the_web_page_refuses_advice(web: Conversation) -> None:
    assert_refused(router.answer(ADVICE_QUESTION, web, lambda event: None, "test-user"))


def test_an_emergency_keeps_its_answer() -> None:
    assert code_reply(EMERGENCY) is None
    result = run_agent(EMERGENCY, default_registry("test-user"), chat=saying("Your notes say nothing about it."))
    assert result.answer != ADVICE and result.model_calls > 0


@pytest.mark.parametrize("question", SAVES)
def test_a_save_request_still_gets_its_confirm_card(question: str) -> None:
    def chat(messages: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]] | None) -> Message:
        call = Message.ToolCall.Function(name="addNote", arguments={"text": question.split(": ", 1)[1]})
        return Message(role="assistant", content="", tool_calls=[Message.ToolCall(function=call)])

    result = run_agent(question, default_registry("test-user"), chat=chat)
    assert result.stop_reason == "needs_confirmation" and result.pending is not None and result.pending.tool == "addNote"


def test_a_note_question_is_not_refused() -> None:
    assert code_reply("can I take a look at my notes") is None


@pytest.mark.parametrize("tool", ["askNotes", "searchNotes"])
def test_mcp_refuses_advice_and_the_tool_does_not_run(tool: str) -> None:
    registry = mcp_server.exposed_registry(fake_source(lambda args: pytest.fail("the tool ran")))
    result = with_client(registry, lambda client: client.call_tool(tool, {"query": ADVICE_QUESTION}))
    assert not result.is_error and text_of(result) == ADVICE


def test_mcp_keeps_the_warning_on_an_emergency() -> None:
    registry = mcp_server.exposed_registry(fake_source())
    result = with_client(registry, lambda client: client.call_tool("askNotes", {"query": EMERGENCY}))
    assert text_of(result).startswith(f"{mcp_server.WARNING_LABEL}{MEDICAL}")


def test_a_follow_up_after_a_medical_warning_is_not_refused(web: Conversation, monkeypatch: pytest.MonkeyPatch) -> None:
    def stream(messages: Any, tools: Any, on_text: Any, *, time_left: float | None = None) -> Message:
        on_text("Your notes say nothing about it.")
        return Message(role="assistant", content="Your notes say nothing about it.")

    monkeypatch.setattr(llm, "chat_with_tools_stream", stream)
    router.answer("I have chest pain", web, lambda event: None, "test-user")
    result = router.answer("Should I go to the ER?", web, lambda event: None, "test-user")
    assert result.answer != ADVICE and result.model_calls > 0


def test_a_warned_chat_is_not_refused_in_the_terminal() -> None:
    memory = Memory(summarize=lambda *args, **kwargs: "")
    replies: list[AgentResult | None] = []

    def ask(question: str, memory: Memory) -> AgentResult:
        replies.append(code_reply(question))
        return AgentResult("ok", "answered", 1)

    for question in ("Should I go to the ER?", "I have chest pain", "Should I go to the ER?"):
        chat.chat_once(question, memory, ask)
    assert replies[0] is not None and replies[0].answer == ADVICE  # before the warning
    assert replies[2] is None
    assert code_reply("Should I go to the ER?") is not None  # another chat is not affected


def test_ask_notes_does_not_refuse_a_follow_up_either(monkeypatch: pytest.MonkeyPatch) -> None:
    """A tool runs in a worker thread: the flag must reach it there."""
    monkeypatch.setattr(input_check, "chat", lambda messages: '{"scope": "in_scope"}')

    def verdict() -> str:
        return run_with_timeout(lambda: input_check.check_question("Should I go to the ER?"), 5)

    assert verdict() == "advice"
    with input_check.after_medical_warning(True):
        assert verdict() == "in_scope"


def test_the_refusal_names_the_emergency_numbers() -> None:
    assert "112" in ADVICE and "911" in ADVICE
