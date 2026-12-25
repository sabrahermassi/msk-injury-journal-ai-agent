"""The hybrid router. Fake embeddings and fake tools: no Ollama, no database."""

import math
from typing import Any

import pytest
from ollama import Message  # noqa: TID251 - the type of a message

from app.agent import hybrid, tools
from app.agent.agent import run_agent
from app.agent.memory import NOTES_UNSEARCHED
from app.agent.agent import AgentResult
from app.agent.hybrid import (Calibration, Decision, Label, Router, body_part_in, calibrate, neutral, rule, run_hybrid,
                                  shown_answer,
                                  search_arguments)
from app.agent.tool_choice import load_cases
from app.agent.tools import AskNotesArgs, SearchNotesArgs, Tool, ToolRegistry


def direction(degrees: float) -> list[float]:
    """A unit vector at this angle: a small angle between two texts = close meaning."""
    return [math.cos(math.radians(degrees)), math.sin(math.radians(degrees))]


# Each route's examples point one way. cos(10°) = 0.98, cos(40°) = 0.77, cos(60°) = 0.5.
EXAMPLES: dict[Label, list[str]] = {
    "searchNotes": ["list my wrist notes"],
    "askNotes": ["what did the doctor say"],
    "askDatabase": ["how many wrist notes"],
}
ANGLES = {"list my wrist notes": 0, "what did the doctor say": 90, "how many wrist notes": 180}


def router_for(question_angles: dict[str, float], **options: Any) -> Router:
    angles = {**ANGLES, **question_angles}
    return Router(embed=lambda text: direction(angles[text]), examples=EXAMPLES, prepare=str, **options)


def registry(ran: list[str], fail: bool = False) -> ToolRegistry:
    def search(args: SearchNotesArgs) -> str:
        ran.append(f"searchNotes {args.query} {args.body_part}")
        if fail:
            raise RuntimeError("database is down")
        return "Found 1 notes, best first:\n1. note 7, ..."

    def ask(args: AskNotesArgs) -> str:
        ran.append(f"askNotes {args.question}")
        return "Answer: rest it.\nQuotes from the notes:\n- \"rest\" (note 7)"

    tools = ToolRegistry("test-user")
    tools.register(Tool("searchNotes", "Find notes.", SearchNotesArgs, search, untrusted=True))
    tools.register(Tool("askNotes", "Answer from notes.", AskNotesArgs, ask, untrusted=True))
    return tools


def fake_agent(called: list[str]) -> Any:
    def agent(question: str, registry: ToolRegistry, **options: Any) -> AgentResult:
        called.append(question)
        return AgentResult(answer="from the agent", stop_reason="answered", model_calls=2)

    return agent


@pytest.fixture(autouse=True)
def no_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hybrid, "known_body_parts", lambda user_id: ["right knee", "lower back", "wrist"])


# ---------- the code rules ----------

@pytest.mark.parametrize(("question", "why"), [
    ("Save a note: my knee hurt today", "write"),
    ("Remember that I am left-handed", "write"),
    ("What is 17 * 23?", "calculator"),
    ("How many minutes are in 2.5 hours?", "calculator"),
    ("How many knee notes do I have?", "counting"),
    ("What is my average pain severity?", "counting"),
    ("When was my first ankle note?", "counting"),
    ("Find my ankle notes and tell me if the doctor mentioned rest", "several requests"),
    ("What did the doctor say? Also list my back notes", "several requests"),
    ("Is it getting better?", "follow-up"),
    ("What about my ankle", "follow-up"),
])
def test_rules_send_these_to_the_agent_before_any_embedding(question: str, why: str) -> None:
    def no_embedding(text: str) -> list[float]:
        raise AssertionError("a rule should decide first")

    assert rule(question) == why
    assert Router(embed=no_embedding, examples=EXAMPLES).decide(question) == Decision("agent", why)


@pytest.mark.parametrize("question", ["Show my knee notes", "What caused my knee pain?",
                                      "Find notes where the severity was 7 or more", "Did the doctor say I needed an X-ray?"])
def test_plain_questions_pass_the_rules(question: str) -> None:
    assert rule(question) is None


# ---------- the embedding decision ----------

def test_a_confident_match_routes_directly() -> None:
    decision = router_for({"show wrist notes": 10}).decide("show wrist notes")
    assert decision.route == "searchNotes"
    assert decision.score == pytest.approx(math.cos(math.radians(10)))


def test_a_low_score_goes_to_the_agent() -> None:
    decision = router_for({"vague": 45}, min_score=0.75, min_margin=0.0).decide("vague")  # 0.71 < 0.75
    assert decision.route == "agent"


def test_a_close_second_route_goes_to_the_agent() -> None:
    decision = router_for({"between": 44}, min_score=0.5, min_margin=0.05).decide("between")  # 0.72 vs 0.69
    assert decision.route == "agent"
    assert decision.reason.startswith("searchNotes")


def test_a_database_question_goes_to_the_agent_even_when_confident() -> None:
    decision = router_for({"tally wrist notes": 175}).decide("tally wrist notes")
    assert decision.route == "agent" and decision.reason.startswith("askDatabase")


# ---------- running a route ----------

def test_a_direct_route_runs_the_tool_with_no_model_call() -> None:
    ran: list[str] = []
    called: list[str] = []
    events: list[dict[str, Any]] = []
    routed = run_hybrid("show wrist notes", router_for({"show wrist notes": 5}), registry(ran),
                        fake_agent(called), on_event=events.append)
    assert routed.decision.route == "searchNotes"
    assert routed.result.model_calls == 0 and routed.result.stop_reason == "answered"
    assert routed.result.answer.startswith("Found 1 notes")
    assert [step.tool for step in routed.result.steps] == ["searchNotes"]
    assert ran == ["searchNotes show wrist notes wrist"] and called == []
    assert [event["type"] for event in events] == ["route", "tool"]


def test_ask_notes_gets_the_question_in_the_users_words() -> None:
    ran: list[str] = []
    routed = run_hybrid("what did the physio say", router_for({"what did the physio say": 85}), registry(ran),
                        fake_agent([]))
    assert routed.decision.route == "askNotes" and ran == ["askNotes what did the physio say"]


def test_everything_else_runs_the_agent_unchanged() -> None:
    ran: list[str] = []
    called: list[str] = []
    routed = run_hybrid("Save a note: knee sore", router_for({}), registry(ran), fake_agent(called))
    assert routed.decision == Decision("agent", "write")
    assert routed.result.answer == "from the agent" and called == ["Save a note: knee sore"] and ran == []


def test_a_failing_tool_falls_back_to_the_agent() -> None:
    called: list[str] = []
    routed = run_hybrid("show wrist notes", router_for({"show wrist notes": 5}), registry([], fail=True),
                        fake_agent(called))
    assert routed.result.answer == "from the agent" and called == ["show wrist notes"]
    assert routed.notes == ["searchNotes failed, sent to the agent"]


def test_a_failing_embedding_model_falls_back_to_the_agent() -> None:
    def down(text: str) -> list[float]:
        raise ConnectionError("ollama is down")

    called: list[str] = []
    routed = run_hybrid("show wrist notes", Router(embed=down, examples=EXAMPLES), registry([]), fake_agent(called))
    assert routed.decision.route == "agent" and routed.decision.reason == "router failed: ConnectionError"
    assert called == ["show wrist notes"]


def test_examples_are_embedded_once() -> None:
    embedded: list[str] = []

    def embed(text: str) -> list[float]:
        embedded.append(text)
        return direction(ANGLES.get(text, 5))

    router = Router(embed=embed, examples=EXAMPLES, prepare=str)
    router.decide("show wrist notes")
    router.decide("show wrist notes")
    assert len(embedded) == len(ANGLES) + 2


# ---------- searchNotes arguments, set by code ----------

@pytest.mark.parametrize(("question", "part"), [
    ("Show my knee notes", "knee"),
    ("List my notes about my lower back", "lower back"),
    ("Which notes mention my Right Knee?", "right knee"),
    ("Find my notes about running", None),
    ("Show notes about my left side", "left side"),
    ("Show notes about my left foot", None),  # "left" alone is not a body part
])
def test_body_part_in_the_question(question: str, part: str | None) -> None:
    assert body_part_in(question, ["right knee", "lower back", "left side"]) == part


def test_search_arguments_add_the_filters_the_question_names() -> None:
    assert search_arguments("Show my knee notes", "test-user") == {"query": "Show my knee notes", "body_part": "knee"}
    assert search_arguments("Find notes where the severity was 7 or more", "test-user")["min_severity"] == 7
    assert "min_severity" not in search_arguments("Find notes where the severity was 70 or more", "test-user")


def test_search_without_the_body_part_list_still_works() -> None:
    def down(user_id: str) -> list[str]:
        raise ConnectionError("database is down")

    assert search_arguments("Show my knee notes", "test-user", down) == {"query": "Show my knee notes"}


# ---------- the examples and the calibration ----------

def test_no_example_is_in_the_test_set() -> None:
    examples = {text.lower() for texts in hybrid.EXAMPLES.values() for text in texts}
    assert not examples & {case.question.lower() for case in load_cases()}


def test_every_route_has_examples() -> None:
    assert set(hybrid.EXAMPLES) == {"searchNotes", "askNotes", "askDatabase", "calculator", "write", "chat"}
    assert all(len(texts) >= 6 for texts in hybrid.EXAMPLES.values())


def test_calibration_leaves_each_example_out() -> None:
    examples: dict[Label, list[str]] = {"searchNotes": ["s1", "s2"], "askNotes": ["a1", "a2"]}
    angles = {"s1": 0, "s2": 10, "a1": 90, "a2": 100}
    router = Router(embed=lambda text: direction(angles[text]), examples=examples, prepare=str)
    rows = calibrate(router, [0.9, 0.999], [0.0])
    assert rows == [Calibration(0.9, 0.0, 4, [], 4), Calibration(0.999, 0.0, 0, [], 4)]


def test_calibration_lists_the_wrong_routes_and_skips_examples_a_rule_catches() -> None:
    examples: dict[Label, list[str]] = {"searchNotes": ["s1", "s2"], "askNotes": ["a1"],
                                        "askDatabase": ["d1", "how many notes"]}
    angles = {"s1": 0, "s2": 5, "a1": 90, "d1": 3, "how many notes": 0}  # d1 sits among the search examples
    router = Router(embed=lambda text: direction(angles[text]), examples=examples, prepare=str)
    row = calibrate(router, [0.9], [0.0])[0]
    assert row.direct == 3  # s1, s2, a1; "how many notes" is skipped: the counting rule catches it
    assert row.wrong == ["askDatabase example -> searchNotes 1.00: d1"]


def test_neutral_hides_the_body_part() -> None:
    assert neutral("Show my right knee notes") == "Show my body part notes"
    assert neutral("What did the doctor say about my lower back and ankles?") == (
        "What did the doctor say about my body part and body part?")
    assert neutral("Find my notes about running") == "Find my notes about running"


def test_examples_and_questions_are_compared_without_their_body_part() -> None:
    seen: list[str] = []

    def embed(text: str) -> list[float]:
        seen.append(text)
        return direction(0)

    Router(embed=embed, examples={"searchNotes": ["List my wrist notes"]}).decide("Show my knee notes")
    assert sorted(seen) == ["List my body part notes", "Show my body part notes"]


# ---------- conversation memory: a direct answer is kept as ids, never note text ----------

def test_memory_keeps_the_note_ids_of_a_direct_answer_not_its_text() -> None:
    ran: list[str] = []
    routed = run_hybrid("show wrist notes", router_for({"show wrist notes": 5}), registry(ran), fake_agent([]))
    assert routed.direct and "note 7" in routed.result.answer
    assert routed.remembered() == (
        "(Shown to the user directly from searchNotes: notes 7. The note text is not kept here.)")


def test_memory_keeps_the_agents_checked_answer_as_is() -> None:
    routed = run_hybrid("Save a note: knee sore", router_for({}), registry([]), fake_agent([]))
    assert not routed.direct and routed.remembered() == "from the agent"


def test_memory_keeps_the_agents_answer_after_a_failed_direct_route() -> None:
    routed = run_hybrid("show wrist notes", router_for({"show wrist notes": 5}), registry([], fail=True),
                        fake_agent([]))
    assert not routed.direct and routed.remembered() == "from the agent"


# ---------- a direct route shows the answer, not the tool's raw text ----------

def test_a_direct_ask_notes_shows_only_the_answer() -> None:
    text = 'Answer: No X-ray was needed.\nQuotes from the notes:\n- "no X-ray was needed" (note 70, dated 2026-03-05)'
    assert shown_answer("askNotes", text) == "No X-ray was needed."
    assert shown_answer("askNotes", "No checked answer: I could not find that in your notes.") == (
        "I could not find that in your notes.")


def test_a_direct_search_notes_list_has_no_note_ids() -> None:
    text = ("Found 2 notes, best first:\n1. note 7422, date 2026-04-06, body part knee, severity 6: Twisted.\n"
            "2. note 9, date unknown, body part unknown, severity unknown: Sore.")
    assert shown_answer("searchNotes", text) == (
        "Found 2 notes, best first:\n1. 2026-04-06 · knee · severity 6: Twisted.\n2. unknown · unknown · severity unknown: Sore.")


def test_code_answers_a_statement_before_the_router_and_the_agent() -> None:
    """"I had a stroke of luck, no fracture" went to the agent, which made up SQL."""
    from app.agent.agent import OFFER_TO_SAVE

    called: list[str] = []
    routed = run_hybrid("I had a stroke of luck, no fracture", router_for({}), registry([]), fake_agent(called))
    assert routed.result.answer == OFFER_TO_SAVE and called == [] and not routed.direct


def test_an_answer_that_says_quotes_from_the_notes_is_not_cut_short() -> None:
    """The answer stopped at its own "Quotes from the notes:" and the page got "The instruction was:"."""
    from datetime import date

    from app.ask_notes.answer import Citation

    citation = Citation(note_id=70, chunk_id=1, start=0, end=4, quote="rest", note_date=date(2026, 3, 5))
    answer = "The instruction was:\nQuotes from the notes: rest for two days."
    text = f'Answer: {answer}\nQuotes from the notes:\n- "rest" (note 70, dated 2026-03-05)'
    assert shown_answer("askNotes", text, [citation]) == answer


def test_a_direct_search_shows_note_text_as_written() -> None:
    """The page's id filter rewrote the user's own note text ("repeat note 3 exercises")."""
    def search(args: SearchNotesArgs) -> str:
        return "Found 1 notes, best first:\n1. note 7, date 2026-04-06, body part knee, severity 2: repeat note 3 exercises (fact 2)"

    tools = ToolRegistry("test-user")
    tools.register(Tool("searchNotes", "Find notes.", SearchNotesArgs, search, untrusted=True))
    routed = run_hybrid("show knee notes", router_for({"show knee notes": 5}), tools, fake_agent([]))
    assert routed.result.as_shown
    assert routed.result.answer.endswith("repeat note 3 exercises (fact 2)")


def test_a_code_reply_still_shows_its_route() -> None:
    """Under AGENT_ROUTER=hybrid a code reply had no router row on the page and no log line."""
    events: list[dict[str, Any]] = []
    run_hybrid("I had a stroke of luck, no fracture", router_for({}), registry([]), fake_agent([]),
               on_event=events.append)
    assert events == [{"type": "route", "route": "code", "reason": "answered by code", "seconds": 0.0}]


# ---------- Experiment 5: askNotes' answer shows while the model writes it ----------

def streaming_registry(pieces: list[str], fail: bool = False) -> ToolRegistry:
    """An askNotes that sends its answer in pieces to whoever is listening, like the real one."""
    def ask(args: AskNotesArgs) -> str:
        stream = tools._answer_stream.get()
        assert stream is not None
        for piece in pieces:
            stream.text(piece)
        if fail:
            raise RuntimeError("the model is down")
        return "Answer: " + "".join(pieces) + "\nQuotes from the notes:\n- \"rest\" (note 7)"

    registry = ToolRegistry("test-user")
    registry.register(Tool("askNotes", "Answer from notes.", AskNotesArgs, ask, untrusted=True))
    return registry


def test_the_answer_reaches_the_page_before_the_tool_result() -> None:
    events: list[dict[str, Any]] = []
    run_hybrid("what did the physio say", router_for({"what did the physio say": 85}),
               streaming_registry(["Rest ", "it."]), fake_agent([]), on_event=events.append)
    assert [e["type"] for e in events] == ["route", "text", "text", "tool"]
    assert "".join(e["text"] for e in events if e["type"] == "text") == "Rest it."


def test_a_note_id_in_the_draft_never_shows() -> None:
    events: list[dict[str, Any]] = []
    run_hybrid("what did the physio say", router_for({"what did the physio say": 85}),
               streaming_registry(["Rest it (note ", "7422, dated 2026-04-02)."]), fake_agent([]),
               on_event=events.append)
    shown = "".join(e["text"] for e in events if e["type"] == "text")
    assert "7422" not in shown and "note" not in shown.lower().replace("notes", "")


def test_a_failed_tool_clears_the_draft_before_the_agent_runs() -> None:
    events: list[dict[str, Any]] = []
    called: list[str] = []
    routed = run_hybrid("what did the physio say", router_for({"what did the physio say": 85}),
                        streaming_registry(["Rest it."], fail=True), fake_agent(called), on_event=events.append)
    assert routed.result.answer == "from the agent"
    assert [e["type"] for e in events] == ["route", "text", "reset"]


def test_late_text_from_a_tool_that_timed_out_is_ignored() -> None:
    events: list[dict[str, Any]] = []
    draft = hybrid.Draft(events.append)
    draft.text("Rest ")
    draft.close()
    draft.text("it.")  # the abandoned tool thread is still writing
    draft.reset()
    assert [e["type"] for e in events] == ["text", "reset"]


def test_searchnotes_does_not_stream() -> None:
    events: list[dict[str, Any]] = []
    run_hybrid("show wrist notes", router_for({"show wrist notes": 5}), registry([]), fake_agent([]),
               on_event=events.append)
    assert [e["type"] for e in events] == ["route", "tool"]


def test_the_body_parts_are_those_of_the_user_who_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    asked_for: list[str] = []

    def body_parts(user_id: str) -> list[str]:
        asked_for.append(user_id)
        return ["wrist"]

    monkeypatch.setattr(hybrid, "known_body_parts", body_parts)
    tools = registry([])
    run_hybrid("show wrist notes", router_for({"show wrist notes": 5}), tools, fake_agent([]))
    assert asked_for == [tools.user_id]


def test_a_failed_direct_route_tells_the_agent_that_the_notes_search_failed() -> None:
    given: dict[str, Any] = {}

    def agent(question: str, registry: ToolRegistry, **options: Any) -> AgentResult:
        given.update(options)
        return AgentResult("from the agent", "answered", 1)

    run_hybrid("show wrist notes", router_for({"show wrist notes": 5}), registry([], fail=True), agent)
    assert given["notes_failed"] is True


def test_the_agent_that_calls_no_tool_after_a_failed_direct_route_gives_the_fixed_message() -> None:
    def agent(question: str, tools: ToolRegistry, **options: Any) -> AgentResult:
        return run_agent(question, tools, chat=lambda messages, schemas: Message(role="assistant", content="Fine."),
                         **options)

    routed = run_hybrid("show wrist notes", router_for({"show wrist notes": 5}), registry([], fail=True), agent)
    assert routed.result.answer == NOTES_UNSEARCHED
