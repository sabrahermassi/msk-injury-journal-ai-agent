"""The typed tool registry: every tool the agent can use, in one place.

Each tool has a name, a description (the model reads it to choose the tool), a Pydantic model
for its arguments, and a plain Python function that runs it. The Pydantic model is the single
source for both the JSON schema we show the model and the check on the arguments it sends back.

The model never runs anything: it only asks for a tool by name with some arguments.
Our code checks the arguments and runs the function.
"""

import json
import logging
import math
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import partial
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.ask_notes.answer import MIN_SCORE, Citation, ask
from app.ask_notes.stream_answer import AnswerStream
from app.ask_notes.ingest import ingest_note
from app.ask_notes.ingest_document import list_documents
from app.agent.database import SCHEMA, check_query, format_result, known_body_parts, plain_answer, run_query
from app.agent.facts import MAX_FACT_CHARS, save_fact
from app.ask_notes.retrieve import RetrievedChunk, retrieve
from app.core.env import require_env
from app.core.search_filters import SearchFilters

logger = logging.getLogger(__name__)


class UnknownToolError(Exception):
    """The model asked for a tool that is not in the registry."""


class NeedsConfirmationError(Exception):
    """A tool that changes data was run without the user's confirmation."""


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args_model: type[BaseModel]
    run: Callable[[Any], str]  # gets the checked arguments, returns a short text result
    writes: bool = False  # True for tools that change data: they run only after the user confirms
    # A read that sometimes needs the user's OK first: given the checked arguments, True = ask.
    confirm_if: Callable[[Any], bool] | None = None
    # Before asking for that OK: raises when the call can't work, so the model gets the error instead.
    # Returns the arguments as they will run, which is what the user is shown.
    check_first: Callable[[Any], BaseModel] | None = None
    # After the user's OK: what the page shows instead of the raw result, as (plain sentence, details).
    # askDatabase: "4 notes about knee." with the SQL and rows folded under it.
    confirmed: Callable[[Any], tuple[str, str]] | None = None
    # The result holds text someone else wrote (note text, rows from the journal). Anyone who
    # can get text into a note can hide instructions in it, so the agent labels these results as data.
    untrusted: bool = False


class ToolRegistry:
    """One user's tools: a dict from tool name to tool, plus the two things the loop needs from it."""

    def __init__(self, user_id: str, has_pdfs: Callable[[], bool] = lambda: False) -> None:
        self.user_id = user_id  # a confirmed write is claimed for this same user (confirm_write)
        self.has_pdfs = has_pdfs
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Tool {tool.name!r} is already registered")
        self._tools[tool.name] = tool

    def names(self) -> list[str]:
        return sorted(self._tools)

    def get(self, name: str) -> Tool:
        try:
            return self._tools[name]
        except KeyError:
            raise UnknownToolError(f"Unknown tool {name!r}. Available: {', '.join(self.names())}") from None

    def schemas(self) -> list[dict[str, Any]]:
        """The tool list in the format Ollama's chat(tools=...) expects."""
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.args_model.model_json_schema(),
                },
            }
            for tool in self._tools.values()
        ]

    def check(self, name: str, raw_args: dict[str, Any]) -> BaseModel:
        """The model's arguments checked against the tool's Pydantic model, without running anything.

        Raises UnknownToolError or pydantic.ValidationError (the agent turns them into tool results).
        """
        return self.get(name).args_model.model_validate(raw_args)

    def run(self, name: str, raw_args: dict[str, Any]) -> str:
        """Check the arguments, then run a tool that only reads. A tool that writes is refused here:
        it runs only through run_confirmed, after the user said yes (app/agent/writes.py)."""
        if self.get(name).writes:
            raise NeedsConfirmationError(f"{name} changes data and runs only after the user confirms")
        return self.get(name).run(self.check(name, raw_args))

    def run_confirmed(self, name: str, raw_args: dict[str, Any]) -> str:
        """Run a tool after the user confirmed it. Only confirm_write calls this, never the agent loop."""
        return self.get(name).run(self.check(name, raw_args))


# ---------- tool 1: calculator ----------


class CalculatorArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")  # unknown argument names are an error, not ignored

    # allow_inf_nan=False: the schema only checks the type, so "inf" and "nan" would pass as floats
    a: float = Field(description="The first number", allow_inf_nan=False)
    op: Literal["+", "-", "*", "/"] = Field(description="The operation")
    b: float = Field(description="The second number", allow_inf_nan=False)


def calculate(args: CalculatorArgs) -> str:
    """Plain code does the arithmetic: models are bad at exact numbers."""
    if args.op == "+":
        result = args.a + args.b
    elif args.op == "-":
        result = args.a - args.b
    elif args.op == "*":
        result = args.a * args.b
    else:
        if args.b == 0:
            raise ValueError("Cannot divide by zero")
        result = args.a / args.b
    if not math.isfinite(result):
        # 1e308 * 10 gives inf silently in Python; never hand that to the model as an answer
        raise ValueError("Result is too large to compute")
    return format_number(result)


def format_number(value: float) -> str:
    """Keep every digit: str() of a float round-trips exactly. Whole numbers lose the ".0".

    Not f"{value:g}": that keeps only 6 significant digits (1234568 becomes "1.23457e+06").
    """
    if value.is_integer():
        return str(int(value))
    return str(value)


CALCULATOR = Tool(
    name="calculator",
    description=(
        "Do exact arithmetic on two numbers: add, subtract, multiply or divide. "
        "Use it for any calculation, for example averages or differences between severity scores. "
        # the first call often left out "op" and had to be retried
        'Always send all three arguments, for example {"a": 12, "op": "+", "b": 30} for 12 + 30. '
        "Do not use it for dates or for questions about notes."
    ),
    args_model=CalculatorArgs,
    run=calculate,
)


# ---------- tools 2 and 3: search and ask, both over the same journal (Postgres) ----------
# Notes saved in the app (POST /notes) are in Postgres, so both tools read Postgres.

NOTE_PREVIEW_CHARS = 300  # enough for the model to see what a note is about
MAX_NOTES = 5
CHUNKS_TO_SEARCH = 20  # several chunks can come from one note: fetch more, keep the best one per note


class SearchNotesArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=1_000, description="What to look for, in plain words")
    body_part: str | None = Field(default=None, max_length=100, description="Only notes about this body part, for example knee")
    min_severity: int | None = Field(default=None, ge=1, le=10, description="Only notes with at least this severity, 1 to 10")


def search_notes(args: SearchNotesArgs, user_id: str) -> str:
    """Filter by the note fields, rank by meaning, one line per note. The same retrieval askNotes uses."""
    filters = SearchFilters(body_part=args.body_part, min_severity=args.min_severity)
    chunks = retrieve(args.query, require_env("EMBED_MODEL"), filters, CHUNKS_TO_SEARCH, user_id=user_id)
    best_per_note = {}
    for chunk in chunks:  # best first, so the first chunk of each note is its best
        if chunk.note_id is None:  # a PDF chunk: this tool lists notes only (retrieve() gives none unless asked)
            continue
        if chunk.score >= MIN_SCORE and chunk.note_id not in best_per_note:
            best_per_note[chunk.note_id] = chunk
    notes = list(best_per_note.values())[:MAX_NOTES]
    if not notes:
        return "No matching notes."
    report_found(notes)
    found = _citations.get()
    if found is not None:  # the notes it listed become the answer's Sources, like askNotes quotes (#14)
        found.extend(source(chunk) for chunk in notes)
    lines = [f"Found {len(notes)} notes, best first:"]
    for number, chunk in enumerate(notes, start=1):
        severity = chunk.severity if chunk.severity is not None else "unknown"
        preview = chunk.text[:NOTE_PREVIEW_CHARS] + ("..." if len(chunk.text) > NOTE_PREVIEW_CHARS else "")
        lines.append(
            f"{number}. note {chunk.note_id}, date {chunk.note_date or 'unknown'}, "
            f"body part {chunk.body_part or 'unknown'}, severity {severity}: {preview}"
        )
    return "\n".join(lines)


def search_notes_tool(user_id: str) -> Tool:
    return Tool(
        name="searchNotes",
        description=(
            "Find and list the user's injury notes about a topic, body part or severity. "
            "Use it when the user wants to see, list or find notes. "
            "Returns the matching notes with their date, body part and severity. It does not answer questions."
        ),
        args_model=SearchNotesArgs,
        run=partial(search_notes, user_id=user_id),
        untrusted=True,
    )


MAX_QUESTION_CHARS = 1_000


class AskNotesArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS, description="The user's question, in their own words")


# The checked quotes askNotes found during one run, so the page can link the answer to its notes.
# A context variable, like the query log: the tool runs in a worker thread with a copy of the run's context.
_citations: ContextVar[list[Citation] | None] = ContextVar("citations", default=None)


@contextmanager
def collecting_citations() -> Iterator[list[Citation]]:
    """Inside this block, every quote askNotes checks is added to the returned list."""
    found: list[Citation] = []
    token = _citations.set(found)
    try:
        yield found
    finally:
        _citations.reset(token)


_answer_stream: ContextVar[AnswerStream | None] = ContextVar("answer_stream", default=None)


@contextmanager
def streaming_answer(stream: AnswerStream) -> Iterator[None]:
    """Inside this block, askNotes sends its answer's text to the page while the model writes it (not checked yet)."""
    token = _answer_stream.set(stream)
    try:
        yield
    finally:
        _answer_stream.reset(token)


_reads: ContextVar[Callable[[list[dict[str, Any]]], None] | None] = ContextVar("reads", default=None)


@contextmanager
def reporting_reads(report: Callable[[list[dict[str, Any]]], None] | None) -> Iterator[None]:
    """Inside this block, the note tools say which notes and PDF pages their search found: never their text."""
    token = _reads.set(report)
    try:
        yield
    finally:
        _reads.reset(token)


def report_found(chunks: list[RetrievedChunk]) -> None:
    report = _reads.get()
    if report is None:
        return
    found: dict[tuple[str, int | None, int | None], dict[str, Any]] = {}
    for chunk in chunks:  # one entry for a note, and one for each page of a PDF
        day = chunk.note_date.isoformat() if chunk.note_date else None
        if chunk.note_id is not None:
            found.setdefault(("note", chunk.note_id, None),
                             {"kind": "note", "note_id": chunk.note_id, "date": day, "body_part": chunk.body_part})
        else:
            found.setdefault(("pdf", chunk.document_id, chunk.page),
                             {"kind": "pdf", "document_id": chunk.document_id, "page": chunk.page, "title": chunk.title or "PDF", "date": day})
    report(list(found.values()))


class ReadsGate:
    """One tool call's reports. Closed when the call is over, so a thread that ran out of time sends nothing late."""

    def __init__(self) -> None:
        self.report = _reads.get()
        self.lock = threading.Lock()

    def send(self, found: list[dict[str, Any]]) -> None:
        with self.lock:
            if self.report:
                self.report(found)

    def close(self) -> None:
        with self.lock:
            self.report = None


def keep_citations(found: list[Citation]) -> None:
    """Add one accepted tool call's quotes to the run's list, if a run is collecting.

    Called by run_with_timeout only when the tool's result is used, never from inside the tool:
    a call that timed out keeps running in its thread, and its late quotes must not reach the answer.
    """
    run = _citations.get()
    if run is not None:
        run.extend(found)


SOURCE_CHARS = 160  # a found note's quote in Sources: its first words, the click opens the whole note


def source(chunk: RetrievedChunk) -> Citation:
    """A note searchNotes found, as a source the page can show and open (its whole best chunk is highlighted)."""
    quote = chunk.text[:SOURCE_CHARS].rstrip() + ("…" if len(chunk.text) > SOURCE_CHARS else "")
    return Citation(note_id=chunk.note_id, chunk_id=chunk.chunk_id, start=chunk.start, end=chunk.end, quote=quote,
                    note_date=chunk.note_date)


def dated(citation: Citation) -> str:
    """The quote's note date as the model reads it: a follow-up "When was that?" needs it.
    "dated 2026-03-22", not "date 2026-03-22": the model copied "on date 2026-03-22" (#5)."""
    day = citation.doc_date if citation.document_id is not None else citation.note_date
    return f"dated {day.isoformat()}" if day else "no date"


def source_label(citation: Citation) -> str:
    """Where a quote comes from: "note 4", or for a PDF its document and page."""
    if citation.document_id is None:
        return f"note {citation.note_id}"
    return f"document {citation.document_id}, page {citation.page}"


NOT_ANSWERED = "No checked answer: "  # what askNotes returns when ask() refused; the agent and the router read this prefix


def typo(word: str, name: str) -> bool:
    """Two neighbouring letters swapped, or one letter missing or extra in a long name. A looser match turned "should"
    into "shoulder", and "worst" and "write" into "wrist"."""
    if len(word) == len(name):
        wrong = [i for i, (a, b) in enumerate(zip(word, name)) if a != b]
        return len(wrong) == 2 and wrong[1] == wrong[0] + 1 and word[wrong[0]:wrong[1] + 1] == name[wrong[0]:wrong[1] + 1][::-1]
    shorter, longer = sorted((word, name), key=len)
    return len(name) >= 6 and any(longer[:i] + longer[i + 1:] == shorter for i in range(len(longer)))


def spelled(question: str, parts: list[str]) -> str:
    """A misspelled body part, spelled as the notes have it. "wen did my ankel start hurting" found the ankle
    note and the model still said it was not there. Short words and other first letters are left alone."""
    names = {word for part in parts for word in re.findall(r"[a-z]{4,}", part.lower())}

    def fix(found: re.Match[str]) -> str:
        word = found[0].lower()
        if word in names:
            return found[0]
        return next((name for name in sorted(names) if name[0] == word[0] and typo(word, name)), found[0])

    return re.sub(r"[A-Za-z]{5,}", fix, question)


NOT_A_BODY_PART = {"left", "right", "upper", "lower", "both", "side"}
WHERE_WORDS = NOT_A_BODY_PART | {"and", "the", "front", "outer", "inner", "outside", "inside", "middle", "top", "bottom", "area"}
# "when did I get back to running" names no body part. Only these phrasings: a "back" wrongly dropped loses the back notes.
GOING_BACK = re.compile(
    r"\b(?:get|gets|got|gotten|getting|go|goes|going|gone|went|come|comes|came|coming) back\b(?! (?:pain|ache|injury|spasm))"
    r"|(?<!\bmy )(?<!\blower )(?<!\bupper )(?<!\bthe )\bback (?=to (?:\w+ing|normal|work)\b)",
    re.IGNORECASE,
)


OTHER_FORM = {"foot": "feet", "feet": "foot", "calf": "calves", "calves": "calf"}


def parts_named(question: str, parts: list[str]) -> list[str]:
    """The words of the saved body parts that the question names: "knee" and "hip" in "is my knee or my hip worse"."""
    names = {word for part in parts for word in re.findall(r"[a-z]{3,}", part.lower())} - WHERE_WORDS
    said = set(re.findall(r"[a-z]+", GOING_BACK.sub(" ", question).lower()))
    found: set[str] = set()
    for name in names:
        other = OTHER_FORM.get(name)
        if other and (name in said or other in said):  # "foot" is not the start of "feet": look for both
            found |= {name, other}
        elif name in said or f"{name}s" in said:
            found.add(name)
        elif name.endswith("s") and name[:-1] in said:  # saved as "knees": "knee" finds both
            found.add(name[:-1])
    return sorted(found)


def ask_notes(args: AskNotesArgs, user_id: str) -> str:
    """Project 2's Ask My Notes: input check, retrieval, answer, quote check (the same ask() code)."""
    stream = _answer_stream.get()
    model = require_env("EMBED_MODEL")
    try:
        known = known_body_parts(user_id)
    except Exception as error:  # noqa: BLE001 - no body part list: ask with the words as typed rather than fail
        logger.warning("body part list unavailable (%s)", type(error).__name__)
        known = []
    question = spelled(args.question, known)
    result = ask(question, model, user_id=user_id, stream=stream, on_found=report_found, body_parts=parts_named(question, known))
    if result.refused:
        return f"{NOT_ANSWERED}{result.answer}"
    found = _citations.get()
    if found is not None:
        found.extend(result.citations)
    return f"Answer: {result.answer}{QUOTES_HEADER}{quote_lines(result.citations)}"


QUOTES_HEADER = "\nQuotes from the notes:\n"


def quote_lines(citations: list[Citation]) -> str:
    """askNotes' quotes as the model reads them, one per line."""
    return "\n".join(f'- "{citation.quote}" ({source_label(citation)}, {dated(citation)})' for citation in citations)


def ask_notes_tool(user_id: str) -> Tool:
    return Tool(
        name="askNotes",
        description=(
            "Answer a question about what the user's injury notes say, with quotes from the notes. "
            "Use it for questions like what a doctor said, what caused an injury, or whether something was recommended. "
            "Pass the user's question in their own words."
        ),
        args_model=AskNotesArgs,
        run=partial(ask_notes, user_id=user_id),
        untrusted=True,
    )


# ---------- tool 4: addNote, the first tool that writes ----------
# The model only proposes the note: it is saved after the user says yes, with an idempotency key (app/agent/writes.py).


class AddNoteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The same limits as POST /notes: one place in the app accepts notes, the rules match.
    text: str = Field(min_length=1, max_length=20_000, pattern=r"\S", description="The note, in the user's own words")

    @field_validator("text")
    @classmethod
    def no_nul_character(cls, text: str) -> str:
        if "\x00" in text:
            raise ValueError("must not contain the NUL character")
        return text


def add_note(args: AddNoteArgs, user_id: str) -> str:
    """Save the note with Project 2's ingest: fields, chunks, vectors. The same text saves once."""
    result = ingest_note(args.text, require_env("EMBED_MODEL"), user_id)
    # No note id: the user never needs it (#6). The Search page shows the note.
    return "Saved your note." if result.created else "This note was already saved."


def add_note_tool(user_id: str) -> Tool:
    return Tool(
        name="addNote",
        description=(
            "Save a new note in the user's injury journal. Use it only when the user asks in their message "
            "to save, add, log or write down a note. Pass the note in the user's own words. "
            "Nothing is saved until the user confirms."
        ),
        args_model=AddNoteArgs,
        run=partial(add_note, user_id=user_id),
        writes=True,
    )


# ---------- tool 5: rememberFact, long-term memory, a write like addNote ----------


class RememberFactArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fact: str = Field(
        min_length=1, max_length=MAX_FACT_CHARS, pattern=r"\S",
        description="One short fact about the user, in the user's own words, for example: I am right-handed",
    )

    @field_validator("fact")
    @classmethod
    def no_nul_character(cls, fact: str) -> str:
        if "\x00" in fact:
            raise ValueError("must not contain the NUL character")
        return fact


def remember_fact(args: RememberFactArgs, user_id: str) -> str:
    _, created = save_fact(args.fact, require_env("EMBED_MODEL"), user_id)
    # No fact id: the user never needs it (#6). /facts in the terminal chat lists the ids.
    return "Remembered." if created else "I already remember this."


def remember_fact_tool(user_id: str) -> Tool:
    return Tool(
        name="rememberFact",
        description=(
            "Remember one fact about the user for future chats. Use it only when the user asks you in their "
            "message to remember something about them. Not for injury notes: those go to addNote. "
            "Nothing is saved until the user confirms."
        ),
        args_model=RememberFactArgs,
        run=partial(remember_fact, user_id=user_id),
        writes=True,
    )


# ---------- tool 6: askDatabase, text to SQL ----------
# The model writes one SELECT on the journal view; database.py checks it and runs it as a read-only user.


class AskDatabaseArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sql: str = Field(min_length=1, max_length=2_000, description=f"One PostgreSQL SELECT query on {SCHEMA}")
    # Optional: qwen2.5:3b often leaves it out and retries the same call until the step limit. Left out
    # means unsure, so the user sees the SQL and decides: the safe side, never a silent guess of "high".
    confidence: Literal["high", "low"] = Field(
        default="low",
        description="high if the query surely answers the question, low if you are unsure what the user means",
    )


def ask_database(args: AskDatabaseArgs, user_id: str) -> str:
    return format_result(run_query(args.sql, user_id), hint_for=user_id)


def check_database_query(args: AskDatabaseArgs, user_id: str) -> AskDatabaseArgs:
    return AskDatabaseArgs(sql=check_query(args.sql, user_id), confidence=args.confidence)


def ask_database_confirmed(args: AskDatabaseArgs, user_id: str) -> tuple[str, str]:
    """After Run: a plain sentence for the user, and the SQL with the rows (no hint) folded under it."""
    result = run_query(args.sql, user_id)
    return plain_answer(result), format_result(result)


def ask_database_tool(user_id: str) -> Tool:
    return Tool(
        name="askDatabase",
        description=(
            "Answer questions that need counting, totals, averages, earliest or latest dates, or ranking across "
            f"all of the user's notes, by writing one PostgreSQL SELECT query. The only table is {SCHEMA}. "
            # Asked "How many notes do I have?" after knee questions, the model copied the old example
            # (WHERE body_part = 'knee') word for word, and got 0: body parts are stored like 'right knee'.
            "Count all notes: SELECT count(*) FROM journal. Filter only on what the question names. "
            "A body part may have a side ('right knee'): match it with ILIKE, for example body_part ILIKE '%ankle%'. "
            # "most painful" returned null, because DESC puts empty values first in Postgres
            "Some notes have no severity or body part: sort with ORDER BY severity DESC NULLS LAST. "
            # "What did I write in March 2026?" became a count with an ankle filter
            "To list the notes of a month or dates (searchNotes has no date filter): SELECT note_date, body_part, "
            "severity, text FROM journal WHERE note_date >= '2026-03-01' AND note_date < '2026-04-01' ORDER BY note_date. "
            # Without examples the model failed on rankings (the empty body part came first), "most notes in a month", averages
            # and arithmetic. They use other body parts and years than the golden set, so a test question is never an example.
            "How many times something hurt is a count, not a list: SELECT count(*) FROM journal WHERE body_part ILIKE "
            "'%elbow%' AND note_date >= '2020-01-01' AND note_date < '2021-01-01'. "
            "When something last hurt, filter body_part, never the note's words: SELECT max(note_date) FROM journal "
            "WHERE body_part ILIKE '%elbow%'. "
            "Is something getting better or worse: list its pain by date, never an average: SELECT note_date, severity "
            "FROM journal WHERE body_part ILIKE '%elbow%' AND severity IS NOT NULL ORDER BY note_date. "
            "Examples. The worst month (the most pain): SELECT to_char(note_date, 'FMMonth YYYY') AS month, "
            "max(severity) AS pain FROM journal WHERE severity IS NOT NULL AND note_date IS NOT NULL "
            "GROUP BY month ORDER BY pain DESC, avg(severity) DESC LIMIT 1. Most common body part: SELECT body_part, count(*) FROM journal WHERE body_part IS NOT NULL "
            "GROUP BY body_part ORDER BY count(*) DESC LIMIT 1. "
            # No text value like 'YYYY-MM' here: the agent refuses a query with a text value the question does not
            # mention, and the model copied that example 6 times in the golden run (db-3).
            "Busiest month of a year: SELECT extract(month FROM note_date) AS month, count(*) FROM journal "
            "WHERE note_date >= '2020-01-01' AND note_date < '2021-01-01' GROUP BY month ORDER BY count(*) DESC LIMIT 1. "
            "Average in a year: SELECT avg(severity) FROM journal WHERE severity IS NOT NULL "
            "AND note_date >= '2020-01-01' AND note_date < '2021-01-01'. "
            "How many points above 3 is the worst wrist note: SELECT max(severity) - 3 FROM journal "
            "WHERE body_part ILIKE '%wrist%'. "
            "How many points did the elbow drop between two dates: SELECT (SELECT max(severity) FROM journal "
            "WHERE body_part ILIKE '%elbow%' AND note_date = '2020-03-01') - (SELECT max(severity) FROM journal "
            "WHERE body_part ILIKE '%elbow%' AND note_date = '2020-04-01'). "
            "Use max() for each date: a date can have two notes, and a plain subquery with two rows is an error. "
            "Do the arithmetic in SQL, and answer with the number. "
            "Returns the SQL and the rows. Not for searching notes by topic: use searchNotes or askNotes."
        ),
        args_model=AskDatabaseArgs,
        run=partial(ask_database, user_id=user_id),
        untrusted=True,
        confirm_if=lambda args: args.confidence == "low",  # unsure: show the SQL and let the user decide
        check_first=partial(check_database_query, user_id=user_id),
        confirmed=partial(ask_database_confirmed, user_id=user_id),
    )


# ---------- tool 7: askUser, a clarifying question ----------
# Never run by the registry: the agent loop stops on it and the user's reply resumes the run.


class AskUserArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=300, pattern=r"\S", description="One short question for the user")


def never_run(args: AskUserArgs) -> str:
    raise RuntimeError("askUser is handled by the agent loop, never run as a tool")


ASK_USER = Tool(
    name="askUser",
    description=(
        "Ask the user one short question when their request is missing something you need and no tool can "
        "find it, for example which injury they mean or what a note should say. The user's answer comes back "
        "as this tool's result. Do not use it when a tool can find the answer."
    ),
    args_model=AskUserArgs,
    run=never_run,
)


def default_registry(user_id: str) -> ToolRegistry:
    """This user's registry. The model never sees or picks the user: it is no tool's argument."""
    registry = ToolRegistry(user_id, has_pdfs=lambda: bool(list_documents(user_id)))
    registry.register(CALCULATOR)
    registry.register(search_notes_tool(user_id))
    registry.register(ask_notes_tool(user_id))
    registry.register(add_note_tool(user_id))
    registry.register(remember_fact_tool(user_id))
    registry.register(ask_database_tool(user_id))
    registry.register(ASK_USER)
    return registry


def main() -> None:
    """Print what the model will see: uv run python -m app.agent.tools"""
    print(json.dumps(default_registry("nobody").schemas(), indent=2))


if __name__ == "__main__":
    main()
