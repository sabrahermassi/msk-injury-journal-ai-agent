"""Project 4: the agent's web endpoints, for the Trace UI.

POST /agent/stream   ask a question. Server-Sent Events, one per step as it happens:
                         model_call, tool, then done (or error). Project 4.1: text events carry the
                         answer as it is written (not checked yet); reset clears text that was not the answer.
                         emergency comes first when the question has a medical emergency word: the warning
                         the page shows above the answer.
POST /agent/confirm  Confirm or Cancel a write the agent proposed, by its idempotency key.
GET /facts           the facts this user asked the agent to remember.
DELETE /facts/{id}   delete one for good.

Each question gets one query log row (feature "agent", ids and numbers only). Its id goes back in the
X-Request-ID header, so a bad answer can be traced to its row.

The proposed write stays on the server (conversations.py). Confirm sends only the key, so what gets
saved is exactly what the page showed. A double click or a retry sends the same key: confirm_write
runs it once. Tool results can hold note text: they go to the user's own page, never to logs.
"""

import asyncio
import json
import logging
import os
import time
from collections.abc import AsyncIterator
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from starlette.concurrency import run_in_threadpool

from app.agent.agent import (
    FAILED_CHECK,
    NOT_UNDERSTOOD,
    AgentResult,
    Event,
    confirm_card,
    crisis_result,
    run_agent,
    same_text,
    still_waiting,
    without_ids,
)
from app.agent.chat import LEFT_PENDING, NOT_RUN, NOT_SAVED, recall
from app.agent.conversations import Conversation, Conversations, Proposal
from app.agent.facts import Fact, forget_fact, list_facts
from app.agent.hybrid import run_hybrid
from app.agent.memory import CANCELLED, for_memory
from app.agent.tools import collecting_citations, default_registry
from app.agent.writes import confirm_write
from app.ask_notes.answer import NOT_FOUND, REFUSAL, Citation
from app.ask_notes.input_check import (
    ADVICE,
    OUT_OF_SCOPE,
    after_medical_warning,
    emergency_level,
    emergency_message,
    undoes_warning,
)
from app.ask_notes.router import reject_nul
from app.core import llm, query_log
from app.core.db import DATABASE_DOWN, is_database_down
from app.core.model_call import ModelUnavailableError
from app.core.request_limits import StrictRequest
from app.core.users import ONLY_USER

logger = logging.getLogger(__name__)

router = APIRouter(tags=["agent"])
conversations = Conversations()


def forget_chats() -> None:
    """Every open web chat forgets its memory. app/api.py hands this to the delete routes of the earlier projects."""
    conversations.forget_memories()


MAX_TRACE_CHARS = 2000  # a tool result longer than this is cut in the trace (the model still gets all of it)
FAILED = "The agent failed. Try again."

# How a run ended, for the query log. A run that stopped to ask the user (a save or query to confirm, a
# clarifying question) is logged as waiting (an empty outcome would look like a crash). askNotes sets scope,
# chunks and the quote check on the same row; if it runs twice in one question, the last call's values are kept.
OUTCOMES: dict[str, query_log.Outcome] = {
    "answered": "answered",
    "failed_check": "refused",
    "time_budget": "timeout",
    "max_steps": "error",
    "empty_reply": "error",
    "needs_confirmation": "needs_confirmation",
    "needs_clarification": "needs_clarification",
}
# Logged as refused and out of scope, not as "answered", so refusals can be counted.
REFUSALS = (OUT_OF_SCOPE, NOT_UNDERSTOOD, ADVICE)  # ADVICE: askNotes refused a question that asks for advice


def log_outcome(trace: query_log.QueryTrace, result: AgentResult) -> None:
    """The run decides the outcome (it replaces what askNotes set). A refusal, from the model or from code,
    is out of scope and refused."""
    trace.outcome = OUTCOMES.get(result.stop_reason)
    if result.stop_reason == "answered" and any(same_text(result.answer, refusal) for refusal in REFUSALS):
        trace.scope, trace.outcome = "out_of_scope", "refused"
    elif result.stop_reason == "answered" and same_text(result.answer, NOT_FOUND):
        trace.outcome = "not_found"  # askNotes found nothing (the rerank cutoff, or the model said so): countable as a false refusal
    elif result.stop_reason == "answered" and same_text(result.answer, REFUSAL):
        trace.outcome = "refused"  # askNotes' quote check failed twice


class AgentRequest(StrictRequest):
    conversation_id: UUID
    question: str = Field(min_length=1, max_length=2000, pattern=r"\S")

    @field_validator("question")
    @classmethod
    def no_nul_character(cls, question: str) -> str:
        return reject_nul(question)


class ConfirmRequest(StrictRequest):
    conversation_id: UUID
    key: UUID
    decision: Literal["confirm", "cancel"]


class ConfirmResult(BaseModel):
    message: str
    outcome: Literal["ran", "replayed", "still_running", "cancelled", "left_pending", "refused"]
    details: str | None = None  # a confirmed query: the SQL and the rows, folded under the message


class FactList(BaseModel):
    facts: list[Fact]


def for_trace(event: Event) -> Event:
    if event["type"] == "tool" and len(event["result"]) > MAX_TRACE_CHARS:
        return {**event, "result": event["result"][:MAX_TRACE_CHARS] + " …(cut)"}
    return event


def use_hybrid() -> bool:
    """AGENT_ROUTER=hybrid puts the router in front of the agent. Default: the agent alone."""
    value = os.environ.get("AGENT_ROUTER", "").strip()  # noqa: TID251 - optional, with a default
    return (value or "agent").lower() == "hybrid"


def answer(question: str, conversation: Conversation, emit: Any, user_id: str) -> AgentResult:
    """Run the agent for this user, with this conversation's memory. A proposed write is kept until the user decides.
    If the agent asked a clarifying question last time and this message answers it, that run goes on.
    A new request (ends with "?", "never mind", ...) or a late reply drops the question and starts fresh.

    Emergencies first, before the hybrid router too. A crisis gets only the crisis message. A medical
    emergency sends the warning at once, then runs as usual: the answer or Confirm card comes under it.
    A reply to a question asked under the warning gets the warning again."""
    crisis = crisis_result(question)
    if crisis is not None:
        with conversation.lock:
            conversation.paused = None  # a pending question is dropped: this needs help now
            conversation.turn += 1
            # Not kept in memory: these words never reach the model, not even in a later question's history.
        return crisis
    level = emergency_level(question)
    with conversation.lock:
        paused = still_waiting(conversation.paused, question)
        conversation.paused = None
        conversation.turn += 1
        turn = conversation.turn  # a newer message in this conversation makes this one stale
        conversation.memory.warned |= level == "medical"
        warned = conversation.memory.warned
        history = [] if paused else conversation.memory.context(recall(question, user_id))
    if paused is not None and paused.medical:  # "Today" answers a question asked under the warning
        level = "medical"
    if level == "medical":
        emit({"type": "emergency", "level": level, "message": emergency_message(level)})
    registry = default_registry(user_id)
    try:
        with after_medical_warning(warned), collecting_citations() as found:
            if paused is None and use_hybrid():  # an answer to a clarifying question always goes back to its run
                routed = run_hybrid(question, None, registry, history=history, on_event=emit, stream=llm.chat_with_tools_stream)
                result, remembered = routed.result, routed.remembered()  # a direct answer: ids only, no note text
            else:
                result = run_agent(question, registry, history=history, on_event=emit, resume=paused,
                                   stream=llm.chat_with_tools_stream)  # the answer's text reaches the page as written
                remembered = for_memory(result.answer, result.stop_reason)
        result.citations = unique(found)
        result.emergency = level
        if level == "medical" and result.stop_reason == "answered" and undoes_warning(result.answer):
            # a direct route's answer skips the agent's checks: it may still never undo the warning above it
            result.answer, result.stop_reason, result.citations = FAILED_CHECK, "failed_check", []
            remembered = for_memory(result.answer, result.stop_reason)
        if result.stop_reason == "answered":
            remembered = with_sources(remembered, result.citations)
    except Exception:
        if paused is not None:  # the run failed, not the user: keep the question so a retry still answers it
            with conversation.lock:
                if conversation.turn == turn:  # no newer message has started since this one
                    conversation.paused = paused
        raise
    if paused is not None and result.paused is None and result.stop_reason == "time_budget":
        # the reply ran out of time, not the user: keep the question so "Ask again" still answers it
        with conversation.lock:
            if conversation.turn == turn:
                conversation.paused = paused
    if result.paused is not None:
        with conversation.lock:
            if conversation.turn == turn:  # an older run must not overwrite a newer one's question
                conversation.paused = result.paused
            conversation.memory.add(question, remembered)
    elif result.pending is not None:
        conversation.proposals[result.pending.key] = Proposal(result.pending, question)
    else:
        with conversation.lock:
            conversation.memory.add(question, remembered)
    return result


def with_sources(remembered: str, citations: list[Citation]) -> str:
    """Memory keeps which notes the answer quoted and their dates, never their text. Asked
    "When was that?" after an ankle answer, the model said the date was not in the notes."""
    dates: dict[str, str] = {}
    for citation in citations:
        day = citation.doc_date if citation.document_id is not None else citation.note_date
        name = f"document {citation.document_id}" if citation.document_id is not None else f"note {citation.note_id}"
        dates.setdefault(name, day.isoformat() if day else "no date")
    if not dates:
        return remembered
    listed = ", ".join(f"{name} dated {when}" for name, when in dates.items())
    return f"{remembered}\n(Sources: {listed}.)"


def unique(citations: list[Citation]) -> list[Citation]:
    """Each quote once, in the order found: askNotes can run twice and find the same passage."""
    seen: set[tuple[int | None, int | None, int | None, int | None, int | None, str]] = set()
    kept = []
    for citation in citations:
        # a note quote is its place in the note; a PDF quote has no offsets, so it is its chunk (page) and words
        pdf = citation.document_id is not None
        place = (citation.note_id, citation.document_id, citation.start, citation.end, citation.chunk_id if pdf else None, citation.quote if pdf else "")
        if place not in seen:
            seen.add(place)
            kept.append(citation)
    return kept


def done_event(result: AgentResult, seconds: float) -> Event:
    """The last event. Citations only with a real answer: a stopped or failed run has nothing to back up.
    They hold quotes from the user's own notes: they go to the user's page, never to the logs."""
    pending = result.pending
    answered = result.stop_reason == "answered"
    return {
        "type": "done",
        # memory keeps the ids; the page never shows them (#6). A direct route's note text is shown as written.
        "answer": result.answer if result.as_shown else without_ids(result.answer),
        "stop_reason": result.stop_reason,
        "model_calls": result.model_calls,
        "seconds": round(seconds, 3),
        "pending": None if pending is None else {"key": pending.key, "tool": pending.tool,
                                                 "arguments": pending.arguments, "card": confirm_card(pending)},
        "citations": [citation.model_dump(mode="json") for citation in result.citations] if answered else [],
        "emergency": None if result.emergency is None else {"level": result.emergency,
                                                            "message": emergency_message(result.emergency)},
    }


@router.post("/agent/stream")
async def agent_stream(request: AgentRequest) -> StreamingResponse:
    """The agent runs in a worker thread; each step it reports is sent to the page right away.

    If the user leaves, the run still finishes in the background: a thread can't be stopped, and the
    agent's own limits (MAX_STEPS, time budget, tool timeouts) bound how long that takes.
    """
    conversation = conversations.get(str(request.conversation_id))
    events: asyncio.Queue[Event] = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def emit(event: Event) -> None:  # called from the worker thread
        loop.call_soon_threadsafe(events.put_nowait, for_trace(event))

    trace = query_log.start("agent", ONLY_USER)  # the task and the worker threads below see this trace

    async def work() -> None:
        started = time.monotonic()
        try:
            result = await run_in_threadpool(answer, request.question, conversation, emit, ONLY_USER)
            log_outcome(trace, result)
            last = done_event(result, time.monotonic() - started)
        except ModelUnavailableError as error:
            trace.outcome = query_log.failure_outcome(error)
            last = {"type": "error", "message": str(error)}
        except Exception as error:  # noqa: BLE001 - the page gets an error event instead of a cut stream
            trace.outcome = query_log.failure_outcome(error)
            logger.warning("agent run failed (%s), request %s", type(error).__name__, trace.request_id)
            last = {"type": "error", "message": DATABASE_DOWN if is_database_down(error) else FAILED}
        # Saved before the last event, so the row exists once the page has its answer. A database write:
        # kept off the event loop. Never raises.
        await run_in_threadpool(query_log.finish, trace)
        await events.put(last)

    task = asyncio.create_task(work())

    async def body() -> AsyncIterator[str]:
        while True:
            event = await events.get()
            yield f"data: {json.dumps(event, default=str)}\n\n"
            if event["type"] in ("done", "error"):
                break
        await task

    headers = {"X-Request-ID": str(trace.request_id)}
    return StreamingResponse(body(), media_type="text/event-stream", headers=headers)


@router.post("/agent/confirm", response_model_exclude_none=True)  # details only for a query
def confirm_endpoint(request: ConfirmRequest) -> ConfirmResult:
    """Confirm or Cancel one proposed write. Runs in a worker thread (a plain def), like the save itself."""
    key = str(request.key)
    conversation = conversations.find(str(request.conversation_id))
    proposal = conversation.proposals.get(key) if conversation else None
    if conversation is None or proposal is None:
        raise HTTPException(status_code=404, detail="No pending save with this key. Ask again.")
    if request.decision == "cancel":
        outcome: Literal["cancelled", "left_pending"] = "left_pending" if proposal.waiting else "cancelled"
        message = LEFT_PENDING if proposal.waiting else NOT_SAVED if proposal.pending.writes else NOT_RUN
        return finish(conversation, key, proposal, message, outcome)
    try:
        result = confirm_write(proposal.pending, default_registry(ONLY_USER))
    except Exception as error:  # nothing was saved and the key was released: Confirm again retries it
        logger.warning("confirmed write %s failed (%s)", proposal.pending.tool, type(error).__name__)
        raise HTTPException(status_code=503, detail=f"Saving failed ({type(error).__name__}). Try again: "
                                                    "it can't save twice.") from error
    if result.outcome == "still_running":  # keep the proposal and its key: Confirm again checks on it
        proposal.waiting = True
        return ConfirmResult(message=result.message, outcome="still_running")
    return finish(conversation, key, proposal, result.message, result.outcome, result.details)


def finish(conversation: Conversation, key: str, proposal: Proposal, message: str,
           outcome: Literal["ran", "replayed", "cancelled", "left_pending", "refused"],
           details: str | None = None) -> ConfirmResult:
    """The user decided: forget the proposal and remember the real outcome, like the terminal chat."""
    if conversation.proposals.pop(key, None) is not None:  # a double click only remembers it once
        with conversation.lock:
            # memory keeps the SQL and the columns too: "3 · 8" alone loses which average is which
            kept = CANCELLED if outcome == "cancelled" else f"{message}\n{details}" if details else message
            conversation.memory.add(proposal.question, kept)
    return ConfirmResult(message=message, outcome=outcome, details=details)


@router.get("/facts")
def list_facts_endpoint() -> FactList:
    return FactList(facts=list_facts(ONLY_USER))


@router.delete("/facts/{fact_id}", status_code=204)
def forget_fact_endpoint(fact_id: int) -> None:
    """Delete a fact for good. 404 if it isn't yours. The chats forget too: one could still repeat it."""
    if not forget_fact(fact_id, ONLY_USER):
        raise HTTPException(status_code=404, detail="Fact not found.")
    forget_chats()
