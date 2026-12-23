"""The query log: one row per question in the query_log table. IDs and numbers only, never text.

How it works:
- An endpoint starts a trace (`tracing(...)` or `start(...)`). The trace is stored in a context variable,
  so code deeper down (retrieval, the quote check, the model calls) can add facts to it without
  passing it through every function.
- Those helpers (`current()`, `add_tokens()`, `timed()`) do nothing when no trace is active, so the same
  code runs unchanged in tests, scripts and experiments.
- At the end the trace is saved. Saving never raises: a failed log write must never break an answer.
"""

import logging
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Literal

import httpx
import psycopg

from app.core.env import require_env

logger = logging.getLogger(__name__)

Feature = Literal["search", "ask_notes", "agent", "eval", "summary"]
QuoteCheck = Literal["passed", "retried", "failed"]
# needs_confirmation / needs_clarification: the run stopped to wait for the user (Run, Remember, Save, or a
# clarifying question). Before fix list #20 that was an empty outcome, the same as a crash.
Outcome = Literal["answered", "refused", "not_found", "error", "timeout", "needs_confirmation",
                  "needs_clarification"]  # the same labels as the CHECK rule in query_log.sql
Scope = Literal["in_scope", "out_of_scope", "urgent"]  # the same labels as the CHECK rule in query_log.sql
TimingField = Literal["retrieval_ms", "generation_ms"]


@dataclass
class QueryTrace:
    """Everything we keep about one question. No field may ever hold note text, question text or answers."""

    feature: Feature
    user_id: str = "demo"
    request_id: uuid.UUID = field(default_factory=uuid.uuid4)
    scope: Scope | None = None
    chunk_ids: list[int] = field(default_factory=list)
    scores: list[float] = field(default_factory=list)
    dropped_by_threshold: int | None = None
    quote_check: QuoteCheck | None = None
    outcome: Outcome | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    retrieval_ms: float | None = None
    generation_ms: float | None = None
    total_ms: float | None = None
    # Eval rows only (the eval harness fills these; real questions leave them None).
    run_id: str | None = None
    case_id: str | None = None
    search_mode: str | None = None
    k: int | None = None
    hit: bool | None = None
    recall: float | None = None
    reciprocal_rank: float | None = None
    faithful: bool | None = None  # the judge's verdict (step 10)
    answer_relevant: bool | None = None
    started: float = field(default_factory=time.perf_counter, repr=False)


_current: ContextVar[QueryTrace | None] = ContextVar("query_trace", default=None)


def current() -> QueryTrace | None:
    """The trace of the question being handled right now, or None (tests, scripts, experiments)."""
    return _current.get()


def add_tokens(input_tokens: int | None, output_tokens: int | None) -> None:
    """Add one model call's token counts. Ollama can leave them out, so None counts as 0."""
    trace = current()
    if trace is not None:
        trace.input_tokens += input_tokens or 0
        trace.output_tokens += output_tokens or 0


@contextmanager
def timed(name: TimingField) -> Iterator[None]:
    """Add the time spent inside the `with` block to retrieval_ms or generation_ms."""
    started = time.perf_counter()
    try:
        yield
    finally:
        trace = current()
        if trace is not None:
            elapsed = (time.perf_counter() - started) * 1000
            setattr(trace, name, (getattr(trace, name) or 0.0) + elapsed)


def failure_outcome(error: BaseException) -> Outcome:
    """'timeout' when the model was too slow (even after the retry), otherwise 'error'."""
    cause: BaseException | None = error
    while cause is not None:
        if isinstance(cause, (httpx.TimeoutException, TimeoutError)):
            return "timeout"
        cause = cause.__cause__
    return "error"


def start(feature: Feature, user_id: str = "demo") -> QueryTrace:
    """Begin a trace and make it the current one. Used by the streaming endpoint; most code uses tracing()."""
    trace = QueryTrace(feature=feature, user_id=user_id)
    _current.set(trace)
    return trace


INSERT = """
INSERT INTO query_log (
    request_id, feature, user_id, scope, chunk_ids, scores, dropped_by_threshold, quote_check, outcome,
    input_tokens, output_tokens, retrieval_ms, generation_ms, total_ms,
    run_id, case_id, search_mode, k, hit, recall, reciprocal_rank, faithful, answer_relevant
) VALUES (
    %(request_id)s, %(feature)s, %(user_id)s, %(scope)s, %(chunk_ids)s, %(scores)s, %(dropped_by_threshold)s,
    %(quote_check)s, %(outcome)s, %(input_tokens)s, %(output_tokens)s, %(retrieval_ms)s, %(generation_ms)s,
    %(total_ms)s, %(run_id)s, %(case_id)s, %(search_mode)s, %(k)s, %(hit)s, %(recall)s, %(reciprocal_rank)s,
    %(faithful)s, %(answer_relevant)s
)
"""


def as_row(trace: QueryTrace) -> dict[str, object]:
    """The trace as SQL parameters. Times are rounded to whole milliseconds."""

    def ms(value: float | None) -> int | None:
        return None if value is None else round(value)

    return {
        "request_id": trace.request_id, "feature": trace.feature, "user_id": trace.user_id,
        "scope": trace.scope, "chunk_ids": trace.chunk_ids, "scores": trace.scores,
        "dropped_by_threshold": trace.dropped_by_threshold, "quote_check": trace.quote_check,
        "outcome": trace.outcome, "input_tokens": trace.input_tokens, "output_tokens": trace.output_tokens,
        "retrieval_ms": ms(trace.retrieval_ms), "generation_ms": ms(trace.generation_ms),
        "total_ms": ms(trace.total_ms), "run_id": trace.run_id, "case_id": trace.case_id,
        "search_mode": trace.search_mode, "k": trace.k, "hit": trace.hit, "recall": trace.recall,
        "reciprocal_rank": trace.reciprocal_rank, "faithful": trace.faithful,
        "answer_relevant": trace.answer_relevant,
    }


# Short limits, so a slow, locked or unreachable database delays an answer by seconds at most.
CONNECT_TIMEOUT_S = 2  # Postgres treats anything under 2 as 2
WAIT_LIMITS = "-c statement_timeout=2000 -c lock_timeout=1000"  # milliseconds


def save(trace: QueryTrace) -> None:
    """Write the row. Never raises: if the database is down or slow, the answer still goes out."""
    try:
        url = require_env("DATABASE_URL")
        with psycopg.connect(url, connect_timeout=CONNECT_TIMEOUT_S, options=WAIT_LIMITS) as conn:  # noqa: TID251 - its own short time limits
            conn.execute(INSERT, as_row(trace))
    except Exception as error:  # noqa: BLE001 - logging must never break an answer
        logger.warning("query log write failed (%s), request %s", type(error).__name__, trace.request_id)


def finish(trace: QueryTrace) -> None:
    """Stop the clock and save."""
    trace.total_ms = (time.perf_counter() - trace.started) * 1000
    save(trace)


@contextmanager
def tracing(feature: Feature, user_id: str = "demo") -> Iterator[QueryTrace]:
    """Trace one question: everything inside the `with` block adds to the same row, saved at the end.

    If the block fails, the outcome becomes 'error' or 'timeout' and the error is raised again.
    """
    trace = QueryTrace(feature=feature, user_id=user_id)
    token = _current.set(trace)
    try:
        yield trace
    except BaseException as error:
        trace.outcome = failure_outcome(error)
        raise
    finally:
        _current.reset(token)
        finish(trace)
