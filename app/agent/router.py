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

The proposed write stays on the server, in the database (proposals.py), so it survives a restart.
Confirm sends only the key, so what gets saved is exactly what the page showed. A double click or a
retry sends the same key: confirm_write runs it once. Tool results can hold note text: they go to the user's own page, never to logs.
"""

import asyncio
import json
import logging
import os
import re
import threading
import time
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, field_validator
from starlette.concurrency import run_in_threadpool

from app.agent.agent import (
    FAILED_CHECK,
    NOT_UNDERSTOOD,
    AgentResult,
    Event,
    PendingWrite,
    confirm_card,
    crisis_result,
    is_write,
    run_agent,
    same_text,
    still_waiting,
    without_ids,
)
from app.agent.chat import LEFT_PENDING, NOT_RUN, NOT_SAVED, recall
from app.agent import proposals
from app.agent.conversations import Conversation, Conversations
from app.agent.facts import Fact, forget_fact, list_facts
from app.agent.hybrid import run_hybrid
from app.agent.memory import CANCELLED, NOTES_UNSEARCHED, for_memory
from app.agent.proposals import Card
from app.agent.tools import collecting_citations, default_registry, reporting_reads
from app.agent.writes import confirm_write
from app.ask_notes.answer import NOT_FOUND, REFUSAL, Citation
from app.ask_notes.input_check import (
    ADVICE,
    ADVICE_IN_ANSWER,
    CRISIS,
    OUT_OF_SCOPE,
    after_medical_warning,
    emergency_level,
    emergency_message,
    list_level,
    undoes_warning,
)
from app.ask_notes.router import reject_nul
from app.core import llm, query_log
from app.core.auth_router import CurrentUser
from app.core.db import DATABASE_DOWN, is_database_down
from app.core.model_call import ModelUnavailableError
from app.core.request_limits import StrictRequest

logger = logging.getLogger(__name__)

router = APIRouter(tags=["agent"])
conversations = Conversations()


def forget_chats(user_id: str) -> None:
    """Every open web chat of this user forgets its memory. app/api.py hands this to the delete routes of the earlier projects."""
    conversations.forget_memories(user_id)


def drop_chats(user_id: str) -> None:
    """A deleted account keeps no chat. app/api.py hands this to the delete account route."""
    conversations.drop_user(user_id)


MAX_TRACE_CHARS = 2000  # a tool result longer than this is cut in the trace (the model still gets all of it)
FAILED = "The agent failed. Try again."
CARD_GONE = "This card has expired or was already handled. Ask again."

# How a run ended, for the query log. Waiting for the user has its own outcome: an empty one would look like a crash.
# If askNotes runs twice in one question, the row keeps the last call's scope, chunks and quote check.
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
    elif result.stop_reason == "answered" and same_text(result.answer, NOTES_UNSEARCHED):
        trace.outcome = "error"
    elif result.stop_reason == "answered" and same_text(result.answer, NOT_FOUND):
        # askNotes found nothing (the rerank cutoff, or the model said so): countable as a false refusal
        trace.outcome = "not_found"
    elif result.stop_reason == "answered" and any(same_text(result.answer, stopped) for stopped in (REFUSAL, ADVICE_IN_ANSWER)):
        trace.outcome = "refused"  # the quote check failed twice, or the answer gave medical advice twice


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


def answer(question: str, conversation: Conversation, emit: Any, user_id: str, conversation_id: str,
           stopped: threading.Event | None = None) -> AgentResult:
    """Run the agent for this user, with this conversation's memory. A proposed write is kept until the user decides.
    If the agent asked a clarifying question last time and this message answers it, that run goes on.
    A new request (ends with "?", "never mind", ...) or a late reply drops the question and starts fresh.

    Emergencies first, before the hybrid router too. A crisis gets only the crisis message. A medical
    emergency sends the warning at once, then runs as usual: the answer or Confirm card comes under it.
    A reply to a question asked under the warning gets the warning again."""
    crisis = crisis_result(question)
    if crisis is not None:
        with conversation.lock:
            conversation.next_turn()  # a pending question is dropped: this needs help now
            # Not kept in memory: these words never reach the model, not even in a later question's history.
        return crisis
    level = emergency_level(question)
    with conversation.lock:
        waiting, turn = conversation.next_turn()  # a newer message in this conversation makes this one stale
        paused = still_waiting(waiting, question)
        if paused is not None:
            conversation.reply_started(paused, turn)
        conversation.memory.warned |= level == "medical"
        warned = conversation.memory.warned
        memory = conversation.memory  # a delete during this run gives the chat a new one
        history = [] if paused else conversation.memory.context(recall(question, user_id))
    if paused is not None and paused.medical:  # "Today" answers a question asked under the warning
        level = "medical"
    if level == "medical":
        emit({"type": "emergency", "level": level, "message": emergency_message(level)})
    registry = default_registry(user_id)
    try:
        def reads(items: list[dict[str, Any]]) -> None:
            emit({"type": "found", "items": items})

        with after_medical_warning(warned), reporting_reads(reads), collecting_citations() as found:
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
            # after another lookup too, the quoted notes may not be what the answer rests on
            if [s.tool for s in result.steps if s.status == "ran"] == ["askNotes"]:
                result.answer = with_note_dates(question, result.answer, result.citations)
            remembered = with_sources(remembered, result.citations)
    except Exception:
        if paused is not None:  # the run failed, not the user: keep the question so a retry still answers it
            conversation.keep_question(paused, turn)
        raise
    if paused is not None and result.paused is None and result.stop_reason == "time_budget":
        # the reply ran out of time, not the user: keep the question so "Ask again" still answers it
        conversation.keep_question(paused, turn)
    if stopped is not None and stopped.is_set():  # the page left: nobody saw this reply, so it is not part of the chat
        if paused is not None:
            conversation.keep_question(paused, turn)
        return result
    conversation.reply_finished(turn)

    def keep_reply() -> None:
        with conversation.lock:
            if stopped is None or not stopped.is_set():  # the page can leave while this waits for the lock
                conversation.memory.add(question, remembered)
            elif paused is not None:
                conversation.keep_question(paused, turn)

    if result.paused is not None:
        conversation.keep_question(result.paused, turn)  # an older run never overwrites a newer one's question
        keep_reply()
    elif result.pending is not None:
        try:
            proposals.save(user_id, conversation_id, result.pending.key, result.pending.tool, result.pending.arguments,
                           question if conversation.memory is memory else None)
        except Exception:
            if paused is not None:  # no card was shown: a retry still answers the waiting question
                conversation.keep_question(paused, turn)
            raise
    else:
        keep_reply()
    return result


# not every "when": "What hurts when I run?" asks for no date
ASKS_WHEN = re.compile(r"^\W*(?:(?:and|so) )?when\b|\bwhen\W*$|\bsince when\b|\b(?:come|came) back\b", re.IGNORECASE)
FULL_DATE = re.compile(r"\b\d{4}\b|\b(?:january|february|march|april|may|june|july|august|september|october|november|december) \d{1,2}\b",
                       re.IGNORECASE)
MAX_DATES = 3  # more than this and the list says less than the Sources panel


def with_note_dates(question: str, answer: str, citations: list[Citation]) -> str:
    """The quoted notes' and documents' dates, when the user asks when and the answer gives no date: "You went back in January"."""
    if not ASKS_WHEN.search(question) or FULL_DATE.search(answer) or answer in (NOT_FOUND, REFUSAL, ADVICE_IN_ANSWER, NOTES_UNSEARCHED, *REFUSALS):
        return answer
    notes = sorted({c.note_date for c in citations if c.document_id is None and c.note_date})
    documents = sorted({c.doc_date for c in citations if c.document_id is not None and c.doc_date})
    if not 0 < len(notes) + len(documents) <= MAX_DATES:
        return answer
    sources = " and ".join(f"your {kind}{'s' if len(days) > 1 else ''} of "
                           + " and ".join(f"{day:%B} {day.day}, {day.year}" for day in days)
                           for kind, days in (("note", notes), ("document", documents)) if days)
    return f"{answer} (From {sources}.)"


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


def as_text(event: Event) -> str:
    return f"data: {json.dumps(event, default=str)}\n\n"


async def emergency_without_a_user(request: Request, refused: HTTPException | psycopg.OperationalError) -> Response | None:
    """The fixed emergency text for a question whose session could not be used, or None. It reads and saves nothing.
    With the database down the full check runs, as for any question; with no session only the lists do, not the guard model."""
    try:
        question = AgentRequest.model_validate(await request.json()).question
    except ValueError:  # not JSON, or not a question
        return None
    no_session = isinstance(refused, HTTPException)
    level = list_level(question) if no_session else await run_in_threadpool(emergency_level, question)
    if level is None:
        return None
    if level == "crisis":
        events = [done_event(AgentResult(answer=CRISIS, stop_reason="answered", model_calls=0, emergency="crisis"), 0.0)]
    else:
        reason = refused.detail["message"] if isinstance(refused, HTTPException) else DATABASE_DOWN  # type: ignore[index]
        events = [{"type": "emergency", "level": level, "message": emergency_message(level)}, {"type": "error", "message": reason}]
    return Response("".join(as_text(event) for event in events), media_type="text/event-stream")


class EmergencyFirst(APIRoute):
    """The session is looked up before the question is read, so a refusal here must not hide the emergency message."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def checked(request: Request) -> Response:
            try:
                return await handler(request)
            except (HTTPException, psycopg.OperationalError) as error:
                if not (error.status_code == 401 if isinstance(error, HTTPException) else is_database_down(error)):
                    raise
                emergency = await emergency_without_a_user(request, error)
                if emergency is None:
                    raise
                return emergency

        return checked


async def agent_stream(request: AgentRequest, user: CurrentUser) -> StreamingResponse:
    """The agent runs in a worker thread; each step it reports is sent to the page right away.

    If the user leaves, the run still finishes in the background: a thread can't be stopped, and the
    agent's own limits (MAX_STEPS, time budget, tool timeouts) bound how long that takes.
    """
    conversation = conversations.get(user.id, str(request.conversation_id))
    events: asyncio.Queue[Event] = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def emit(event: Event) -> None:  # called from the worker thread
        loop.call_soon_threadsafe(events.put_nowait, for_trace(event))

    stopped = threading.Event()  # Stop or a lost connection: the run goes on, its reply is dropped
    trace = query_log.start("agent", user.id)  # the task and the worker threads below see this trace

    async def work() -> None:
        started = time.monotonic()
        try:
            result = await run_in_threadpool(answer, request.question, conversation, emit, user.id,
                                             str(request.conversation_id), stopped)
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
        try:
            while True:
                event = await events.get()
                yield as_text(event)
                if event["type"] in ("done", "error"):
                    break
            await task
        finally:
            stopped.set()  # also after a whole reply, when the run has already kept what it keeps

    headers = {"X-Request-ID": str(trace.request_id)}
    return StreamingResponse(body(), media_type="text/event-stream", headers=headers)


router.add_api_route("/agent/stream", agent_stream, methods=["POST"], route_class_override=EmergencyFirst)


@router.post("/agent/confirm", response_model_exclude_none=True)  # details only for a query
def confirm_endpoint(request: ConfirmRequest, user: CurrentUser) -> ConfirmResult:
    """Confirm or Cancel one proposed write. Runs in a worker thread (a plain def), like the save itself."""
    key, chat_id = str(request.key), str(request.conversation_id)
    gone = HTTPException(status_code=404, detail=CARD_GONE)
    if request.decision == "cancel":
        tools = default_registry(user.id)

        def cancel_outcome(card: Card) -> Literal["cancelled", "left_pending"]:
            return "left_pending" if card.running and is_write(tools, card.tool) else "cancelled"

        card = proposals.remove(user.id, chat_id, key, cancel_outcome)
        if card is None:
            raise gone
        writes, outcome = is_write(tools, card.tool), cancel_outcome(card)
        message = LEFT_PENDING if outcome == "left_pending" else NOT_SAVED if writes else NOT_RUN
        remember(user.id, chat_id, card.question, CANCELLED if outcome == "cancelled" else message)
        return ConfirmResult(message=message, outcome=outcome)
    card = proposals.start(user.id, chat_id, key)
    if card is None:
        raise gone
    registry = default_registry(user.id)
    pending = PendingWrite(card.tool, card.arguments, key, is_write(registry, card.tool))
    try:
        result = confirm_write(pending, registry)
    except Exception as error:  # nothing was saved and the key was released: Confirm again retries it
        if not card.running:  # only the call that marked the card unmarks it: another may still be saving
            proposals.stop(user.id, key)
        logger.warning("confirmed write %s failed (%s)", card.tool, type(error).__name__)
        raise HTTPException(status_code=503, detail=f"Saving failed ({type(error).__name__}). Try again: "
                                                    "it can't save twice.") from error
    if result.outcome == "still_running":  # keep the card and its key: Confirm again checks on it
        return ConfirmResult(message=result.message, outcome="still_running")
    try:
        removed = proposals.remove(user.id, chat_id, key, result.outcome)
        if removed is None:
            proposals.record_confirmed(user.id, key, result.outcome)
    except psycopg.Error as error:  # the write already happened, so the user must not see an error. The row expires.
        logger.warning("write %s done, but its card was not removed (%s)", card.tool, type(error).__name__)
        removed = None
    if removed is not None:  # read now, not at the start: a delete may have cleared the question since
        # memory keeps the SQL and the columns too: "3 · 8" alone loses which average is which
        kept = f"{result.message}\n{result.details}" if result.details else result.message
        remember(user.id, chat_id, removed.question, kept)
    return ConfirmResult(message=result.message, outcome=result.outcome, details=result.details)


def remember(user_id: str, conversation_id: str, question: str | None, outcome: str) -> None:
    """The real outcome goes into the chat's memory, like the terminal chat. After a restart there is no chat to tell."""
    conversation = conversations.find(user_id, conversation_id)
    if conversation is not None and question is not None:
        with conversation.lock:
            conversation.memory.add(question, outcome)


@router.get("/facts")
def list_facts_endpoint(user: CurrentUser) -> FactList:
    return FactList(facts=list_facts(user.id))


@router.delete("/facts/{fact_id}", status_code=204)
def forget_fact_endpoint(fact_id: int, user: CurrentUser) -> None:
    """Delete a fact for good. 404 if it isn't yours. The chats forget too: one could still repeat it."""
    if not forget_fact(fact_id, user.id):
        raise HTTPException(status_code=404, detail="Fact not found.")
    forget_chats(user.id)
