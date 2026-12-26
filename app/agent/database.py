"""askDatabase, the text-to-SQL tool. The model writes one SELECT; our code decides
whether it runs.

The model only writes text. Before anything runs:

1. Clean: one statement, no comments, it starts with SELECT or WITH.
2. Wrap: SELECT * FROM (<the model's query>) AS q LIMIT 101. Postgres only accepts a read in there,
   and the row limit can't be removed.
3. Parse: Postgres itself parses and plans it (EXPLAIN, nothing runs): the same parser that would run
   it, not a guess with regular expressions. "SELECT 1; DROP TABLE notes" can't even be wrapped. The plan
   must read only the notes table, through the journal view, and change nothing.
4. Bound the result: Postgres cuts every value to 201 characters before sending it, at most 20 columns.
5. Run as a read-only user (READER_DATABASE_URL) that can read the journal view and nothing else,
   in a read-only transaction, with a time limit. If 1 to 3 ever miss something, Postgres still refuses.
   The view holds only the notes of the user set for the transaction, and the reader can't change that user.

The result returns the SQL with the rows, so the user can check what was counted. A database error
goes back as a fixed reason (safe_reason), never as Postgres's message, which can quote note text.
"""

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import sql

from app.core.db import is_database_down
from app.core.env import require_env

VIEW = "journal"
ALLOWED_TABLES = {"notes"}  # what the journal view reads; anything else in the plan is refused
ROW_LIMIT = 100
STATEMENT_TIMEOUT_MS = 5_000
MAX_CELL_CHARS = 200  # a long note text is cut in the result; the model needs the gist
MAX_COLUMNS = 20
CONNECT_TIMEOUT_SECONDS = 3  # psycopg waits 130 s by default; the statement timeout doesn't cover connecting
# Errors whose message quotes only the query's own words: safe to show, and the model can fix them.
SAFE_MESSAGES = {"42703": "unknown column", "42P01": "unknown table", "42601": "syntax error"}
# Every other error: a fixed reason only, by SQLSTATE (the first match wins).
REASONS = [
    ("42501", "not allowed: only the journal table can be read"),
    ("57014", "the query took too long"),
    ("0A000", "only reading is allowed"),
    ("25006", "only reading is allowed"),
    ("22", "a value could not be converted (type error)"),
    ("42883", "unknown function, or wrong argument types"),
    ("42804", "wrong type (type error)"),
    ("42803", "wrong use of count, max or avg: not inside WHERE, and no other column or ORDER BY without GROUP BY"),
    ("42", "the query is not valid"),
]
SCHEMA = (
    f"{VIEW}(id integer, note_date date, body_part text in lowercase like 'right knee', injury text, "
    "cause text, severity integer from 1 to 10, text text)"
)
STARTS_WITH_READ = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)


class UnsafeQueryError(ValueError):
    """The query was refused before it ran. The message goes back to the model."""


@dataclass(frozen=True)
class QueryResult:
    sql: str
    columns: list[str]
    rows: list[tuple[Any, ...]]
    more: bool  # there were more than ROW_LIMIT rows


def clean(sql: str) -> str:
    sql = sql.strip().removesuffix(";").strip()
    if not sql:
        raise UnsafeQueryError("the query is empty")
    if ";" in sql:
        raise UnsafeQueryError("only one statement is allowed, without ';' inside")
    if "--" in sql or "/*" in sql:
        raise UnsafeQueryError("comments are not allowed")
    if not STARTS_WITH_READ.match(sql):
        raise UnsafeQueryError("only a SELECT query is allowed")
    return sql


QUOTED = re.compile(r"('(?:[^']|'')*')")  # a string literal, with '' inside it
DESC_ALONE = re.compile(r"\bDESC\b(?!\s+NULLS\b)", re.IGNORECASE)


def nulls_last(sql: str) -> str:
    """Every DESC without a NULLS clause becomes DESC NULLS LAST, outside string literals.
    "What is my most painful injury?" ran ORDER BY severity DESC LIMIT 1 and got a note with no
    severity, because Postgres puts empty values first in DESC order. Told in the tool description, the
    3B model still left it out, so code adds it."""
    parts = QUOTED.split(sql)  # odd positions are the literals: left as they are
    return "".join(part if i % 2 else DESC_ALONE.sub("DESC NULLS LAST", part) for i, part in enumerate(parts))


ONE_AGGREGATE = re.compile(  # also "max(severity) - 5"
    r"^SELECT\s+(?:max|min|count|avg|sum)\s*\([^()]*\)(?:\s*[-+*/]\s*\d+)?(?:\s+AS\s+\w+)?\s+FROM\s", re.IGNORECASE)
SEVERAL_ROWS = re.compile(r"\b(?:GROUP\s+BY|UNION|INTERSECT|EXCEPT)\b", re.IGNORECASE)
# An OFFSET or FETCH changes the result, so an ORDER BY with one after it is left for Postgres to refuse.
LAST_ORDER_BY = re.compile(r"\s+ORDER\s+BY\s+(?:(?!\b(?:LIMIT|OFFSET|FETCH)\b)[\w\s,])+?(?=\s+LIMIT\s+\d+$|$)", re.IGNORECASE)


def without_useless_order(sql: str) -> str:
    """One max, count or avg gives one row, so its ORDER BY does nothing, and Postgres refuses it.
    qwen2.5:3b wrote "SELECT MAX(note_date) ... ORDER BY note_date" 3 times of 3, also after the refusal."""
    if not ONE_AGGREGATE.match(sql) or SEVERAL_ROWS.search(sql):
        return sql
    return LAST_ORDER_BY.sub("", sql)


def plan_nodes(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield node
    for child in node.get("Plans", []):
        yield from plan_nodes(child)


def check_plan(plan: dict[str, Any]) -> None:
    """Postgres's own plan of the query: it must change nothing and read only the allowed tables."""
    for node in plan_nodes(plan):
        if node.get("Node Type") in ("ModifyTable", "LockRows"):
            raise UnsafeQueryError("only reading is allowed")
        table = node.get("Relation Name")
        if table is not None and table not in ALLOWED_TABLES:
            raise UnsafeQueryError(f"only the {VIEW} table can be read")


def connect_reader() -> psycopg.Connection:
    """The read-only user: it can read the journal view and nothing else."""
    return psycopg.connect(require_env("READER_DATABASE_URL"), connect_timeout=CONNECT_TIMEOUT_SECONDS)  # noqa: TID251 - the read-only user


def read_as(conn: psycopg.Connection, user_id: str) -> None:
    """Open a read-only transaction in which the journal view holds this user's notes only.
    SET takes no parameters, so the user id is quoted by psycopg."""
    conn.read_only = True
    conn.execute(sql.SQL("SET LOCAL app.user_id = {}").format(sql.Literal(user_id)))


@contextmanager
def checked_query(model_sql: str, user_id: str) -> Iterator[tuple[psycopg.Connection, str, list[str]]]:
    """All the checks, without reading a row. Gives the open connection, the cleaned SQL and its column names."""
    model_sql = nulls_last(without_useless_order(clean(model_sql)))
    wrapped = f"SELECT * FROM ({model_sql}) AS q LIMIT {ROW_LIMIT + 1}"
    with connect_reader() as conn:
        try:
            read_as(conn, user_id)
            conn.execute(f"SET statement_timeout = {STATEMENT_TIMEOUT_MS}")
            explained = conn.execute(f"EXPLAIN (FORMAT JSON) {wrapped}").fetchone()
            assert explained is not None
            plan = explained[0] if isinstance(explained[0], list) else json.loads(explained[0])
            check_plan(plan[0]["Plan"])
            probe = conn.execute(f"SELECT * FROM ({model_sql}) AS q LIMIT 0")  # only the column names
            columns = [column.name for column in probe.description or []]
            check_columns(columns)
            yield conn, model_sql, columns
        except psycopg.Error as error:
            if is_database_down(error):  # the connection was lost: not the query's fault
                raise
            raise UnsafeQueryError(f"the database refused the query: {safe_reason(error)}") from None


def check_query(model_sql: str, user_id: str) -> str:
    """Refuse a query the database can't run, before the user is asked to run it. Returns the SQL that will run."""
    with checked_query(model_sql, user_id) as (_, runs_as, _columns):
        return runs_as


def run_query(model_sql: str, user_id: str) -> QueryResult:
    with checked_query(model_sql, user_id) as (conn, model_sql, columns):
        rows = conn.execute(bounded(model_sql, columns)).fetchall()
    return QueryResult(model_sql, columns, rows[:ROW_LIMIT], len(rows) > ROW_LIMIT)


def check_columns(columns: list[str]) -> None:
    if len(columns) > MAX_COLUMNS:
        raise UnsafeQueryError(f"at most {MAX_COLUMNS} columns")
    if len(set(columns)) != len(columns):
        raise UnsafeQueryError("give every column its own name, for example count(*) AS notes")


def bounded(model_sql: str, columns: list[str]) -> sql.Composed:
    """The same query, with every value cut to MAX_CELL_CHARS + 1 characters by Postgres before it is sent.
    A query like SELECT repeat('x', 10000000) can't fill the service's memory: at most 101 rows of
    MAX_COLUMNS short values ever reach Python."""
    cut = sql.SQL(", ").join(
        sql.SQL("left(q.{name}::text, {size}) AS {name}").format(name=sql.Identifier(name), size=MAX_CELL_CHARS + 1)
        for name in columns
    )
    return sql.SQL("SELECT {cut} FROM ({query}) AS q LIMIT {limit}").format(
        cut=cut, query=sql.SQL(model_sql), limit=ROW_LIMIT + 1  # already through clean() and EXPLAIN
    )


def safe_reason(error: psycopg.Error) -> str:
    """A fixed reason for the model and the trace, never Postgres's own message for a data error.

    Postgres often quotes the value that failed: SELECT text::int FROM journal fails with
    'invalid input syntax for type integer: "<the note's text>"'. A prompt injection could use that to
    pull note text out through an error. Only errors about the query's own words (a misspelled column or
    table, a syntax error) keep their message, since it quotes the SQL, not the data.
    """
    code = error.sqlstate or ""
    if code in SAFE_MESSAGES:
        message = error.diag.message_primary or ""
        return f"{SAFE_MESSAGES[code]}: {message}"[:MAX_CELL_CHARS]
    for prefix, reason in REASONS:
        if code.startswith(prefix):
            return reason
    return f"error code {code or 'unknown'}"


def known_body_parts(user_id: str) -> list[str]:
    """Shown when a query finds nothing: often the model guessed 'knees' and the notes say 'knee'."""
    with connect_reader() as conn:
        read_as(conn, user_id)
        rows = conn.execute(
            f"SELECT DISTINCT body_part FROM {VIEW} WHERE body_part IS NOT NULL ORDER BY 1 LIMIT 30"
        ).fetchall()
    return [row[0] for row in rows]


def cell(value: Any) -> str:
    text = "null" if value is None else str(value)
    return text[:MAX_CELL_CHARS] + ("..." if len(text) > MAX_CELL_CHARS else "")


def format_result(result: QueryResult, hint_for: str | None = None) -> str:
    """The SQL and the rows, as the model reads them. hint_for: when nothing is found, list the body parts this
    user's notes use, so the model can fix a guess like 'knees'. The user never sees the hint."""
    lines = [f"SQL: {result.sql}"]
    if not result.rows:
        lines.append("No rows.")
        parts = known_body_parts(hint_for) if hint_for is not None else []
        if parts:
            lines.append(f"The body_part values in the notes are: {', '.join(parts)}.")
        return "\n".join(lines)
    count = f"{len(result.rows)} row{'' if len(result.rows) == 1 else 's'}"
    lines.append(f"{count} (first {ROW_LIMIT} only, there are more):" if result.more else f"{count}:")
    lines.append(" | ".join(result.columns))
    lines.extend(" | ".join(cell(value) for value in row) for row in result.rows)
    return "\n".join(lines)


# What the page shows after you press Run: a plain sentence written by code, never by the model.
# The SQL and the rows are folded under it.
SEARCHED_WORDS = re.compile(r"ILIKE\s+'%([^%']+)%'", re.IGNORECASE)
COUNT_ALL = re.compile(r"^SELECT\s+count\(\*\)", re.IGNORECASE)


# "WHERE body_part NOT ILIKE '%knee%'" found no rows and the page said "No notes about knee."
# A topic is named only when the whole WHERE is "column ILIKE '%word%'" checks joined by OR.
WHERE = re.compile(r"\bWHERE\b(.*?)(?:\bGROUP\s+BY\b|\bORDER\s+BY\b|\bHAVING\b|\bLIMIT\b|;|$)",
                   re.IGNORECASE | re.DOTALL)
ONE_ILIKE = re.compile(r"\s*\(?\s*\w+\s+ILIKE\s+'%[^%']+%'\s*\)?\s*", re.IGNORECASE)


def searched_for(sql: str) -> str:
    """The words a query looked for ("body_part ILIKE '%knee%'" -> "knee"), or "" if its WHERE does more than
    look for words (NOT, AND, another condition, a subquery): then no topic can be named."""
    if len(re.findall(r"\bWHERE\b", sql, re.IGNORECASE)) != 1:
        return ""
    where = WHERE.search(sql)
    if where is None or not all(ONE_ILIKE.fullmatch(part) for part in re.split(r"\bOR\b", where.group(1),
                                                                                flags=re.IGNORECASE)):
        return ""
    words = list(dict.fromkeys(word.strip() for word in SEARCHED_WORDS.findall(where.group(1)) if word.strip()))
    return " or ".join(words)


NOTHING_FOUND = "Nothing in your journal matches. Try naming a body part, or search your journal for your own words."
# rows can match with that field left empty, so this does not say that no note matched
NO_VALUE = ("I couldn't get a value for that from your journal. Try asking for one thing at a time, naming a body part, "
            "or search your journal for your own words.")
# column names the database makes up, as the user reads them
COLUMN_LABELS = {"?column?": "Result", "avg": "Average", "max": "Highest", "min": "Lowest", "count": "Count", "sum": "Total"}


def shown(value: Any) -> str:
    """A value as the user reads it: an average came out as 3.8571428571428571."""
    text = "unknown" if value is None else cell(value)
    return f"{float(text):.1f}".removesuffix(".0") if re.fullmatch(r"-?\d+\.\d{2,}", text) else text


def plain_answer(result: QueryResult) -> str:
    """One plain sentence for the user, from the rows only, with no guessing.
    No rows: "No notes about seizure." One number from count(*): "4 notes about knee."
    One value: "Note date: 2026-04-02". Several rows: one line each."""
    topic = searched_for(result.sql)
    if not result.rows:
        return f"No notes about {topic}." if topic else NOTHING_FOUND
    if len(result.rows) == 1 and len(result.columns) == 1:
        value = result.rows[0][0]
        # every cell comes back as text (bounded() cuts long cells), so the count is "3", not 3
        if COUNT_ALL.match(result.sql) and str(value).isdigit():
            notes = f"{value} note{'' if int(str(value)) == 1 else 's'}"
            if topic:
                return f"{notes} about {topic}."
            if re.search(r"\bWHERE\b", result.sql, re.IGNORECASE):
                return f"{notes} {'matches' if int(str(value)) == 1 else 'match'}."
            return f"{notes}."
        if value is None:  # max() or avg() over no rows, or over rows where the field is empty
            return NO_VALUE
        column = result.columns[0]
        name = COLUMN_LABELS.get(column, column.replace("_", " ").capitalize())
        return f"{name}: {shown(value)}"
    found = f"{len(result.rows)} result{'' if len(result.rows) == 1 else 's'}"
    header = f"{found} (the first {ROW_LIMIT}):" if result.more else f"{found}:"
    rows = [" · ".join(shown(value) for value in row) for row in result.rows]
    return "\n".join([header, *(f"- {row}" for row in rows)])
