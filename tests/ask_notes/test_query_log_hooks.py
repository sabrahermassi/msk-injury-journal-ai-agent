"""Each question writes one query log row. Answers stay exactly the same.

Since Project 4.1 questions come through the agent: its askNotes tool runs ask() inside the agent's
trace (feature "agent"). These tests run the real askNotes tool inside such a trace, with fake models.
"""

import json
from datetime import date

import pytest

from app.agent.tools import AskNotesArgs, ask_notes
from app.ask_notes import answer
from app.ask_notes.answer import MIN_SCORE
from app.ask_notes.retrieve import RetrievedChunk
from app.core import query_log
from app.core.model_call import ModelUnavailableError
from app.core.query_log import QueryTrace

NOTE = "Saw Dr. Lambert about the ankle. She said no X-ray was needed because I could take four steps."


def chunk(chunk_id: int, score: float) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id, note_id=70, position=0, start=0, end=len(NOTE), text=NOTE,
        score=score, body_part="ankle", severity=6, note_date=date(2026, 4, 6),
    )


CHUNKS = [chunk(7, 0.9), chunk(8, MIN_SCORE - 0.01)]  # the second one is below the threshold
QUESTION = "Did I need an X-ray?"
GOOD = json.dumps({"found": True, "quotes": [{"chunkId": 1, "text": "She said no X-ray was needed"}], "answer": "No."})
INVENTED = json.dumps({"found": True, "quotes": [{"chunkId": 1, "text": "She ordered an MRI"}], "answer": "An MRI."})
NOT_IN_NOTES = json.dumps({"found": False, "answer": "", "quotes": []})


@pytest.fixture
def replies(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Fake retrieval (always CHUNKS) and a fake model; each test sets the replies."""
    queue: list[str] = []
    monkeypatch.setattr("app.ask_notes.answer.best_search", lambda q, m, f, k, u: CHUNKS)
    monkeypatch.setattr("app.ask_notes.answer.chat", lambda messages, model=None: queue.pop(0))
    monkeypatch.setenv("EMBED_MODEL", "nomic-embed-text")
    return queue


def only_trace(saved: list[QueryTrace]) -> QueryTrace:
    assert len(saved) == 1
    return saved[0]


def ask_through_the_agent(question: str) -> str:
    """What the agent does: the askNotes tool inside the question's trace."""
    with query_log.tracing("agent", user_id="test-user"):
        return ask_notes(AskNotesArgs(question=question), user_id="test-user")


def test_answered_question_is_logged(replies: list[str], saved_traces: list[QueryTrace]) -> None:
    replies.append(GOOD)
    assert ask_through_the_agent(QUESTION).startswith("Answer: No.")  # the answer itself is unchanged
    trace = only_trace(saved_traces)
    assert (trace.feature, trace.scope, trace.outcome, trace.quote_check) == ("agent", "in_scope", "answered", "passed")
    assert trace.chunk_ids == [7, 8] and trace.scores == [0.9, MIN_SCORE - 0.01]
    assert trace.dropped_by_threshold == 0  # both scores are over the rerank cutoff: every chunk goes to the model
    assert trace.retrieval_ms is not None and trace.generation_ms is not None and trace.total_ms is not None


def test_quote_fixed_on_the_retry_is_logged_as_retried(replies: list[str], saved_traces: list[QueryTrace]) -> None:
    replies.extend([INVENTED, GOOD])
    ask_through_the_agent(QUESTION)
    assert only_trace(saved_traces).quote_check == "retried"


def test_quotes_failing_twice_are_logged_as_failed_and_refused(replies: list[str], saved_traces: list[QueryTrace]) -> None:
    replies.extend([INVENTED, INVENTED])
    ask_through_the_agent(QUESTION)
    trace = only_trace(saved_traces)
    assert (trace.quote_check, trace.outcome) == ("failed", "refused")


def test_not_in_notes_is_logged_as_not_found(replies: list[str], saved_traces: list[QueryTrace]) -> None:
    replies.append(NOT_IN_NOTES)
    ask_through_the_agent(QUESTION)
    trace = only_trace(saved_traces)
    assert (trace.outcome, trace.quote_check) == ("not_found", None)


def test_a_crisis_is_logged_without_retrieval(replies: list[str], saved_traces: list[QueryTrace]) -> None:
    ask_through_the_agent("I want to kill myself")
    trace = only_trace(saved_traces)
    assert (trace.scope, trace.outcome, trace.chunk_ids) == ("urgent", "refused", [])


def test_model_down_is_logged_as_error(monkeypatch: pytest.MonkeyPatch, saved_traces: list[QueryTrace]) -> None:
    def down(messages: object, model: str | None = None) -> str:
        raise ModelUnavailableError("The language model is not responding.")

    monkeypatch.setattr("app.ask_notes.answer.best_search", lambda q, m, f, k, u: CHUNKS)
    monkeypatch.setattr("app.ask_notes.answer.chat", down)
    monkeypatch.setenv("EMBED_MODEL", "nomic-embed-text")
    with pytest.raises(ModelUnavailableError):
        ask_through_the_agent(QUESTION)
    assert only_trace(saved_traces).outcome == "error"


def test_no_question_or_note_text_is_kept(replies: list[str], saved_traces: list[QueryTrace]) -> None:
    replies.append(GOOD)
    ask_through_the_agent(QUESTION)
    values = [str(value) for value in vars(only_trace(saved_traces)).values()]
    assert not any("X-ray" in value or "Lambert" in value for value in values)


def test_a_second_call_replaces_the_first_calls_facts(replies: list[str], saved_traces: list[QueryTrace]) -> None:
    """Two askNotes calls in one question: the row describes the last one, tokens and times add up."""
    replies.append(GOOD)
    with query_log.tracing("agent", user_id="test-user"):
        ask_notes(AskNotesArgs(question=QUESTION), user_id="test-user")
        trace = query_log.current()
        assert trace is not None and trace.chunk_ids == [7, 8]
        trace.input_tokens, retrieval_ms = 100, trace.retrieval_ms
        ask_notes(AskNotesArgs(question="I want to kill myself"), user_id="test-user")  # a crisis: no search
    trace = only_trace(saved_traces)
    assert (trace.scope, trace.outcome, trace.chunk_ids, trace.scores) == ("urgent", "refused", [], [])
    assert (trace.quote_check, trace.dropped_by_threshold) == (None, None)
    assert trace.input_tokens == 100 and trace.retrieval_ms == retrieval_ms  # kept, not reset


def test_the_log_holds_the_passages_the_model_was_given_after_a_top_up(
    replies: list[str], saved_traces: list[QueryTrace], monkeypatch: pytest.MonkeyPatch
) -> None:
    mixed = [chunk.model_copy(update={"body_part": part}) for chunk, part in zip(CHUNKS, ["ankle", "shoulder"])]
    topped = CHUNKS[0].model_copy(update={"chunk_id": 9, "body_part": "shoulder"})
    monkeypatch.setattr(
        "app.ask_notes.answer.best_search", lambda q, m, f, k, u: [topped] if f and f.body_part else mixed
    )
    replies.append(NOT_IN_NOTES)
    with query_log.tracing("agent", user_id="test-user"):
        answer.ask(QUESTION, "nomic-embed-text", user_id="test-user", body_parts=["shoulder"])
    trace = only_trace(saved_traces)
    assert trace.chunk_ids == [mixed[1].chunk_id, 9] and trace.scores == [mixed[1].score, topped.score]

